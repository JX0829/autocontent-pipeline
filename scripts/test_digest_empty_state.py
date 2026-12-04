#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""速报空态验收（2026-11-28「速报上游挂了」修复）。

问题：所有板块都打一行「本轮该板块上游抓取为空（超时或无符合时效的新增条目）」，
真实原因却是「候选全部在 5 天去重窗口内出现过」，用户据此判断成上游故障。
本门禁锁四件事：

  T1 空态原因分类：no_candidates / out_of_window / all_seen / only_rumor / mixed
  T2 正文文案按原因区分，不再出现「上游抓取为空」这句万金油
  T3 render_digest 真的把 diag 用上（喂假 diag 断言正文措辞）
  T4 正文 0 条时 push_stream 不推送（打印 SKIP_EMPTY_DIGEST，返回 0）
  T5 stats 计数正确（in_seen / out_of_window / fresh 不串味）

全部离线：不打网络、不发飞书。
"""
import datetime
import sys
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

from src.digest import orchestrator as orch  # noqa: E402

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


def item(uid: str, days_ago: int = 0) -> dict:
    dt = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return {"title": f"标题 {uid}", "desc": "d", "url": f"https://ex.com/{uid}", "source": "blog",
            "unique_id": uid, "published_at": dt, "raw": {"published_at": dt}}


def t1_reason_taxonomy() -> None:
    now = datetime.datetime.now(orch.TZ_SHANGHAI)
    # no_candidates：源 0 条
    check("T1.1 源 0 条 → no_candidates",
          orch._empty_reason([], [], {"candidates": 0}, {}) == "no_candidates")
    # out_of_window：3 条候选全超时效
    check("T1.2 全超时效 → out_of_window",
          orch._empty_reason([], [], {"candidates": 3, "out_of_window": 3}, {}) == "out_of_window")
    # all_seen：5 条候选全在去重库
    check("T1.3 全在去重窗口 → all_seen",
          orch._empty_reason([], [], {"candidates": 5, "in_seen": 5}, {}) == "all_seen")
    # only_rumor：有新鲜条目但都是 rumor
    check("T1.4 只有 rumor → only_rumor",
          orch._empty_reason([], [item("tw1")], {"candidates": 1, "fresh": 1}, {}) == "only_rumor")
    # mixed：时效挡 + 去重挡 各若干
    check("T1.5 混合原因 → mixed",
          orch._empty_reason([], [], {"candidates": 6, "out_of_window": 2, "in_seen": 4}, {}) == "mixed")
    # 有正文时不报原因
    check("T1.6 有正文 → 空原因",
          orch._empty_reason([item("a")], [], {"candidates": 1, "fresh": 1}, {}) == "")


def t2_text_differs() -> None:
    sec = {"id": "s1", "sources": [{"name": "blog", "max_days": 7}, {"name": "media", "max_days": 3}]}
    seen_txt = orch.empty_reason_text("all_seen", {"stats": {"candidates": 9, "in_seen": 9}, "sources": []}, sec, 5)
    win_txt = orch.empty_reason_text("out_of_window", {"stats": {"candidates": None, "out_of_window": 4}, "sources": []}, sec, 5)
    none_txt = orch.empty_reason_text("no_candidates", {"stats": {}, "sources": [{"name": "blog"}]}, sec, 5)
    check("T2.1 all_seen 文案点明去重窗口", "去重窗口" in seen_txt and "5 天" in seen_txt, seen_txt[:60])
    check("T2.2 out_of_window 文案点明时效", "时效" in win_txt, win_txt[:60])
    check("T2.3 no_candidates 文案点明上游 0 条", "上游 0 条" in none_txt, none_txt[:60])
    gums = "上游抓取为空"
    check("T2.4 不再出现万金油文案",
          all(gums not in t for t in (seen_txt, win_txt, none_txt)))


def t3_render_uses_diag() -> None:
    sec = {"id": "s1", "title": "## Section 1", "link_label": "原文",
           "sources": [{"name": "blog", "max_days": 7}], "total": 3}
    diag = {"section": "s1", "sources": [{"name": "blog", "candidates": 10, "in_seen": 9,
                                          "out_of_window": 1, "fresh": 0}],
            "stats": {"candidates": 10, "in_seen": 9, "out_of_window": 1, "fresh": 0},
            "reason": "all_seen"}
    text, snap = orch.render_digest([(sec, [], ["某告警"], diag)],
                                    datetime.datetime.now(orch.TZ_SHANGHAI),
                                    rumors=[], health_warnings=[], dedupe_days=5)
    check("T3.1 正文用 diag 写明去重原因", "去重窗口" in text, text.splitlines()[3][:70])
    check("T3.2 不再输出「上游抓取为空」", "上游抓取为空" not in text)
    check("T3.3 空板块不产生编号（snapshot 空）", snap == {}, f"snap={snap}")
    # 兼容旧 3 元组（历史调用方）
    text2, _ = orch.render_digest([(sec, [], [])], datetime.datetime.now(orch.TZ_SHANGHAI), dedupe_days=5)
    check("T3.4 兼容 3 元组不崩", "Section 1" in text2)


def t4_push_skips_empty() -> None:
    import importlib
    push = importlib.import_module("src.digest.push_stream")

    real_orch = orch.build_unified_hotspot_digest
    real_send = push.send_stream_card
    real_creds = push.get_env_creds
    sent = {"n": 0}

    def _fake_send(client, receive_id, text, receive_id_type="chat_id"):
        sent["n"] += 1
        return True

    class _Cfg:
        pass

    import src.digest.config as dcfg
    real_load = dcfg.load
    try:
        push.send_stream_card = _fake_send
        push.get_env_creds = lambda *a, **k: ("dummy_id", "dummy_secret")

        orch.build_unified_hotspot_digest = lambda cfg=None, writing=True: ("## 全空正文", {})
        push.build_unified_hotspot_digest = orch.build_unified_hotspot_digest
        dcfg.load = lambda *a, **k: _Cfg()
        rc = push.main(["--chat-id", "oc_test"])
        check("T4.1 正文 0 条 → 返回 0 且一条都不发", rc == 0 and sent["n"] == 0,
              f"rc={rc} sent={sent['n']}")

        # 非空 snapshot 应真的走到发送
        orch.build_unified_hotspot_digest = lambda cfg=None, writing=True: ("## 有 1 条", {"1": {"title": "t"}})
        push.build_unified_hotspot_digest = orch.build_unified_hotspot_digest
        rc2 = push.main(["--chat-id", "oc_test"])
        check("T4.2 有正文 → 走发送分支", rc2 == 0 and sent["n"] == 1, f"rc={rc2} sent={sent['n']}")
    finally:
        orch.build_unified_hotspot_digest = real_orch
        push.build_unified_hotspot_digest = real_orch
        push.send_stream_card = real_send
        push.get_env_creds = real_creds
        dcfg.load = real_load


def t5_stats() -> None:
    now = datetime.datetime.now(orch.TZ_SHANGHAI)
    cands = [item("a"), item("b", days_ago=9), item("c")]
    seen = {"a": {"timestamp": 1}}
    stats = {}
    out = orch.filter_and_dedup(cands, seen, count=2, max_days=7, now_cst=now,
                               fill_gap=False, stats=stats)
    check("T5.1 fill_gap=False 不回捞已看过条目", [i["unique_id"] for i in out] == ["c"],
          f"out={[i['unique_id'] for i in out]}")
    check("T5.2 stats: 候选 3 / 超时效 1", stats["candidates"] == 3 and stats["out_of_window"] == 1,
          f"stats={stats}")
    check("T5.3 stats: 已看过 ≥1 且 fresh 与实际输出对齐",
          stats["in_seen"] >= 1 and stats["fresh"] == len(out), f"stats={stats}")

    # fill_gap=True（旧行为）仍应补齐
    out_gap = orch.filter_and_dedup([item("a"), item("b")], {"a": 1}, count=2, now_cst=now, fill_gap=True)
    check("T5.4 fill_gap=True 保持旧行为（补齐）", len(out_gap) == 2, f"len={len(out_gap)}")


def main() -> int:
    for fn in (t1_reason_taxonomy, t2_text_differs, t3_render_uses_diag, t4_push_skips_empty, t5_stats):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            FAIL.append(f"{fn.__name__} 异常：{type(exc).__name__}")
    total = PASS + len(FAIL)
    print(f"\n{'-' * 60}\n{PASS}/{total} PASS" + (f"，失败：{FAIL}" if FAIL else "，全部通过"))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
