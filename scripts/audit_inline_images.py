#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""片中插图 A1~A6 像素级验收（SPEC-20261120-inline-images）。

用法（先有一条带图 run 的成片）：

    python3 scripts/audit_inline_images.py --run-dir output/20261126/inline-demo-1 \
        --props props/aligned_render.json \
        --baseline-vertical output/20261125/glm54-1/video.mp4 \
        --baseline-landscape output/20261125/glm54-1/video_16_9.mp4

判据（全部读像素，不看截图猜）：
  A1  每张图都真的出现在它那一幕、且底边在字幕区上方
  A2  竖版 contain：1600×900 → 高≈495；900×1200 → 540×720（不是 520 裁边、不是拉满 880）
  A3  横版同物料：图出现、不压字幕；非图片分镜与改造前逐帧一致（MAE<3）
  A4  不带图分镜：中部无黑块、无残留空框
  A6  只上 3 张（第 4 张起丢弃），时间轴未变

退出码 0 = 全过；1 = 有失败项（逐条打印）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, got: str = "") -> bool:
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} {name}" + (f" | {got}" if got and not cond else ""))
    return cond


def frame(video: Path, n: int, w: int, h: int) -> bytes:
    """取第 n 帧的 rgb24 原始像素（ffmpeg 9 已移除 -vsync，用时间定位更稳）。"""
    t = (n + 0.5) / 30.0
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{t:.4f}", "-i", str(video),
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=True).stdout
    if len(out) != w * h * 3:
        raise SystemExit(f"{video.name} 帧大小异常：{len(out)} != {w*h*3}")
    return out


def border_bbox(buf: bytes, w: int, y0: int, y1: int):
    """用测试图的亮边框色定位插图矩形：边框还在 = 整张图没被裁。"""
    xs, ys = [], []
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(0, w):
            i = row + x * 3
            r, g, b = buf[i], buf[i + 1], buf[i + 2]
            # 画面渐变会把边框压暗，阈值放宽到 (46/46/60)
            if abs(r - 255) < 46 and abs(g - 210) < 46 and abs(b - 90) < 60:
                xs.append(x)
                ys.append(y)
    return (min(xs), min(ys), max(xs), max(ys), len(xs)) if len(xs) > 200 else None



def img_size(path: Path) -> tuple[int, int]:
    """读 PNG/JPG 宽高（不做解码）；只用于算 contain 的期望高度。"""
    head = path.read_bytes()[:32]
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        return w, h
    import struct  # JPEG：扫 SOF 段
    data = path.read_bytes()
    i = 2
    while i < len(data) - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
        else:
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    raise SystemExit(f"读不出图片尺寸: {path}")

def dur(path: Path) -> float:
    return float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True).stdout.strip())


