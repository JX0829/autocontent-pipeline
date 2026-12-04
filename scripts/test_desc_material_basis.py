#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""简介「以物料正文为基底，只删不改」回归（2026-11-22 第二轮）。

背景：数字保真已生效（fsdv15 实测 十亿/一百亿/两成/0.13秒 都在），
剩下的问题是**措辞被 LLM 改写** —— draft.video_desc 仍是 LLM 文本。
本测试锁三件事：
  1. expand_script 链路（pick_and_convert_hotspot 带 material）必须把 video_desc 换成物料原文
  2. exec_expand_script 落盘前再兜一次（课文分支会提前 return，绕过 1）
  3. 发布侧 ensure_desc 以 run 目录物料 body 为基底；只删不改闸门能拦住改写文本
"""
import json
import sys
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

from src.utils.video_desc import (DescFidelityError, build_desc, ensure_desc,  # noqa: E402
                                 material_body_desc, material_body_from_run, only_deletion)

PASS = 0
FAIL = []


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"PASS  {name}" + (f" | {extra}" if extra else ""))
    else:
        FAIL.append(name)
        print(f"FAIL  {name}" + (f" | {extra}" if extra else ""))


def read(p: str) -> str:
    return (PROJ / p).read_text(encoding="utf-8")


def main() -> int:
    man = json.loads((PROJ / "materials/20261122_fsdv15.json").read_text(encoding="utf-8"))
    run = PROJ / "output/20261122/fsdv15-1"
    draft = json.loads((run / "draft_script.json").read_text(encoding="utf-8"))

    # ① run 目录物料 body 可读
    body = material_body_from_run(run)
    check("① 能从 run 目录读到物料正文", len(body) > 100 and body.startswith("特斯拉"), f"{len(body)} 字")
    check("① 物料原文含精确数字", "十亿" in body and "一百亿" in body)

    # ② ensure_desc 以物料正文为基底（不理会 draft 里的 LLM 文本）
    desc = ensure_desc(run, draft)
    check("② ensure_desc 返回物料原文而非 draft.video_desc",
          desc.strip() == body.strip(), f"{len(desc)} 字")
    check("② draft 里确实是 LLM 文本（对照）",
          str(draft.get("video_desc") or "").strip() != body.strip())

    # ③ 只删不改判据
    check("③ 原样 = 通过", only_deletion(body, body))
    check("③ 删掉一段 = 允许", only_deletion(body, body.split("\n")[0]))
    check("③ 改一个字 = 拒绝", not only_deletion(body, body.replace("十亿", "十万", 1)))
    check("③ 加一句 = 拒绝", not only_deletion(body, body + "\n额外补充一句"))

    # ④ build_desc：物料基底通过；改写文本必须抛 DESC_REWRITTEN
    ch = build_desc(draft, platform="channels", run_root=run, include_tags=False)
    check("④ 物料基底 build_desc 通过", ch.strip().startswith(body[:10]), f"{len(ch)} 字")
    # ④2 没有物料 body 的老 run（只有 draft.video_desc）：不许假报警
    #     基准退化为 video_desc 本身 → 必须放行（用户痛点就是「每次都收到假报警」）
    fake_run = PROJ / "output/_tmp_desc_gate_check"
    fake_run.mkdir(parents=True, exist_ok=True)
    rewritten = "完全不同的LLM改写版本，没有原文数字。"
    try:
        out = build_desc({"title": "t", "video_desc": rewritten},
                         platform="channels", run_root=fake_run, include_tags=False)
        no_alarm = out.strip() == rewritten
    except DescFidelityError:
        no_alarm = False
    finally:
        fake_run.rmdir()
    check("④ 老 run（无物料 body）不产生假报警", no_alarm)

    # ⑤ 代码位点：expand 链路两处都有覆盖
    he = read("src/hotspot_extractor.py")
    check("⑤ hotspot_extractor 覆盖 video_desc", "VIDEO_DESC_OVERRIDDEN" in he)
    ex = read("src/pipeline/executors.py")
    seg = ex.split("def exec_expand_script")[1].split("def _load_draft")[0]
    check("⑤ exec_expand_script 落盘前再兜一次",
          "material_body_desc(man)" in seg and seg.index("material_body_desc(man)") < seg.index("_write_json(ctx.out(\"draft_script.json\")"))

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
