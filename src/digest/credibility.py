"""速报可信度分级（SPEC-20261120 · 第三处 R6~R10）。

四档：official / media / paper / rumor。
判定**以源为准，不以文案为准** —— 同一条被 X 转发仍然是 rumor。

`DIGEST_CREDIBILITY=off` 时整层降级为改造前行为（一行回滚，R10）。
"""
from __future__ import annotations

import os
from typing import Any, Dict

LEVELS = ("official", "media", "paper", "rumor")

# 源 → 档位。新增信源时**必须**在这里登记，否则按 media 兜底（见 R10）。
SOURCE_TIER: Dict[str, str] = {
    # ── 官方：公司/实验室官方博客、新闻室、changelog ──────────────
    "openai": "official",
    "anthropic": "official",
    "deepmind": "official",
    "googleai": "official",
    "metaai": "official",
    "msr": "official",
    "nvidia": "official",
    "huggingface": "official",
    # ── 国内厂商官方出口（2026-11-25 增补；官网/技术博客/GitHub 均按官方层）──
    "zhipu": "official",      # 智谱 zhipuai.cn 研究列表
    "minimax": "official",    # MiniMax 官网博客
    "deepseek": "official",   # DeepSeek API Docs sitemap（news/*）
    "kimi": "official",       # Kimi/Moonshot 开放平台博客
    "qwen": "official",       # 通义 Qwen 官方博客 RSS
    "hunyuan": "official",    # 腾讯混元 GitHub releases
    "stepfun": "official",    # 阶跃星辰 GitHub releases
    "modelbest": "official",  # 面壁 OpenBMB GitHub releases
    # ── 具名权威媒体 ─────────────────────────────────────────────
    "reuters": "media",
    "arstechnica": "media",
    "verge": "media",
    "ieee": "media",
    "electrek": "media",
    "techmeme": "media",
    # GitHub  Trending 有仓库链接可核（不是爆料），按 media 处理
    "github": "media",
    "hackernews": "media",
    # ── 论文 ────────────────────────────────────────────────────
    "hf": "paper",
    "arxiv": "paper",
    # ── 爆料：X / Reddit / 匿名 ──────────────────────────────────
    "x": "rumor",
    "twitter": "rumor",
    "reddit": "rumor",
}

# 文案特征：无一手来源的爆料口吻（仅用于给 rumor 补标记，不用于把 official 降级）
RUMOR_HINTS = ("泄露", "听说", "内部人士", "爆料", "leak", "leaked", "rumor", "rumour",
               "sources say", "reportedly", "知情人士")


def enabled() -> bool:
    """`DIGEST_CREDIBILITY=off` → 回到改造前行为。"""
    return str(os.environ.get("DIGEST_CREDIBILITY", "")).strip().lower() not in ("off", "0", "false")


def tier_for(source: Any) -> str:
    key = str(source or "").strip().lower()
    return SOURCE_TIER.get(key, "media")


def looks_like_rumor(text: str) -> bool:
    low = str(text or "").lower()
    return any(h in low for h in RUMOR_HINTS)


def assign(item: Dict[str, Any]) -> str:
    """给条目打 `credibility`，返回档位。

    - 缺字段的历史条目按 media（R10，老快照不崩）
    - 已有值且合法则保留（便于测试注入）
    - 同一个源既发博客又发论文时（HF），按 URL/unique_id 细分：`/papers/` → paper
    """
    cur = str(item.get("credibility") or "").strip().lower()
    if cur in LEVELS:
        return cur
    src = str(item.get("source") or "").strip().lower()
    url = str(item.get("url") or "")
    uid = str(item.get("unique_id") or "")
    if src in ("huggingface", "hf") and ("/papers/" in url or uid.startswith("hf_")):
        tier = "paper"
    elif "arxiv.org" in url:
        tier = "paper"
    else:
        tier = tier_for(src)
    item["credibility"] = tier
    return tier


def is_credible(tier: str) -> bool:
    """正文只允许 official / media / paper（R7）。"""
    return tier in ("official", "media", "paper")
