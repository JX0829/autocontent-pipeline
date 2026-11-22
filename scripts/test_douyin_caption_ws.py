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

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
