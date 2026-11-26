"""片中插图 · 物料图片落盘与分镜绑定（SPEC-20261120-inline-images R2/R3/R6/R7）。

物料侧声明（`images` 数组，每条一项）：

    "images": [
      {"url": "https://example.com/glm54.png", "source": "智谱官方", "scene_index": 1},
      {"path": "/abs/or/rel/local.png",        "source": "官网截图", "scene_index": 3}
    ]

硬约束（按 spec）：
  · 每条必须带 `source` 与 `scene_index`；缺一个 → 丢弃并告警（R3，不许静默挂错分镜）
  · `scene_index` 越界 → 丢弃并告警（R3）
  · 整片最多 3 张，第 4 张起丢弃并告警（R6）
  · 单张失败（404/不是图）→ 该分镜降级成普通文字分镜，整片不许失败（R2/R7）
  · 全部失败 → 与不带图时完全一致（R7）

落盘：`props/images/<sha1-16>.<ext>`，props 里写 `runs/<run_id>/images/<file>`（与 audio_src 同前缀，
渲染层 staticFile() 直接可读，无需新增静态路由）。同一 URL 走缓存，不重复下载。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

MAX_IMAGES = 3
MAX_BYTES = 12 * 1024 * 1024
_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"
_IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}


def _sha16(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _cache_dir() -> Path:
    root = Path(os.environ.get("AUTOCONTENT_IMAGE_CACHE") or "")
    if root.is_absolute():
        return root
    proj = Path(__file__).resolve().parent.parent.parent
    return proj / "cache" / "inline_images"


def _guess_ext(path_or_url: str, content_type: str = "") -> str:
    ext = Path(re.sub(r"[?#].*$", "", path_or_url)).suffix.lower()
    if ext in _IMG_EXT:
        return ".jpg" if ext == ".jpeg" else ext
    ct = (content_type or "").lower()
    for key, val in (("png", ".png"), ("jpeg", ".jpg"), ("webp", ".webp"), ("gif", ".gif")):
        if key in ct:
            return val
    return ".jpg"


def _is_url(s: str) -> bool:
    return str(s).lower().startswith(("http://", "https://"))


def _material_base_dir() -> Path | None:
    p = os.environ.get("AUTOCONTENT_MATERIAL_PATH")
    if p and Path(p).exists():
        return Path(p).resolve().parent
    return None


def _download(url: str, dest: Path) -> Tuple[bool, str]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=15) as resp:
            ctype = resp.headers.get("Content-Type", "")
            if not ctype.lower().startswith("image/"):
                return False, f"不是图片（Content-Type={ctype or '?'}）"
            data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                return False, f"超过 {MAX_BYTES // 1024 // 1024}MB"
            if not data:
                return False, "空响应"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return True, ""
    except Exception as exc:  # noqa: BLE001 — 单图失败绝不拖垮整片
        return False, f"{type(exc).__name__}: {exc}"


def _copy_local(src: str, dest: Path) -> Tuple[bool, str]:
    p = Path(src).expanduser()
    if not p.is_absolute():
        base = _material_base_dir()
        p = (base / p) if base else (Path.cwd() / p)
    if not p.exists():
        return False, "本地文件不存在"
    if p.suffix.lower() not in _IMG_EXT:
        return False, f"不是图片后缀（{p.suffix or '无'}）"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(p, dest)
    return True, ""


def stage_images(material: Dict[str, Any] | None, *, scene_count: int,
                 props_dir: Path | str, public_prefix: str,
                 log=print) -> Dict[str, Any]:
    """把物料 `images` 落到 props/images/，返回 {attached, skipped}（不改 props）。"""
    mat = material or {}
    raw = mat.get("images") or []
    props_dir = Path(props_dir)
    out_dir = props_dir / "images"
    attached: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    cache_hit = 0

    if not isinstance(raw, list) or not raw:
        log("[images] 物料未声明 images，按纯文字渲染")
        return {"attached": [], "skipped": [], "cache_hits": 0, "declared": 0}

    used_scenes: set[int] = set()
    for idx, item in enumerate(raw):
        # R3：字符串形态没有 source / scene_index，一律丢（不许猜）
        if not isinstance(item, dict):
            reason = "缺少 source/scene_index（只给了字符串，无法对上分镜）"
            skipped.append({"index": idx, "entry": str(item)[:80], "reason": reason})
            log(f"[images] skip {str(item)[:60]} 原因={reason}")
            continue
        src = str(item.get("url") or item.get("path") or item.get("src") or "").strip()
        source = str(item.get("source") or "").strip()
        _si = item.get("scene_index")
        try:
            scene_index = int(_si) if _si is not None else -1
        except (TypeError, ValueError):
            scene_index = -1
        if not src:
            skipped.append({"index": idx, "entry": "", "reason": "缺 url/path"})
            log(f"[images] skip 第 {idx + 1} 项 原因=缺 url/path")
            continue
        if not source:
            skipped.append({"index": idx, "entry": src, "reason": "缺 source（不能署名就不许上画面）"})
            log(f"[images] skip {src[:60]} 原因=缺 source")
            continue
        if scene_index < 0 or scene_index >= scene_count:
            skipped.append({"index": idx, "entry": src,
                            "reason": f"scene_index={item.get('scene_index')} 越界（共 {scene_count} 幕）"})
            log(f"[images] skip {src[:60]} 原因=scene_index 越界（{item.get('scene_index')}/{scene_count}）")
            continue
        if len(attached) >= MAX_IMAGES:
            skipped.append({"index": idx, "entry": src,
                            "reason": f"超过上限 {MAX_IMAGES} 张（多了像 PPT，平台易判搬运）"})
            log(f"[images] skip {src[:60]} 原因=超过 {MAX_IMAGES} 张上限")
            continue
        if scene_index in used_scenes:
            skipped.append({"index": idx, "entry": src, "reason": f"第 {scene_index} 幕已有插图"})
            log(f"[images] skip {src[:60]} 原因=第 {scene_index} 幕已有插图")
            continue

        key = _sha16(src)
        if _is_url(src):
            cache = _cache_dir() / f"{key}.img"
            if cache.exists() and cache.stat().st_size > 0:
                cache_hit += 1
                ext = _guess_ext(src, "")
            else:
                ok, why = _download(src, cache)
                if not ok:
                    skipped.append({"index": idx, "entry": src, "reason": why})
                    log(f"[images] skip {src[:70]} 原因={why}")
                    continue
                ext = _guess_ext(src, "")
            dest = out_dir / f"{key}{ext}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(cache, dest)
        else:
            dest = out_dir / f"{key}{Path(re.sub(r'[?#].*$', '', src)).suffix.lower() or '.jpg'}"
            ok, why = _copy_local(src, dest)
            if not ok:
                skipped.append({"index": idx, "entry": src, "reason": why})
                log(f"[images] skip {src[:70]} 原因={why}")
                continue

        used_scenes.add(scene_index)
        rel = f"{public_prefix}/images/{dest.name}"
        attached.append({"scene_index": scene_index, "source": source, "rel": rel,
                         "file": str(dest), "from": src})
        log(f"[images] 第 {scene_index} 幕 ← {src[:60]}（来源：{source}）")

    if not attached:
        log("[images] all skipped：整片按纯文字渲染")
    return {"attached": attached, "skipped": skipped, "cache_hits": cache_hit,
            "declared": len(raw)}


def apply_images(props: Dict[str, Any], report: Dict[str, Any]) -> Dict[str, Any]:
    """把附着的图写进 props.scenes（media_asset_url / media_source / visual_type）。"""
    scenes = props.get("scenes") or []
    by_scene = {int(a["scene_index"]): a for a in (report.get("attached") or [])}
    for sc in scenes:
        try:
            idx = int(sc.get("scene_index"))
        except (TypeError, ValueError):
            continue
        a = by_scene.get(idx)
        if not a:
            continue
        sc["media_asset_url"] = a["rel"]
        sc["media_source"] = a["source"]
        # 图和旁白对上了就按「媒体展示」渲染；不依赖模型自己填 visual_type
        sc["visual_type"] = "media_showcase"
    props["inline_images"] = {"count": len(by_scene),
                              "skipped": report.get("skipped") or []}
    return props
