#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""审批「点了但被判超时」回归（2026-11-25 · 今天吃掉 3 次审批的坑）。

事故链（真实数据）：
  · 发布跑在 git worktree（/private/tmp/wt-3116915），点卡片的进程在主 checkout；
  · 两边各自解析 `PROJ/data/approvals`，写入方写主仓库、等待方轮询 worktree；
  · 人明明点了批准，等待方 600s 没读到 → 判 reject(feishu_timeout) → 卡片翻红；
  · dcs-power-1 的 data/approvals/dcs-power-1.json = approve@09:04，approval.json 却是 timeout。
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(ROOT))

import src.approval as APPROVAL  # noqa: E402
import src.approval.feishu as F  # noqa: E402
from src.pipeline.executors import StepContext, exec_approval  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, got=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} {name}" + (f" | {got}" if got and not cond else ""))


# ── ① 目录解析：真建一个 git worktree，复现「跑在 worktree / 点卡片在主仓库」──
import subprocess  # noqa: E402

tmp = Path(tempfile.mkdtemp())
repo = tmp / "repo"
wt = tmp / "wt"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
(repo / "README.md").write_text("x", encoding="utf-8")
subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                "add", "-A"], check=True)
subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
                "commit", "-qm", "init"], check=True)
subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt), "HEAD"], check=True)
(repo / "data" / "approvals").mkdir(parents=True)
(wt / "data" / "approvals").mkdir(parents=True)

real_proj, real_dir = F.PROJ, F.DECISION_DIR
F.PROJ = wt
F.DECISION_DIR = wt / "data" / "approvals"
try:
    dirs = F.decision_dirs()
    check("① worktree 视角的候选目录包含主仓库",
          (repo / "data" / "approvals").resolve() in dirs, str([str(d) for d in dirs]))
    check("① 当前 checkout 目录在候选里", (wt / "data" / "approvals").resolve() in dirs,
          str([str(d) for d in dirs]))
    check("① 候选目录去重且顺序稳定", len(dirs) == len(set(dirs)))

    # 场景重现：裁决写进主仓库 data/approvals，跑的是 worktree 里那份代码
    run_id = "wt-isolation-probe-1"
    probe = repo / "data" / "approvals" / f"{run_id}.json"
    probe.write_text(json.dumps({"decision": "approve", "by": "card:hermes", "at": int(time.time())}),
                     encoding="utf-8")
    hit = F.read_decision_files(run_id)
    check("① 主仓库里的裁决能被读到（不再只看当前 checkout）",
          bool(hit) and hit["decision"] == "approve", str(hit))
    check("① 证据里带命中路径", bool(hit) and str(repo / "data" / "approvals") in hit["path"], str(hit))

    # 端到端：_wait_decision 立即命中，不会傻等 600s
    t0 = time.time()
    res = F._wait_decision(None, wt / "data" / "approvals" / f"{run_id}.json",
                           "om_x", "", int(time.time() * 1000) - 1000, time.time() + 20, 20)
    check("① 等待方立刻返回 approve（不再走 600s 超时）",
          res["decision"] == "approve" and time.time() - t0 < 5, str(res))

    # 超时分支：必须列出查过哪些目录（否则又只能靠猜）
    res_to = F._wait_decision(None, wt / "data" / "approvals" / "no-such-run.json",
                              "om_x", "", int(time.time() * 1000) - 1000, time.time() + 0.1, 0)
    check("① 真超时时把 checked_dirs 写进证据",
          res_to["decision"] == "reject" and res_to.get("checked_dirs"), str(res_to)[:200])

    # ── ② 超时不许覆盖既有 approve（幂等保护）──────────────────────
    run_root = tmp / "run"
    run_root.mkdir(parents=True, exist_ok=True)
    (run_root / "approval.json").write_text(json.dumps(
        {"decision": "approve", "decided_by": "feishu_file:card:hermes", "feishu_msg_id": "om_x"},
        ensure_ascii=False), encoding="utf-8")

    ctx = StepContext(step={"params": {"mode": "auto"}}, run_root=run_root, run_id="guard-1",
                      task_id="guard-1", material={"title": "t"}, artifacts={})

    real_req = APPROVAL.request_approval
    APPROVAL.request_approval = lambda *a, **k: {"decision": "reject", "decided_by": "feishu_timeout",
                                          "reason": "等待审批超时（600s），按拒绝处理"}
    try:
        try:
            exec_approval(ctx)
            raised = False
        except Exception:  # noqa: BLE001 — 不该 raise：已有 approve 应当放行
            raised = True
        after = json.loads((run_root / "approval.json").read_text(encoding="utf-8"))
        check("② 超时不覆盖既有 approve", after.get("decision") == "approve", str(after))
        check("② 覆盖这件事被记下来", bool(after.get("timeout_ignored_at")), str(after))
        check("② 不应因超时把已批准当拒绝", not raised)

        # 反向：既有 approve 但这次是**显式 reject**（人真点了拒绝）→ 必须听人的
        APPROVAL.request_approval = lambda *a, **k: {"decision": "reject",
                                                    "decided_by": "feishu_file:card:hermes",
                                              "reason": "用户点了拒绝"}
        try:
            exec_approval(ctx)
            raised2 = False
        except Exception:  # noqa: BLE001
            raised2 = True
        after2 = json.loads((run_root / "approval.json").read_text(encoding="utf-8"))
        check("② 显式 reject 仍然生效（不能拿幂等保护挡人）",
              raised2 and after2.get("decision") == "reject", str(after2))
    finally:
        APPROVAL.request_approval = real_req
finally:
    F.PROJ, F.DECISION_DIR = real_proj, real_dir
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\nPASS {len(PASS)} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
sys.exit(1 if FAIL else 0)