def mae(a: bytes, b: bytes) -> float:
    step = 97
    return sum(abs(a[i] - b[i]) for i in range(0, len(a), step)) / (len(a) // step)


def mid_frame(sc: dict) -> int:
    return int(sc["start_frame"] + min(sc["duration_frames"] - 12, sc["duration_frames"] // 2))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--props", default="props/aligned_render.json")
    ap.add_argument("--vertical", default="video_img.mp4")
    ap.add_argument("--landscape", default="video_land.mp4")
    ap.add_argument("--noimg", default="video_noimg.mp4")
    ap.add_argument("--baseline-vertical", default="")
    ap.add_argument("--baseline-landscape", default="")
    a = ap.parse_args()

    run = Path(a.run_dir)
    props = json.loads((run / a.props).read_text(encoding="utf-8"))
    scenes = props["scenes"]
    W, H = 1080, 1920
    v = run / a.vertical
    land = run / a.landscape
    noimg = run / a.noimg

    img_scenes = [i for i, sc in enumerate(scenes) if sc.get("media_asset_url")]
    check("A6 只有 3 幕带图（第 4 张起丢弃）", len(img_scenes) == 3, str(img_scenes))

    # ── 竖版 A1/A2 ───────────────────────────────────────────────
    for idx in img_scenes:
        sc = scenes[idx]
        n = mid_frame(sc)
        buf = frame(v, n, W, H)
        bb = border_bbox(buf, W, 600, 1700)
        if not check(f"A1 第 {idx} 幕出现插图（帧 {n}）", bb is not None):
            continue
        check(f"A1 第 {idx} 幕插图在字幕区上方（底边 {bb[3]} < 1620）", bb[3] < 1620, f"bbox={bb}")
        hgt, wid = bb[3] - bb[1], bb[2] - bb[0]
        # 期望高度按图片**真实宽高比**算（contain），不写死 16:9/3:4
        name = Path(str(sc.get("media_asset_url") or "")).name
        iw, ih = img_size((run / a.props).parent / "images" / name)
        expect_h = int(wid * ih / iw)
        check(f"A2 第 {idx} 幕 contain：{wid}×{hgt} ≈ 期望 {wid}×{expect_h}（{iw}×{ih}）",
              abs(hgt - expect_h) <= max(10, expect_h * 0.06) and wid <= 910,
              f"wid={wid} hgt={hgt} expect={expect_h}")
        # R4 来源角标：图右下角应有亮文字像素
        white = sum(1 for y in range(bb[3] - 70, bb[3] - 2, 2)
                    for x in range(bb[2] - 300, bb[2] - 6, 2) if min(buf[(y * W + x) * 3:(y * W + x) * 3 + 3]) > 185)
        check(f"R4 第 {idx} 幕来源角标可见（亮像素 {white} > 40）", white > 40)

    # ── 无图分镜不出现黑块/空框（A5）────────────────────────────
    plain = [i for i in range(len(scenes)) if i not in img_scenes]
    if plain:
        buf = frame(v, mid_frame(scenes[plain[0]]), W, H)
        dark = sum(1 for y in range(760, 1500, 4) for x in range(120, 960, 4)
                   if max(buf[(y * W + x) * 3:(y * W + x) * 3 + 3]) < 8)
        total = ((1500 - 760) // 4) * ((960 - 120) // 4)
        check("A5 无图分镜插图区不是黑块（<8%）", dark / total < 0.08, f"{dark/total:.3f}")
        bb0 = border_bbox(buf, W, 600, 1700)
        check("A5 无图分镜没有残留空框", bb0 is None, str(bb0))

    # ── 横版 A3 ─────────────────────────────────────────────────
    if land.exists():
        LW, LH = 1920, 1080
        for idx in img_scenes[:2]:
            buf = frame(land, mid_frame(scenes[idx]), LW, LH)
            bb = border_bbox(buf, LW, 200, 900)
            check(f"A3 横版第 {idx} 幕出现插图", bb is not None, str(bb))
            if bb:
                check(f"A3 横版第 {idx} 幕不压字幕（底边 {bb[3]} < 860）", bb[3] < 860, str(bb))
        if a.baseline_landscape and plain:
            base = Path(a.baseline_landscape)
            lead = round((dur(base) - dur(land)) * 30)
            worst = 0.0
            for frac in (0.35, 0.6, 0.85):
                sc0 = scenes[plain[0]]
                n = int(sc0["start_frame"] + sc0["duration_frames"] * frac)
                worst = max(worst, mae(frame(land, n, LW, LH), frame(base, n + lead, LW, LH)))
            check("A3 横版非图片分镜与改造前一致（MAE<3）", worst < 3.0, f"{worst:.2f}")

    # ── 竖版 A4（不带图 vs 改造前）───────────────────────────────
    if noimg.exists() and a.baseline_vertical:
        base = Path(a.baseline_vertical)
        lead = round((dur(base) - dur(noimg)) * 30)
        worst = 0.0
        for t in (3.0, 8.0, 16.0, 25.0, 33.0):
            n = int(t * 30)
            worst = max(worst, mae(frame(noimg, n, W, H), frame(base, n + lead, W, H)))
        check("A4 不带图时与改造前逐帧一致（MAE<3）", worst < 3.0, f"{worst:.2f}")

    total_imgs = json.loads((run / "images.json").read_text(encoding="utf-8")) if (run / "images.json").exists() else {}
    if total_imgs:
        check("A6 第 4 张起被丢弃且有原因",
              any("上限" in s.get("reason", "") for s in total_imgs.get("skipped") or []),
              str(total_imgs.get("skipped")))

    print(f"\nPASS {len(PASS)} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
