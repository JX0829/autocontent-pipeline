#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""专名保真门禁 + 绝对化词生成期过滤（2026-11-23）。

① expand_script 把物料英文专名洗掉 → 旁白一次都不提模型名/工具名 → 片子像泛泛而谈
   验收：抽术语、缺则 TERMS_MISSING、有则放行、物料 require_terms=false 可豁免
② creator_take 生成「史上」被自家门禁拦 → 白跑 10 分钟
   验收：生成期 scrub 掉、词表单一真源、prompt 里真的带禁用清单、早闸门在 expand 步拦
"""
import json
import os
import sys
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

from src.utils import banned_words as bw              # noqa: E402
from src.utils import material_terms as mt            # noqa: E402
from src.utils.creator_take_guard import BANNED, check_creator_takes  # noqa: E402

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


MAT = {
    "title": "Inkling2Mini 开源：MiniMax 团队放出 MoE 小模型",
    "body": "MiniMax 发布 Inkling2Mini，用 MoE 架构，支持 llama.cpp 与 MLX 本地运行。",
}


def main() -> int:
    # ── ① 专名保真 ────────────────────────────────────────────
    terms = mt.extract_terms(MAT)
    check("① 抽出物料专名", "Inkling2Mini" in terms and "MiniMax" in terms, str(terms[:8]))
    check("① 停用词/普通英文被排除", "the" not in [t.lower() for t in terms] and "open" not in [t.lower() for t in terms])

    good = [{"segment_narration": "Inkling2Mini 这次把 MoE 架构压到小设备上跑。"}]
    check("① 旁白提到专名 → 放行", mt.check_terms(MAT, good) == [], str(mt.check_terms(MAT, good)))

    bad = [{"segment_narration": "这个小模型把架构压到手机上了，速度很快。"}]
    errs = mt.check_terms(MAT, bad)
    check("① 旁白零提及 → 拦 TERMS_MISSING", bool(errs) and "TERMS_MISSING" in errs[0], errs[0][:60] if errs else "")

    check("① 物料 require_terms=false 豁免", mt.check_terms({**MAT, "require_terms": False}, bad) == [])
    os.environ["SKIP_TERMS_GATE"] = "1"
    try:
        check("① 环境变量豁免（历史 run 重算）", mt.check_terms(MAT, bad) == [])
    finally:
        os.environ.pop("SKIP_TERMS_GATE", None)

    check("① 物料无英文专名时不适用", mt.check_terms({"title": "纯中文标题", "body": "纯中文正文"}, bad) == [])
    check("① 大小写不敏感命中", mt.check_terms(MAT, [{"segment_narration": "inkling2mini 很小"}]) == [])

    # ── ② 绝对化词：生成期过滤 ─────────────────────────────────
    tainted = [{"scene_index": 0, "creator_take": "这模型史上最强，绝对遥遥领先同类方案。",
                "segment_narration": "突发的消息震惊全场。"}]
    log = bw.scrub_takes(tainted)
    check("② scrub 真的改了文本", bool(log) and "史上" not in tainted[0]["creator_take"],
          f"{tainted[0]['creator_take']} | {log}")
    check("② scrub 后正文不再命禁词", bw.find_hits(tainted[0]["creator_take"]) == {},
          str(bw.find_hits(tainted[0]["creator_take"])))
    check("② 旁白里的煽动词也清", bw.find_hits(tainted[0]["segment_narration"]) == {},
          tainted[0]["segment_narration"])

    check("② 词表单一真源（门禁与生成共用）", BANNED is bw.GROUPS)
    block = bw.prompt_block()
    check("② prompt 块含「史上」与绝对化标题", "史上" in block and "禁用词清单" in block, block.splitlines()[0])

    from src.hotspot_extractor import SYSTEM_PROMPT
    check("② SYSTEM_PROMPT 已注入禁用清单", "禁用词清单" in SYSTEM_PROMPT and "<<BANNED_WORDS_BLOCK>>" not in SYSTEM_PROMPT,
          f"len={len(SYSTEM_PROMPT)}")
    check("② SYSTEM_PROMPT 要求专名进旁白", "至少有一个出现在分镜旁白" in SYSTEM_PROMPT)

    # 门禁与生成期一致：scrub 过的分镜不再被门禁以禁词拦
    clean = [{"scene_index": 0, "creator_take": tainted[0]["creator_take"],
              "segment_narration": "讲的是本地部署这条路线，参数规模压得很低，跑在旧笔电上也能动。"}]
    errs2 = [e for e in check_creator_takes(clean, "") if "含" in e]
    check("② 清洗后门禁不再报禁词", not errs2, str(errs2))

    # 早闸门要在 expand 步就能拦（不靠 TTS 步）
    exe_src = (PROJ / "src/pipeline/executors.py").read_text(encoding="utf-8")
    check("② 早闸门挂在 exec_expand_script 内", "脚本早闸门未通过" in exe_src
          and exe_src.index("脚本早闸门未通过") < exe_src.index("def _prepare_props"), "顺序正确")
    check("② 早闸门结果落盘可审计", "script_gate.json" in exe_src)

    # ── ③ 中文词边界护栏（真机踩到的坑）─────────────────────────
    # tokeneconomizer-1 的 creator_take 里本来是「压缩历史上下文」，
    # 盲替换会变成「压缩历很少见下文」，而门禁也把「历史上」误判成绝对化词。
    keep = "同类方案大多是压缩历史上下文，这个是直接砍工具表。"
    out3, log3 = bw.scrub(keep)
    check("③ 「历史上」不被替换", out3 == keep and log3 == [], f"{out3} | {log3}")
    check("③ 「历史上」不再被判绝对化", bw.find_hits(keep) == {}, str(bw.find_hits(keep)))
    check("③ 「绝对值/唯一标识/第一版」正常用法不换",
          bw.scrub("算绝对值、唯一标识符、第一版")[1] == [],
          str(bw.scrub("算绝对值、唯一标识符、第一版")))
    real_bad = "这条是史上最强的一次发布，绝对领先。"
    out4, log4 = bw.scrub(real_bad)
    check("③ 真正的绝对化照换", "史上" not in out4 and "绝对" not in out4, f"{out4} | {log4}")

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
