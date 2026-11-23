"""违禁/绝对化词表 —— **单一真源**（生成期过滤 + 发布前门禁共用一份）。

为什么单独抽出来
--------------
2026-11-23 事故：`creator_take` 生成了「史上」这种绝对化词，被自家门禁拦，
片子白跑 10 分钟（expand + TTS 全做完才在 TTS 步 raise）。
根因是**词表只存在于「事后门禁」，生成 prompt 和生成后处理都没用它**。

用法
----
    from src.utils.banned_words import GROUPS, scrub_takes, find_hits, prompt_block

    scrub_takes(scenes)            # 生成后确定性替换，返回替换记录
    find_hits(text)                # 还剩哪些词（清洗后仍命中 → 交给门禁）
    prompt_block()                 # 拼进 LLM prompt 的「禁用词」段落
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

ABSOLUTE: Tuple[str, ...] = (
    "最好", "最强", "第一", "唯一", "绝对", "百分百", "史上", "顶级", "最高级",
    "最佳", "最优", "无敌", "全网首发", "史无前例", "前所未有", "遥遥领先", "天花板",
)
INFLAME: Tuple[str, ...] = (
    "震惊", "炸了", "封杀", "内幕", "重磅", "突发", "崩了", "完蛋", "彻底凉",
)
DRAIN: Tuple[str, ...] = (
    "加V", "加v", "私信我", "公众号", "二维码", "主页置顶", "后台回复", "领取源码", "求源码",
)

GROUPS: Dict[str, Tuple[str, ...]] = {
    "绝对化": ABSOLUTE,
    "煽动": INFLAME,
    "引流": DRAIN,
}

# 生成期确定性替换：只处理「换掉不改语义」的高频硬伤。
# 改不了语义的（如「第一版」里的「第一」是正当用法）不做盲替换 ——
# 交给 find_hits 报出来，由生成方改写或人工处理，绝不静默放行。
REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    ("史上最强", "这一代很强"),
    ("史上最", "很少见地"),
    ("史上", "很少见"),
    ("史无前例", "很少见"),
    ("前所未有", "不多见"),
    ("遥遥领先", "领先不少"),
    ("百分百", "基本"),
    ("绝对", "基本"),
    ("唯一", "少见"),
    ("全网首发", "刚发布"),
    ("最高级", "高配"),
    ("天花板", "很难超过"),
    ("最强", "很强"),
    ("最好", "不错"),
    ("最佳", "合适"),
    ("最优", "较优"),
    ("无敌", "很强"),
    ("顶级", "高端"),
    # 煽动
    ("震惊", "让人意外"),
    ("炸了", "火了"),
    ("封杀", "限制"),
    ("内幕", "细节"),
    ("重磅", "重要"),
    ("突发", "刚刚"),
    ("崩了", "挂了"),
    ("完蛋", "麻烦"),
    ("彻底凉", "很难"),
)


def find_hits(text: str) -> Dict[str, List[str]]:
    """返回 {类别: [命中的词]}；空 dict 代表干净。

    走 `_guarded_find`：避开「历史上」「绝对值」「唯一标识」「第一版」这类正常用法，
    否则门禁会把正常词当绝对化词拦（实测：tokeneconomizer-1 的「历史上上下文」被误判）。
    """
    t = str(text or "")
    out: Dict[str, List[str]] = {}
    for kind, words in GROUPS.items():
        hit = [w for w in words if _guarded_find(t, w)]
        if hit:
            out[kind] = hit
    return out


# 替换护栏：中文没有词边界，盲替换会毁掉正常词。
# 实测踩到的坑：creator_take 里的「历史上上下文」被替换成「历很少见下文」（史上→很少见）。
# prev = 前面是这些字时不替换；next = 后面是这些字时不替换。
GUARDS: Dict[str, Dict[str, str]] = {
    "史上": {"prev": "历"},                      # 历史上（正常） vs 史上最强（绝对化）
    "绝对": {"next": "值零温对误差"},            # 绝对值/绝对零度（正常）
    "唯一": {"next": "标键性号索引约束值id"},     # 唯一标识/唯一键（正常）
    "第一": {"next": "版线阶段次代步批集条位周年月天时二三四季"},  # 第一版/第一阶段（正常）
    "顶级": {"prev": "超"},                      # 超顶级？少见，保守跳过
    "最强": {"next": "化"},                      # 最强化的？罕见
    "重要": {"prev": "不"},                      # 不重要（正常语气）
}


def _guarded_find(text: str, bad: str) -> List[int]:
    """返回可以安全替换的位置（避开 GUARDS 里声明的正常用法）。"""
    g = GUARDS.get(bad) or {}
    prev_set = g.get("prev") or ""
    next_set = g.get("next") or ""
    out: List[int] = []
    start = 0
    while True:
        i = text.find(bad, start)
        if i < 0:
            break
        prev_ch = text[i - 1] if i > 0 else ""
        next_ch = text[i + len(bad)] if i + len(bad) < len(text) else ""
        if (prev_set and prev_ch and prev_ch in prev_set) or (next_set and next_ch and next_ch in next_set):
            start = i + len(bad)
            continue
        out.append(i)
        start = i + len(bad)
    return out


def scrub(text: str) -> Tuple[str, List[str]]:
    """确定性替换一轮（带中文词边界护栏），返回 (新文本, 被替换的词对记录)。"""
    s = str(text or "")
    done: List[str] = []
    for bad, good in REPLACEMENTS:
        positions = _guarded_find(s, bad)
        if not positions:
            continue
        for i in reversed(positions):          # 从后往前替换，位置不失效
            s = s[:i] + good + s[i + len(bad):]
        done.append(f"{bad}→{good}")
    return s, done


def scrub_takes(scenes: Iterable[Any]) -> List[str]:
    """对每个分镜的 creator_take / segment_narration 做生成期清洗，返回日志行。"""
    log: List[str] = []
    for i, sc in enumerate(scenes or []):
        if not isinstance(sc, dict):
            continue
        idx = sc.get("scene_index", i)
        for field in ("creator_take", "segment_narration", "hook_narration"):
            if field not in sc or not sc.get(field):
                continue
            new, done = scrub(str(sc[field]))
            if done:
                sc[field] = new
                log.append(f"[scene {idx}] {field}: {'、'.join(done)}")
    return log


def prompt_block() -> str:
    """拼进 prompt 的禁用词清单（生成阶段就把坑堵住）。"""
    lines = ["【禁用词清单·出现即判定失败，必须换说法】"]
    for kind, words in GROUPS.items():
        lines.append(f"  · {kind}：{'、'.join(words)}")
    lines.append("  替代写法示例：最强→很强/领先不少；史上首次→刚发布；绝对→基本；"
                 "震惊→意外；封杀→限制；内幕→细节。")
    return "\n".join(lines)
