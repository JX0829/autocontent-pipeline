#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""片中插图回归（SPEC-20261120-inline-images · R2/R3/R6/R7 的真值部分）。

用本地 HTTP 服务真下真传（含 404），不 mock 网络：
  · 正常图 → 落到 props/images/，props.scenes 绑定 scene_index / source / visual_type
  · 坏 URL(404) → 该图跳过、不挂分镜、整片继续（R7）
  · 缺 source / 缺 scene_index / 越界 / 第 4 张 → 丢弃并告警（R3/R6）
  · 同一 URL 二次调用走缓存，不重复下载（cache_hits）
"""
import json
import os
import sys
import tempfile
import threading
import zlib
import struct
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(ROOT))

from src.utils.inline_images import MAX_IMAGES, apply_images, stage_images  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, got=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} {name}" + (f" | {got}" if got and not cond else ""))


def make_png(path: Path, w: int, h: int, rgb=(40, 70, 120)):
    """最小 PNG 编码（不依赖 Pillow）：纯色 + 4px 亮边框，便于肉眼/像素判别裁切。"""
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            if x < 4 or y < 4 or x >= w - 4 or y >= h - 4:
                row += bytes((255, 210, 90))
            else:
                row += bytes(rgb)
        rows.append(bytes(row))
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


tmp = Path(tempfile.mkdtemp())
site = tmp / "site"
make_png(site / "wide.png", 1600, 900)
make_png(site / "portrait.png", 900, 1200, (90, 60, 40))
make_png(site / "third.png", 1200, 800, (30, 110, 80))
make_png(site / "fourth.png", 1200, 800, (110, 40, 110))


class H(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        p = site / self.path.lstrip("/")
        if not p.exists():
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"not found")
            return
        body = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # 静音
        return


srv = HTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{port}"
os.environ["AUTOCONTENT_IMAGE_CACHE"] = str(tmp / "cache")

LOGS = []
log = LOGS.append

# ── R2/R3/R6/R7：一个物料把六种情况全覆盖 ────────────────────────
material = {
    "title": "t",
    "body": "b",
    "images": [
        {"url": f"{base}/wide.png", "source": "官网截图", "scene_index": 1},
        {"path": str(site / "portrait.png"), "source": "智谱官方", "scene_index": 3},
        {"url": f"{base}/missing.png", "source": "坏链测试", "scene_index": 2},
        {"url": f"{base}/third.png", "source": "官方博客", "scene_index": 4},
        {"url": f"{base}/fourth.png", "source": "第 4 张", "scene_index": 0},   # R6 上限
        {"url": f"{base}/third.png", "scene_index": 1},                          # 缺 source
        "https://example.com/plain-string.png",                                  # 字符串形态
        {"url": f"{base}/third.png", "source": "越界", "scene_index": 9},         # 越界
    ],
}
props = {"scenes": [{"scene_index": i, "visual_type": "stat_chart"} for i in range(5)]}
props_dir = tmp / "run" / "props"
report = stage_images(material, scene_count=5, props_dir=props_dir,
                      public_prefix="runs/demo-1", log=log)
apply_images(props, report)

attached = report["attached"]
check("R2 两张可用图落盘并绑定幂等", len(attached) == 3,
      str([(a["scene_index"], a["source"]) for a in attached]))
check("R2 落盘文件真实存在且是 PNG",
      all(Path(a["file"]).exists() and Path(a["file"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
          for a in attached), str([a["file"] for a in attached]))
check("R2 props 里的相对路径带 run 前缀（staticFile 可读）",
      all(str(sc.get("media_asset_url", "")).startswith("runs/demo-1/images/") for sc in props["scenes"]
          if sc.get("media_asset_url")), str([sc.get("media_asset_url") for sc in props["scenes"]]))
check("R2 绑定的分镜 visual_type 自动改成 media_showcase",
      [sc["visual_type"] for sc in props["scenes"]].count("media_showcase") == 3,
      str([sc["visual_type"] for sc in props["scenes"]]))
check("R3 每张图带 source 落进 props",
      all(sc.get("media_source") for sc in props["scenes"] if sc.get("media_asset_url")), "")

reasons = " | ".join(s["reason"] for s in report["skipped"])
check("R7 404 的图被跳过且不挂分镜",
      any("404" in s["reason"] or "URL" in s["reason"] or "HTTP" in s["reason"] for s in report["skipped"]),
      reasons)
check("R3 缺 source 的条目被丢弃", any("缺 source" in s["reason"] for s in report["skipped"]), reasons)
check("R3 字符串形态（无 scene_index）被丢弃",
      any("缺少 source/scene_index" in s["reason"] for s in report["skipped"]), reasons)
check("R3 scene_index 越界被丢弃", any("越界" in s["reason"] for s in report["skipped"]), reasons)
check(f"R6 第 {MAX_IMAGES + 1} 张起被丢弃",
      any("上限" in s["reason"] for s in report["skipped"]), reasons)
check("R7 日志里有 [images] skip 证据",
      any("skip" in line for line in LOGS), str(LOGS[:3]))

# 缓存：同一 URL 再来一次，不重复下载
props2 = {"scenes": [{"scene_index": i} for i in range(5)]}
report2 = stage_images({"images": [{"url": f"{base}/wide.png", "source": "官网截图", "scene_index": 1}]},
                       scene_count=5, props_dir=tmp / "run2" / "props",
                       public_prefix="runs/demo-2", log=log)
check("R2 同 URL 二次调用走缓存（不重复下载）", report2["cache_hits"] == 1, json.dumps(report2)[:120])

# 全坏 → 与不带图一致
props3 = {"scenes": [{"scene_index": i, "visual_type": "stat_chart"} for i in range(3)]}
before = json.dumps(props3, sort_keys=True)
r3 = stage_images({"images": [{"url": f"{base}/nope.png", "source": "x", "scene_index": 0}]},
                  scene_count=3, props_dir=tmp / "run3" / "props", public_prefix="runs/demo-3", log=log)
apply_images(props3, r3)
check("R7 全部失败 → props 分镜不被改动",
      [sc["visual_type"] for sc in props3["scenes"]] == ["stat_chart"] * 3
      and all("media_asset_url" not in sc for sc in props3["scenes"]), json.dumps(props3)[:160])

# 无 images 字段
r4 = stage_images({"title": "t"}, scene_count=3, props_dir=tmp / "run4", public_prefix="runs/demo-4", log=log)
check("R7 物料没声明 images → 不动任何东西", r4["attached"] == [] and r4["declared"] == 0)

srv.shutdown()
print(f"\nPASS {len(PASS)} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
sys.exit(1 if FAIL else 0)
