"""简介三源对齐（2026-11-25 · 抖音三处卡点之③）。

同一段简介在流水线里存在三份副本：

  1. `materials/<date>_<slug>.json` 的 `body`   ← 用户交付的**唯一真源**
  2. `output/<date>/<run>/manifest.json` 的 `body`（intake 时写下的快照）
  3. `output/<date>/<run>/draft_script.json` 的 `video_desc`（生成期覆盖后的结果）

问题是三份各自可写：改物料不会回灌 run 里的快照，改 draft 又会被下一次
`material_body_desc()` 覆盖回去 —— 表现为「改一处被另一处覆盖」，
而发布时比的是第三份，出错只能靠回读文本猜。

这里的口径：
  * 有物料 → 物料赢；把 manifest / draft 同步成物料原文（幂等，一致就不写）。
  * 没物料 → 谁有内容用谁；**manifest 与 draft 内容不一致且无物料可裁决 → fail-closed**，
    绝不猜一个去发（发错文案比不发更糟）。
  * 仅空白/换行差异算「已被平台排版改写」，按物料原文回填（不报错，记 divergences）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

EVIDENCE_NAME = "desc_sync.json"


def _norm(s: Any) -> str:
    """比对口径：去掉全部空白（换行/空格/零宽由调用方先清）。"""
    return re.sub(r"\s+", "", str(s or "").replace("\u200b", "").replace("\xa0", " "))


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 缺/坏文件都当作「没有这一份」
        return {}


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_sources(run_dir: str | Path, material_path: Optional[str] = None) -> Dict[str, Any]:
    """读三份简介及其来源路径。material_path 显式给定时优先（否则读 material_binding.json）。"""
    run = Path(run_dir)
    recorded_sha = ""
    if not material_path:
        src_meta = _read_json(run / "material_source.json")
        material_path = str(src_meta.get("path") or "")
        recorded_sha = str(src_meta.get("body_sha256") or "")
    if not material_path:
        binding = _read_json(run / "material_binding.json")
        material_path = (binding.get("source") or binding.get("material_path")
                         or binding.get("path") or "")
    material = _read_json(Path(material_path)) if material_path else {}
    manifest = _read_json(run / "manifest.json")
    draft = _read_json(run / "draft_script.json")
    import hashlib
    _mbody = str(material.get("body") or "")
    return {
        "material_path": str(material_path or ""),
        "material_sha": hashlib.sha256(_mbody.encode("utf-8")).hexdigest()[:16] if _mbody else "",
        "material_sha_at_intake": recorded_sha,
        "material_body": _mbody,
        "manifest_body": str(manifest.get("body") or ""),
        "draft_desc": str(draft.get("video_desc") or ""),
        "_paths": {"manifest": run / "manifest.json", "draft": run / "draft_script.json"},
        "_raw": {"manifest": manifest, "draft": draft},
    }


def sync_desc(run_dir: str | Path, material_path: Optional[str] = None,
              apply: bool = True) -> Dict[str, Any]:
    """把 run 里的简介对齐到唯一真源；返回证据 dict（也落 desc_sync.json）。"""
    src = load_sources(run_dir, material_path)
    mat, man, draft = src["material_body"], src["manifest_body"], src["draft_desc"]

    divergences = []
    if src.get("material_sha_at_intake") and src.get("material_sha") \
            and src["material_sha_at_intake"] != src["material_sha"]:
        divergences.append("物料正文在 intake 之后被修改过（按物料原文回填）")
    if man and _norm(man) != _norm(mat or man):
        divergences.append("manifest.body 与物料正文不一致")
    if draft and _norm(draft) != _norm(mat or draft):
        divergences.append("draft.video_desc 与物料正文不一致")

    if mat.strip():
        truth, truth_text = "material.body", mat
    elif man.strip():
        truth, truth_text = "manifest.body", man
    elif draft.strip():
        truth, truth_text = "video_desc", draft
    else:
        result = {"ok": False, "truth": "", "error": "DESC_EMPTY：三源都没有正文",
                  "divergences": divergences, "changed": {}, "material_path": src["material_path"]}
        _write_evidence(Path(run_dir), result, apply)
        return result

    # 无物料裁决时，manifest 与 draft 内容不同 → 不许猜
    if truth == "manifest.body" and draft.strip() and _norm(draft) != _norm(man):
        result = {"ok": False, "truth": truth,
                  "error": "DESC_SOURCES_CONFLICT：无物料可裁决，manifest 与 draft 正文不一致",
                  "divergences": divergences, "changed": {}, "material_path": src["material_path"]}
        _write_evidence(Path(run_dir), result, apply)
        return result

    changed: Dict[str, Any] = {}
    if man != truth_text:
        changed["manifest"] = {"from_len": len(man), "to_len": len(truth_text)}
    if draft != truth_text:
        changed["draft"] = {"from_len": len(draft), "to_len": len(truth_text)}

    if apply and changed:
        run = Path(run_dir)
        if "manifest" in changed:
            raw = dict(src["_raw"]["manifest"])
            raw["body"] = truth_text
            _write_json(src["_paths"]["manifest"], raw)
        if "draft" in changed:
            raw = dict(src["_raw"]["draft"])
            raw["video_desc"] = truth_text
            raw["video_desc_source"] = truth
            _write_json(src["_paths"]["draft"], raw)

    result = {"ok": True, "truth": truth, "error": "",
              "divergences": divergences, "changed": changed,
              "material_path": src["material_path"],
              "len": len(truth_text)}
    _write_evidence(Path(run_dir), result, apply)
    return result


def _write_evidence(run_dir: Path, result: Dict[str, Any], apply: bool) -> None:
    if not apply:
        return
    try:
        _write_json(Path(run_dir) / EVIDENCE_NAME, result)
    except Exception:  # noqa: BLE001 — 取证失败不能影响发布
        pass
