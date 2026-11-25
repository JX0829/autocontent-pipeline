"""feishu 审批渠道（T4.6）：发通知 → 等人工裁决 → 超时即拒绝。

裁决来源有两条，先到先得：
  1. **飞书回复扫描**（主路径，自包含）：轮询会话消息，找通知之后用户发的
     approve / reject 文本。这是生产路径——不需要额外的回调服务。
  2. **裁决文件**（辅助路径）：data/approvals/<run_id>.json，供外部系统/人工写入。

超时策略：默认 600s，可用 APPROVAL_TIMEOUT_SEC 覆盖；超时 → reject（不静默放行）。
只认 sender_type=user 的消息；可用 APPROVAL_ALLOWED_USERS（逗号分隔 open_id）限定审批人。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("approval.feishu")

# 平台 → 默认视频方向：唯一来源在 src/utils/accounts.py（publish 步选片也读它）
from src.utils.accounts import PLATFORM_ASPECT  # noqa: E402


def _publish_targets() -> list[dict[str, Any]]:
    """从 config/accounts.yaml 读启用的账号，生成审批卡片展示的发布矩阵。

    严禁在代码里写死账号 ID（T4.2 契约：账号字面量零残留）。
    每个账号可用 publish_aspect / publish_with_title / publish_with_description /
    declare_aigc / declare_original 覆盖默认值。
    环境变量 APPROVAL_PUBLISH_TARGETS=off 可关闭展示。
    """
    if (os.getenv("APPROVAL_PUBLISH_TARGETS") or "").lower() in {"off", "0", "false"}:
        return []
    try:
        import yaml

        cfg = yaml.safe_load((PROJ / "config" / "accounts.yaml").read_text(encoding="utf-8")) or {}
    except Exception as e:  # noqa: BLE001 — 配置读不到就不展示矩阵，不影响审批
        logger.debug(f"读取 accounts.yaml 失败，审批卡片不展示发布矩阵: {e}")
        return []

    targets: list[dict[str, Any]] = []
    for acc in cfg.get("accounts") or []:
        if not isinstance(acc, dict) or not acc.get("enabled"):
            continue
        platform = str(acc.get("platform") or "")
        targets.append({
            "provider": platform,
            "account": acc.get("id"),
            "aspect": acc.get("publish_aspect") or PLATFORM_ASPECT.get(platform, "vertical"),
            "with_title": bool(acc.get("publish_with_title", True)),
            "with_description": bool(acc.get("publish_with_description", True)),
            "declare_aigc": bool(acc.get("declare_aigc", acc.get("is_aigc", 0) == 1)),
            # B站用 no_reprint=1 表示原创自制，这里统一映射成 declare_original
            "declare_original": bool(acc.get("declare_original", acc.get("no_reprint", 0) == 1)),
        })
    return targets

PROJ = Path(__file__).resolve().parent.parent.parent
DECISION_DIR = PROJ / "data" / "approvals"


def _git_common_root(start: Path | None = None) -> Path | None:
    """主仓库根（worktree 共用同一个 data/）。

    2026-11-25 事故：发布跑在 `git worktree`（/private/tmp/wt-*）里，而点卡片的
    进程跑在主 checkout —— 两边各自 `PROJ/data/approvals`，写入方写主仓库、
    等待方轮询 worktree，于是「人明明点了批准」却 600s 超时判 reject，
    同一条内容被迫二次审批（今天吃掉 3 次审批，dcs-power-1 / glm54-1 / claude-ipo-2）。
    """
    import subprocess
    try:
        out = subprocess.run(["git", "rev-parse", "--git-common-dir"],
                             cwd=str(start or PROJ), capture_output=True, text=True, timeout=10)
        if out.returncode != 0 or not out.stdout.strip():
            return None
        common = Path(out.stdout.strip())
        if not common.is_absolute():
            common = (Path(start or PROJ) / common).resolve()
        # common 是 <repo>/.git 目录本身（或 .git 文件所在目录）
        return common.parent if common.name == ".git" else common.parent
    except Exception:  # noqa: BLE001 — 拿不到就当没有
        return None


def decision_dirs() -> list[Path]:
    """裁决文件的所有合法位置（按优先级）：env → 主仓库 → 当前 checkout。"""
    seen: list[Path] = []
    cands: list[Path] = []
    env = os.environ.get("AUTOCONTENT_DATA_DIR")
    if env:
        cands.append(Path(env).expanduser().resolve() / "approvals")
    common = _git_common_root()
    if common:
        cands.append(common / "data" / "approvals")
    cands.append(DECISION_DIR)
    for c in cands:
        try:
            c = c.resolve()
        except OSError:
            pass
        if c not in seen:
            seen.append(c)
    return seen

APPROVE_WORDS = {"approve", "a", "y", "yes", "通过", "同意", "批准", "ok", "okay"}
REJECT_WORDS = {"reject", "r", "n", "no", "拒绝", "驳回", "不通过", "取消"}


def update_card_status(run_id: str, header_text: str, header_template: str = "blue",
                       lines: list[str] | None = None) -> bool:
    """把已发出的审批卡**原地更新**成状态卡（发布中 / 已完成）。

    为什么要原地更新：点了按钮之后到发布结束有 1~3 分钟空窗，界面上只有一句
    「已记录 approve」，看起来像什么都没发生。用 message.patch 改同一个 msg_id，
    审批人不用翻消息就能看到进展。

    失败只告警，绝不影响发布结论。
    """
    try:
        from src.feishu.approval_service import FeishuApprovalService
        from src.feishu.card_builder import FeishuCardBuilder
        from src.utils.video_desc import build_desc

        hits = sorted((PROJ / "output").glob(f"*/{run_id}"), key=lambda p: p.stat().st_mtime,
                      reverse=True)
        if not hits:
            logger.debug(f"卡片状态更新跳过：找不到 run 目录 {run_id}")
            return False
        run_root = hits[0]
        rec = run_root / "approval_card.json"
        if not rec.exists():
            logger.debug(f"卡片状态更新跳过：{run_id} 没有 approval_card.json（未发过卡）")
            return False
        msg_id = str((json.loads(rec.read_text(encoding="utf-8")) or {}).get("msg_id") or "")
        if not msg_id:
            return False

        title, desc = "", ""
        draft_path = run_root / "draft_script.json"
        if draft_path.exists():
            draft = json.loads(draft_path.read_text(encoding="utf-8"))
            title = str(draft.get("title") or draft.get("short_title") or "")
            try:
                desc = build_desc(draft, platform="channels")
            except Exception:  # noqa: BLE001
                desc = str(draft.get("video_desc") or "")

        card = FeishuCardBuilder.build_status_card(
            run_id=run_id, title=title, desc=desc,
            header_text=header_text, header_template=header_template, lines=lines or [])
        ok = FeishuApprovalService().update_card(msg_id, card)
        print(f"  {'✓' if ok else '!'} 审批卡状态更新：{header_text}（msg_id={msg_id}）")
        return bool(ok)
    except Exception as exc:  # noqa: BLE001 — 状态更新失败不影响发布
        print(f"  ! 审批卡状态更新失败（不影响发布）：{type(exc).__name__}: {exc}")
        return False


def _decision_path(run_id: str) -> Path:
    """写入口径：优先 env 指定的 data 目录，否则主仓库（worktree 也写到主仓库）。"""
    dirs = decision_dirs()
    return (dirs[0] if dirs else DECISION_DIR) / f"{run_id}.json"


def read_decision_files(run_id: str) -> dict[str, Any] | None:
    """在所有候选目录里找裁决文件，返回 {decision, by, at, path}；都没有返回 None。"""
    for d in decision_dirs():
        p = d / f"{run_id}.json"
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        decision = str(data.get("decision") or "").lower()
        if decision in ("approve", "reject"):
            return {"decision": decision, "by": data.get("by", "?"),
                    "at": data.get("at"), "path": str(p),
                    "evidence_msg_id": data.get("evidence_msg_id")}
    return None


def _allowed_users() -> set[str]:
    raw = os.getenv("APPROVAL_ALLOWED_USERS") or ""
    return {x.strip() for x in raw.split(",") if x.strip()}


def _scan_chat_reply(svc, chat_id: str, since_ms: int) -> dict[str, Any] | None:
    """在会话里找通知之后用户发的第一条 approve/reject 文本。"""
    try:
        from lark_oapi.api.im.v1 import ListMessageRequest
        resp = svc.client.im.v1.message.list(
            ListMessageRequest.builder()
            .container_id_type("chat").container_id(chat_id)
            .page_size(20).sort_type("ByCreateTimeDesc").build())
    except Exception as e:  # noqa: BLE001 — 扫描失败不该打断审批等待
        print(f"  [approval] 消息扫描异常（忽略本轮）: {e}")
        return None
    if getattr(resp, "code", -1) != 0 or not getattr(resp, "data", None):
        return None

    allowed = _allowed_users()
    for item in (resp.data.items or []):
        try:
            create_ms = int(getattr(item, "create_time", "0"))
        except (TypeError, ValueError):
            print(f"  [approval] 消息 create_time 非法，跳过该条: "
                  f"{getattr(item, 'create_time', None)!r}")
            continue
        if create_ms < since_ms:
            continue
        sender = getattr(item, "sender", None)
        if not sender or getattr(sender, "sender_type", "") != "user":
            continue
        open_id = str(getattr(sender, "id", "") or "")
        if allowed and open_id not in allowed:
            continue
        if getattr(item, "msg_type", "") != "text":
            continue
        try:
            text = str(json.loads(item.body.content).get("text", "")).strip().lower()
        except Exception:  # noqa: BLE001
            continue
        if text in APPROVE_WORDS:
            return {"decision": "approve", "by": open_id,
                    "evidence_msg_id": item.message_id, "text": text}
        if text in REJECT_WORDS:
            return {"decision": "reject", "by": open_id,
                    "evidence_msg_id": item.message_id, "text": text}
    return None


def ask(run_id: str, artifacts: dict[str, Any], message: str,
        profile: dict[str, Any] | None = None) -> dict[str, Any]:
    from src.feishu.approval_service import FeishuApprovalService

    prof = profile or {}

    receive_id = os.getenv("FEISHU_APPROVAL_CHAT_ID") or ""
    if not receive_id:
        return {"decision": "reject", "decided_by": "config_missing",
                "reason": "缺 FEISHU_APPROVAL_CHAT_ID，无法发审批"}
    rec_type = "open_id" if receive_id.startswith("ou_") else "chat_id"

    dp = _decision_path(run_id)
    if dp.exists():
        dp.unlink()          # 清掉上一轮残留裁决，避免"旧 approve 放行新一轮"

    svc = FeishuApprovalService()

    # 审批消息用 Card 2.0（交互卡片）：把"将发布到哪些平台、各平台怎么发"写清楚，
    # 附两个按钮；决策仍以回复 approve / reject 为权威路径（按钮回调可选）。
    # 标题优先取 artifacts 里的 draft_script；取不到就按 run_id 到 output/*/<run_id>/ 找。
    # （断点续跑 / 手工重入时 artifacts 可能是空的，以前会发出一张标题、正文都空白的卡）
    def _run_dir() -> Path | None:
        for key in ("draft_script", "video", "video_16_9", "cover"):
            p = artifacts.get(key) if isinstance(artifacts, dict) else None
            if p and Path(p).exists():
                return Path(p).parent
        hits = sorted((PROJ / "output").glob(f"*/{run_id}"), key=lambda p: p.stat().st_mtime,
                      reverse=True)
        return hits[0] if hits else None

    title = ""
    desc = ""
    draft_obj: dict = {}
    run_dir = _run_dir()
    try:
        cands = [artifacts.get("draft_script") if isinstance(artifacts, dict) else None]
        if run_dir:
            cands.append(str(run_dir / "draft_script.json"))
        for cand in cands:
            if not cand or not Path(cand).exists():
                continue
            _d = json.loads(Path(cand).read_text(encoding="utf-8"))
            draft_obj = _d if isinstance(_d, dict) else {}
            title = str(_d.get("title") or _d.get("short_title") or "")
            if title:
                break
    except Exception as e:  # noqa: BLE001 — 取标题失败不影响审批
        logger.debug(f"读取 draft_script 标题失败，卡片标题留空: {e}")

    # 卡片正文 = **真正发给平台的那份文案**（与 publish 同源：src/utils/video_desc.build_desc），
    # 因此带 #话题，审卡时看到什么、发出去就是什么。
    if draft_obj:
        try:
            from src.utils.video_desc import build_desc

            desc = build_desc(draft_obj, platform="channels")
        except Exception as e:  # noqa: BLE001 — 拼文案失败退原始字段，别让审批发不出去
            logger.warning(f"拼装审批卡正文失败，退 video_desc: {e}")
            desc = str(draft_obj.get("video_desc") or draft_obj.get("fact_summary_150") or "")
    if not title:
        logger.warning(f"审批卡标题为空（run={run_id}）：draft_script 里没有 title/short_title")
        print(f"  ! 审批卡标题为空：run={run_id} 的 draft_script.json 里没有 title/short_title")
    if not desc:
        logger.warning(f"审批卡正文为空（run={run_id}）：draft_script 里没有可发布文案")

    since_ms = int(time.time() * 1000) - 5000      # 容忍 5s 时钟偏差
    msg_id = None
    chat_id = ""
    # 同一个 run 只发一张审批卡：断点续跑 / 超时重入时复用已发的 msg_id。
    # 以前每重入一次就再发一张，用户会看到两张"长得一样又不完全一样"的审批卡。
    card_rec = (run_dir / "approval_card.json") if run_dir else (dp.parent / f"{run_id}.card.json")
    if card_rec.exists():
        try:
            _r = json.loads(card_rec.read_text(encoding="utf-8"))
            if str(_r.get("run_id") or "") == run_id and _r.get("msg_id"):
                msg_id = str(_r["msg_id"])
                chat_id = str(_r.get("chat_id") or "")
                print(f"  [approval] 复用已发审批卡 msg_id={msg_id}（同一 run 不重复发卡）")
        except Exception as e:  # noqa: BLE001 — 记录损坏就按未发卡处理
            logger.debug(f"读取 approval_card.json 失败，按未发卡处理: {e}")
    try:
        from src.approval.styles import DEFAULT_STYLE, get_style

        try:
            style_fn = get_style(str(prof.get("card_style") or DEFAULT_STYLE))
        except KeyError as e:                      # 样式名写错 → 显式降级到默认，不静默发空卡
            logger.warning(f"{e}；已回落到 {DEFAULT_STYLE}")
            style_fn = get_style(DEFAULT_STYLE)

        if not msg_id:
            card = style_fn(
                run_id=run_id,
                title=title,
                targets=_publish_targets(),
                delivered=True,
                header_template=str(prof.get("header_template") or "blue"),
                show_publish_matrix=bool(prof.get("show_publish_matrix", True)),
                desc=desc,
            )
            msg_id = svc.send_approval_card(receive_id=receive_id,
                                            receive_id_type=rec_type, card_content=card)
            if msg_id:
                # open_id 模式下 chat_id 本来为空 → 文字兜底（在会话里回 approve）会失效。
                # 用 message_id 反查会话 chat_id，让两条通道都成立。
                chat_id = (receive_id if rec_type == "chat_id"
                           else (svc.resolve_chat_id(msg_id) or ""))
                card_rec.write_text(json.dumps(
                    {"run_id": run_id, "msg_id": msg_id, "chat_id": chat_id,
                     "at": int(time.time())}, ensure_ascii=False), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 — 卡片失败必须降级到文本，不能卡住审批
        logger.warning(f"审批卡片发送失败，降级为文本: {e}")
        msg_id = None

    if not msg_id:
        text = f"【待审批】{run_id}\n回 approve / reject"
        msg_id, chat_id = svc.send_text_message_ex(
            receive_id=receive_id, receive_id_type=rec_type, text=text)
    if not msg_id:
        return {"decision": "reject", "decided_by": "feishu_send_failed",
                "reason": "审批通知发送失败"}
    if not chat_id:
        chat_id = (receive_id if rec_type == "chat_id"
                   else (svc.resolve_chat_id(msg_id) or ""))

    # 2026-11-13：**环境变量优先**。旧写法 prof 在前，pipeline.yaml 里写死的
    # timeout_sec=600 永远盖掉 APPROVAL_TIMEOUT_SEC，导致「按文档传 1800 仍是 600s」，
    # 人在场外时 10 分钟就静默 reject（cyber77-1 实测）。
    timeout = _resolve_timeout(prof)
    deadline = time.time() + timeout
    print(f"  [approval] 已发飞书审批（msg_id={msg_id}, chat={chat_id}），"
          f"等待回复，超时 {timeout}s")
    res = _wait_decision(svc, dp, msg_id, chat_id, since_ms, deadline, timeout)
    _finalize_card(svc, msg_id, res, run_id=run_id, title=title)
    return res


def _resolve_timeout(prof: dict[str, Any]) -> int:
    """审批等待秒数：**环境变量 > pipeline.yaml > 600**。

    优先级理由：`APPROVAL_TIMEOUT_SEC` 是「这一次我想等多久」的临时覆盖（人在路上、
    要开会），pipeline.yaml 是团队默认值。旧实现把默认值放前面，env 形同虚设。
    非法值（非数字/<=0）不静默吞掉，退回下一档并打日志。
    """
    raw_env = os.getenv("APPROVAL_TIMEOUT_SEC")
    for src, raw in (("APPROVAL_TIMEOUT_SEC", raw_env),
                     ("pipeline.yaml profile.timeout_sec", prof.get("timeout_sec")),
                     ("default", "600")):
        if raw in (None, ""):
            continue
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            logger.warning(f"[approval] {src}={raw!r} 不是整数，忽略")
            continue
        if val <= 0:
            logger.warning(f"[approval] {src}={val} 必须为正数，忽略")
            continue
        if src == "APPROVAL_TIMEOUT_SEC":
            logger.info(f"[approval] 超时取环境变量 APPROVAL_TIMEOUT_SEC={val}s"
                        f"（覆盖 pipeline.yaml 的 {prof.get('timeout_sec')}）")
        return val
    return 600


def _finalize_card(svc, msg_id: str, res: dict[str, Any], *, run_id: str,
                   title: str = "") -> None:
    """裁决结束后**回写卡片状态**（2026-11-13 缺陷：点完/超时后卡片毫无变化）。

    cyber77-1 现场：15:40 发卡 → 15:50 超时静默 reject → 16:01 才有人点按钮，
    卡片一直停在「待审批」样子，点完也没有任何反馈，使用者只能翻日志才知道被拒。
    这里在裁决结束（approve / reject / timeout / 发送失败之外的任何终态）后把同一张
    卡片 patch 成结果卡：颜色 + 结果 + 裁决人 + 原因。失败只告警，不影响流程结论。
    """
    if not msg_id or not res:
        return
    decision = str(res.get("decision") or "").lower()
    by = str(res.get("decided_by") or res.get("reason") or "")
    timed_out = "timeout" in by.lower()
    head = title.strip() if title and title.strip() else run_id
    if decision == "approve":
        template, verdict = "green", "✅ 已通过，进入发布"
    elif timed_out:
        template, verdict = "grey", "⏰ 已超时，按「不发布」处理（本次未发布）"
    else:
        template, verdict = "red", "❌ 已否决，本次不发布"

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"**任务**：`{run_id}`", f"**结果**：{verdict}", f"**裁决**：{by or '—'}",
             f"**时间**：{stamp}"]
    if timed_out:
        lines.append("")
        lines.append(f"超时窗口 {res.get('reason', '')}。要补发请重跑：")
        lines.append(f"`--run-id {run_id}`（成片已就绪，可加 `APPROVAL_TIMEOUT_SEC` 放宽等待）")
    card = {
        "schema": "2.0",
        "config": {"update_multi": True},
        "header": {"title": {"tag": "plain_text", "content": f"【已裁决】{head}"},
                   "template": template},
        "body": {"elements": [{"tag": "markdown", "content": "\n".join(lines)}]},
    }
    try:
        ok = svc.update_card(msg_id, card)
        print(f"  [approval] 卡片状态回写{'成功' if ok else '失败（不影响结论）'}: {verdict}")
    except Exception as exc:  # noqa: BLE001 — 回写失败不能改变裁决结果
        logger.warning(f"[approval] 卡片状态回写异常: {exc}")


def _wait_decision(svc, dp: Path, msg_id, chat_id: str, since_ms: int,
                   deadline: float, timeout: int = 0) -> dict[str, Any]:
    """等裁决：卡片文件 → 群回复，先到先得。"""
    last_scan = 0.0
    run_id = dp.stem
    dirs = decision_dirs()

    def _file_hit() -> dict[str, Any] | None:
        """扫**所有候选目录**：worktree 跑的流水线也能读到主仓库里写下的裁决。"""
        hit = read_decision_files(run_id)
        if not hit:
            return None
        if Path(hit["path"]) != dp:
            print(f"  [approval] 裁决读自 {hit['path']}（当前 checkout 的 {dp} 不存在，"
                  f"worktree 隔离已兜住）")
        return {"decision": hit["decision"],
                "decided_by": f"feishu_file:{hit['by']}",
                "feishu_msg_id": msg_id,
                "evidence_msg_id": hit.get("evidence_msg_id"),
                "decision_path": hit["path"]}

    while time.time() < deadline:
        # 1) 裁决文件（辅助路径，立即可读）
        hit_file = _file_hit()
        if hit_file:
            return hit_file
        # 2) 飞书回复扫描（主路径），每 3s 一次，避免打爆 API
        if chat_id and time.time() - last_scan >= 3:
            last_scan = time.time()
            hit = _scan_chat_reply(svc, chat_id, since_ms)
            if hit:
                return {"decision": hit["decision"],
                        "decided_by": f"feishu_reply:{hit['by']}",
                        "feishu_msg_id": msg_id,
                        "evidence_msg_id": hit["evidence_msg_id"],
                        "reply_text": hit["text"]}
        time.sleep(2)

    # 到点前最后再扫一次目录（点击常常正好落在最后一次轮询之后）
    hit_file = _file_hit()
    if hit_file:
        hit_file["late_by"] = round(time.time() - (deadline - (timeout or 0)), 1)
        return hit_file

    return {"decision": "reject", "decided_by": "feishu_timeout",
            "reason": f"等待审批超时（{timeout or '?'}s），按拒绝处理",
            "feishu_msg_id": msg_id,
            "checked_dirs": [str(d) for d in dirs]}
