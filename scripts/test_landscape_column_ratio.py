#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""横版画幅判据回归（2026-11-23 事故）。

事故：inkling2mini 横版已渲出（35.13s / 1920x1080），hook 报左右覆盖率 37.3%/0.0%
判「竖版封面塞横屏」直接 block；同模板 fsdv15 / riemann / minimind 只换了背景
（bg_neural_mesh_v1）就能过 —— 说明旧判据「左右各 8% 带宽 ≥5%」把版式特性当成了错误。

新判据：尺寸(1920x1080) + 内容列宽度占比（竖版内容塞横屏时两侧等宽留白、内容列只占 ~22%）。
边缘覆盖率只写报告，不再拦截。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ / "scripts"))
sys.path.insert(0, str(PROJ))

import landscape_guard as L  # noqa: E402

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


def probe(video) -> tuple[bool, dict]:
    return L.check_landscape(str(video), "")


def main() -> int:
    inkling = PROJ / "output/20261123/inkling2mini-1/video_16_9.mp4"
    if not inkling.exists():
        print(f"SKIP 样本缺失: {inkling}")
        return 2

    ok, rep = probe(inkling)
    check("① inkling2mini 横版放行（本次事故）", ok, f"ratio={rep.get('content_ratio')} "
          f"L/R={rep.get('edge_left')}/{rep.get('edge_right')}")
    check("① 单侧纯背景写入 note 而非拦死", "单侧纯背景" in str(rep.get("note") or ""),
          str(rep.get("note"))[:40])
    check("① 尺寸仍硬判 1920x1080", rep.get("size") == "1920x1080", str(rep.get("size")))

    # 同模板其它成片不得回退
    for name in ("fsdv15-1", "riemann-1", "minimind-1"):
        p = PROJ / f"output/20261122/{name}/video_16_9.mp4"
        if not p.exists():
            continue
        ok2, rep2 = probe(p)
        check(f"② {name} 仍放行", ok2, f"ratio={rep2.get('content_ratio')}")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cover = PROJ / "output/20261122/fsdv15-1/cover.png"
        if not cover.exists():
            cover = next(iter((PROJ / "output").glob("**/cover.png")), None)
        if cover is None:
            print("SKIP 无 cover.png，跳过合成负例")
        else:
            neg = tmp / "neg.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(cover), "-vf",
                            "scale=-1:1080,pad=1920:1080:(ow-iw)/2:0:black",
                            "-t", "1", "-r", "30", str(neg)], check=True)
            ok3, rep3 = probe(neg)
            check("③ 竖版塞横屏仍然拦住", not ok3, str(rep3.get("reason"))[:60])
            check("③ 拦的是「内容列占比」", "内容列只占画布宽" in str(rep3.get("reason")),
                  str(rep3.get("content_ratio")))

            # 模板特征：模板声明更严格的比例时，同一片也要被拦（判据可配置）
            ok4, rep4 = L.check_landscape(str(inkling), "", expect_ratio=0.95)
            check("④ 模板声明 expect_ratio=0.95 → inkling 被拦", not ok4,
                  str(rep4.get("reason"))[:50])
            check("④ 报告带上 template 字段",
                  L.check_landscape(str(inkling), "", template="tech_story")[1].get("template") == "tech_story")

            os.environ["LANDSCAPE_MIN_CONTENT_RATIO"] = "0.95"
            try:
                ok5, _ = probe(inkling)
            finally:
                os.environ.pop("LANDSCAPE_MIN_CONTENT_RATIO", None)
            check("⑤ 环境变量口径可覆盖", not ok5)

            # 尺寸错 → 硬拦（与比例无关）
            bad = tmp / "small.mp4"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(cover), "-vf",
                            "scale=1280:720", "-t", "1", "-r", "30", str(bad)], check=True)
            ok6, rep6 = probe(bad)
            check("⑥ 非 1920x1080 硬拦", not ok6 and "分辨率" in str(rep6.get("reason")),
                  str(rep6.get("reason"))[:40])

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
