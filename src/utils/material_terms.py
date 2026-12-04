"""物料专有名词保真：至少 1 个英文专名要进分镜旁白。

为什么需要
----------
2026-11-23 用户反馈：`expand_script` 会把物料里的英文专名洗掉，片子旁白**零次**提到
模型名/工具名（实测 tokeneconomizer-1/2 旁白命中 0 个术语），看起来像泛泛而谈、没吸引力。
专名是这条片子的「锚点」：观众靠它判断「讲的是不是那个东西」。

判据
----
1. 从物料 title + body 抽「强术语」：英文 token，去掉停用词，要求
   首字母大写 / 含数字点号 / 驼峰 / 全大写（≥2 字），长度 ≥3（MoE 这类驼峰够用）
2. 强术语里**至少 1 个**出现在某个分镜旁白（或 hook_narration）中，比较忽略大小写
3. 物料显式 `require_terms: false` 或环境 `SKIP_TERMS_GATE=1` 时跳过（历史 run 重算用）

不做的
------
· 不强制全命中（物料里常带人名/公司名拆分碎片，全命中会误杀）
· 不改写旁白（保真优先，缺了就报错让人/模型改，不静默凑数）
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

# 英文功能词/泛义词，不构成「专名」
STOP: frozenset[str] = frozenset("""
the and for with from that this are was were has have had its their our you your
new now can will not but all any how why what when who which more most than then
ai llm api app sdk cli web ios mac pro max plus lite beta demo docs blog post news
vs via per etc inc ltd github git hub token model models data code open source
""".split())

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9.\-+_]{1,}")
_MIN_LEN = 2


def _is_strong(tok: str) -> bool:
    if len(tok) < _MIN_LEN or tok.lower() in STOP:
        return False
    if re.fullmatch(r"[a-z]+", tok):          # 全小写短词基本是普通英文，不算专名
        return False
    return True


def extract_terms(text_or_material: Any) -> List[str]:
    """从物料（dict）或纯文本抽强术语，按出现顺序去重（忽略大小写）。"""
    if isinstance(text_or_material, dict):
        text = " ".join(str(text_or_material.get(k) or "") for k in ("title", "body", "summary", "desc"))
    else:
        text = str(text_or_material or "")
    out: List[str] = []
    seen: set[str] = set()
    for raw in _TOKEN_RE.findall(text):
        tok = raw.strip(".-+_")
        if not _is_strong(tok):
            continue
        low = tok.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(tok)
    return out


def _scene_texts(scenes: Iterable[Any]) -> List[str]:
    texts: List[str] = []
    for sc in scenes or []:
        if not isinstance(sc, dict):
            continue
        for field in ("segment_narration", "hook_narration"):
            v = sc.get(field)
            if v:
                texts.append(str(v))
    return texts


def narrate_coverage(terms: Sequence[str], scenes: Iterable[Any]) -> Tuple[List[str], List[str]]:
    """返回 (命中的术语, 未命中的术语)。"""
    blob = " ".join(_scene_texts(scenes)).lower()
    hit = [t for t in terms if t.lower() in blob]
    miss = [t for t in terms if t.lower() not in blob]
    return hit, miss


def enabled(material: Dict[str, Any] | None = None) -> bool:
    if os.environ.get("SKIP_TERMS_GATE") == "1":
        return False
    mat = material or {}
    for key in ("require_terms", "require_proper_nouns"):
        if key in mat and mat.get(key) is False:
            return False
    return True


def check_terms(material: Dict[str, Any] | None, scenes: Iterable[Any],
                require_hits: int = 1) -> List[str]:
    """返回错误列表；空列表 = 通过。"""
    mat = material or {}
    if not enabled(mat):
        return []
    terms = extract_terms(mat)
    if not terms:
        return []                              # 物料本身没有英文专名 → 不适用
    hit, miss = narrate_coverage(terms, scenes)
    if len(hit) >= require_hits:
        return []
    return [
        f"TERMS_MISSING: 物料专有名词 {terms[:8]} 一个都没进旁白"
        f"（命中 {len(hit)}/{len(terms)}，要求 ≥{require_hits}）——"
        f"旁白必须点名至少一个模型名/工具名，否则观众不知道在讲什么"
    ]


def report(material: Dict[str, Any] | None, scenes: Iterable[Any]) -> Dict[str, Any]:
    mat = material or {}
    terms = extract_terms(mat)
    hit, miss = narrate_coverage(terms, scenes)
    return {
        "terms": terms,
        "hits": hit,
        "missing": miss,
        "coverage": round(len(hit) / len(terms), 3) if terms else None,
        "enabled": enabled(mat),
    }
