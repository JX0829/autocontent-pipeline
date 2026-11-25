#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音 CAPTION_MISMATCH 假阴性回归（2026-11-22）。

事故：平台把正文的 `\\n\\n` 吞了，内容一字不差、数字全在，
      校验按原文长度比 253 vs 257 → 判 CAPTION_MISMATCH，片子白跑。
      对照：视频号同一条原样发成功（物料侧没问题）。
"""
import sys
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

from src.providers.douyin import _caption_matches  # noqa: E402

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


# 真实形态：三段正文，段落间 \n\n；数字 +26% / -32.7% 都保留
EXPECT = ("特斯拉 AI 负责人说，v15 会带来更早的危险预测。\n\n"
          "v14 大约十亿参数，马斯克确认 v15 要扩到一百亿，整整十倍。\n\n"
          "v14.3.9 有个自动碰撞规避，实测响应 0.13 秒；成本 -32.7%，效率 +26%。")
SWALLOWED = EXPECT.replace("\n\n", "")           # 平台吞掉换行（253 字）
SWALLOWED_SP = EXPECT.replace("\n\n", " ")       # 平台换成空格
DROPPED = EXPECT.replace("0.13 秒", "")          # 内容真丢字
REORDERED = EXPECT.replace("十亿参数，马斯克", "马斯克，十亿参数")  # 换序


def main() -> int:
    check("① 原文直出 = 通过", _caption_matches(EXPECT, EXPECT),
          f"{len(EXPECT)} 字")
    check("① 平台吞 \\n\\n → 必须通过（本次事故）", _caption_matches(SWALLOWED, EXPECT),
          f"{len(SWALLOWED)} vs {len(EXPECT)}")
    check("① 平台换行变空格 → 通过", _caption_matches(SWALLOWED_SP, EXPECT))
    check("① 尾部零宽/孤立 # 噪声 → 仍通过", _caption_matches(EXPECT + "\u200b\u200b#", EXPECT))

    check("② 真丢字（删掉 0.13 秒）→ 必须拦", not _caption_matches(DROPPED, EXPECT))
    check("② 真换序 → 必须拦", not _caption_matches(REORDERED, EXPECT))
    check("② 数字被改写（十倍→三成）→ 必须拦",
          not _caption_matches(EXPECT.replace("整整十倍", "涨了三成"), EXPECT))
    check("② 回读为空 → 必须拦", not _caption_matches("", EXPECT))
    check("② 截断一半 → 必须拦", not _caption_matches(EXPECT[:len(EXPECT) // 2], EXPECT))

    # ── ③ 第三次复发：长度/段数比较必须在归一化之后 ──────────────
    # 事故：平台把 \n\n 并成 \n（或整段并平），原始长度 237≠238 就直接判死，
    #       压根没走到归一化 —— 用户只能每次手工把 \n\n 改成 \n 绕过。
    from src.utils.douyin_caption import verify_caption

    exp3 = "第一段讲结论，十亿参数。\n\n第二段讲背景，一百亿。\n\n第三段提醒，0.13 秒。"
    merged = "第一段讲结论，十亿参数。\n第二段讲背景，一百亿。\n第三段提醒，0.13 秒。"
    flat = "第一段讲结论，十亿参数。第二段讲背景，一百亿。第三段提醒，0.13 秒。"

    v1 = verify_caption(merged, exp3)
    check("③ \\n\\n→\\n 并段不算失败", v1["ok"] is True, str(v1["problems"]))
    check("③ 并段写进 notes 当证据",
          any("并段" in n for n in verify_caption(flat, exp3)["notes"]),
          str(verify_caption(flat, exp3)["notes"]))
    v2 = verify_caption(flat, exp3)
    check("③ 整段并平（0 换行）也不算失败", v2["ok"] is True, str(v2["problems"]))
    v3 = verify_caption(exp3.replace("十亿", "百亿"), exp3)
    check("③ 真内容差异仍然拦", v3["ok"] is False, str(v3["problems"])[:60])
    check("③ 差异信息带归一化后长度", "归一化后长度" in str(v3["problems"]), str(v3["problems"])[:60])

    check("③ _caption_matches 对 1 字换行差放行", _caption_matches(merged, exp3),
          f"{len(merged)} vs {len(exp3)}")
    check("③ 少一个汉字仍然拦", not _caption_matches(exp3.replace("提醒", "提"), exp3))

    # DOM 判据：ok 只认内容，段数只作证据（改回 && lines 就是老 bug 复发）
    dom_src = (PROJ / "src/providers/douyin_form.py").read_text(encoding="utf-8")
    check("③ _dom_ok 的 ok 不再包含段数条件", "ok: gotNorm === want," in dom_src
          and "ok: gotNorm === want && lines" not in dom_src)
    check("③ _dom_ok 单独给出 layoutOk/merged 证据", "layoutOk:" in dom_src and "merged:" in dom_src)

    # ── ④ dcs-power-1 真机取证（2026-11-25）───────────────────────
    # 真上传页上：平台把段落换行变成 \u200b 塞进文本节点，textContent 回读 0 换行，
    # 长度还比原文多 1（177 vs 176）—— 这才是「len 相等/差一个换行」的真身。
    import json as _json
    import tempfile as _tempfile

    from src.providers.douyin import _caption_matches as _cm, _content_key

    real_expect = "国家能源局刚公布的数据：前 10 个月全社会用电量同比增长 3.7%，看着很平稳。\n拆开看，互联网等数据服务业用电量同比增速超过 40%。\n同一天，国家数据局启动行动计划。"
    real_view = real_expect.replace("\n", "\u200b") + "\u200b"      # 平台 ZWSP 版（0 换行）
    check("④ 平台把换行变 ZWSP → 放行",
          _cm(real_view, real_expect), f"{len(real_view)} vs {len(real_expect)}")
    check("④ 归一化后 key 长度一致",
          len(_content_key(real_view)) == len(_content_key(real_expect)),
          f"{len(_content_key(real_view))} vs {len(_content_key(real_expect))}")
    check("④ 全角/半角标点差异 → 放行",
          _cm(real_expect.replace("3.7%", "3.7％"), real_expect))
    bad = real_expect.replace("40%", "30%")
    tmp_dump = str(__import__("pathlib").Path(_tempfile.mkdtemp()) / "caption_mismatch.json")
    check("④ 真数字改写仍然拦", not _cm(bad, real_expect, dump_to=tmp_dump))
    dump = _json.loads(__import__("pathlib").Path(tmp_dump).read_text(encoding="utf-8"))
    check("④ 失败时两侧原文落盘可复盘",
          dump["len_expected"] == len(real_expect) and "key_actual_around" in dump,
          f"{dump.get('len_key_actual')} vs {dump.get('len_key_expected')}")

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
