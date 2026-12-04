"""速报编排 / 去重 / 板块 / 快照（SPEC-20261114 · T1~T5）。

从 `agents_context/xiao-pin/scripts/fetch_trends.py` 迁入，行为由 `src.digest.config` 决定：
- 配置缺失 → `config.legacy()`（迁移前行为：4 板块 9 条、48h 窗口、顺延补齐）
- `config/trends.yaml` → 新口径（2 板块 5~6 条、5 天窗口、宁缺勿凑、X 三组查询）

快照结构不变（顶层 `{"1": item, ...}`），「回复编号制片」链路零改动。
"""
from __future__ import annotations

import datetime
import json
import logging
import sys
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from src.crawlers.atomic_fetchers import (
    fetch_arxiv_ai_papers,
    fetch_github_trending,
    fetch_huggingface_daily_papers,
    fetch_media_news,
    fetch_official_blog_posts,
    fetch_reddit_ai_hot,
    fetch_twitter_x_tech,
    translate_to_zh,
)

from . import config as digest_config
from . import credibility

TZ_SHANGHAI = ZoneInfo("Asia/Shanghai")
logger = logging.getLogger(__name__)
PAPER_SOURCES = ("hf", "arxiv")

# 信源 → 抓取函数。签名不同，统一在这里适配，编排层只见 (limit, timeout_sec)。
FETCHERS: Dict[str, Callable[..., List[Dict[str, Any]]]] = {
    "blog": lambda limit, timeout_sec, **_: fetch_official_blog_posts(limit=limit, timeout_sec=timeout_sec),
    "media": lambda limit, timeout_sec, **_: fetch_media_news(limit=limit, timeout_sec=timeout_sec),
    "x": lambda limit, timeout_sec, query=None, **_: (
        fetch_twitter_x_tech(query=query, limit=limit, timeout_sec=timeout_sec)
        if query
        else fetch_twitter_x_tech(limit=limit, timeout_sec=timeout_sec)
    ),
    "hf": lambda limit, timeout_sec, **_: fetch_huggingface_daily_papers(limit=limit, timeout_sec=timeout_sec),
    "arxiv": lambda limit, timeout_sec, **_: fetch_arxiv_ai_papers(limit=limit, timeout_sec=timeout_sec),
    "github": lambda limit, timeout_sec, **_: fetch_github_trending(limit=limit, timeout_sec=timeout_sec),
    "reddit": lambda limit, timeout_sec, **_: fetch_reddit_ai_hot(limit=limit, timeout_sec=timeout_sec),
}


def _warn(msg: str) -> None:
    """告警必须落到 stderr —— cron 是 no_agent 纯脚本，stdout 就是速报正文。"""
    print(f"[WARN] {msg}", file=sys.stderr)


# ── 时间 ────────────────────────────────────────────────────────
def parse_to_cst(dt_str: Any) -> Optional[datetime.datetime]:
    if not dt_str:
        return None
    dt_str = str(dt_str).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.datetime.strptime(dt_str[:19], fmt)
            return dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(TZ_SHANGHAI)
        except Exception as exc:
            logger.debug(f"时间格式 {fmt} 解析失败（{dt_str[:19]}）：{type(exc).__name__}")
            continue
    try:
        return parsedate_to_datetime(dt_str).astimezone(TZ_SHANGHAI)
    except Exception as exc:
        logger.debug(f"时间戳无法解析（{dt_str[:32]}）：{type(exc).__name__}: {exc}")
        return None


def is_within_days(dt: Optional[datetime.datetime], days: int, now_cst: datetime.datetime) -> bool:
    if not dt:
        return True  # 没有时间戳的条目交给去重库管，不在这里误杀
    delta = now_cst - dt
    return -datetime.timedelta(hours=2) <= delta <= datetime.timedelta(days=days)


# ── 状态：去重库 + 快照 ──────────────────────────────────────────
def load_seen_trends(path: Optional[str | Path] = None) -> Dict[str, Any]:
    p = Path(path) if path else Path(digest_config.DEFAULTS["paths"]["seen_file"])
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:
            _warn(f"去重库解析失败（按空库处理）：{p} · {type(exc).__name__}: {exc}")
            return {}
    _warn(f"去重库不存在，本轮按空库处理：{p}")
    return {}


def save_seen_trends(seen_dict: Dict[str, Any], path: Optional[str | Path] = None,
                     window_days: Optional[float] = None) -> Path:
    days = (float(window_days) if window_days is not None
            else float(digest_config.legacy()["dedupe_window_days"]))
    p = Path(path) if path else Path(digest_config.DEFAULTS["paths"]["seen_file"])
    p.parent.mkdir(parents=True, exist_ok=True)
    now_ts = time.time()
    window_sec = float(days) * 86400
    cleaned = {k: v for k, v in seen_dict.items() if (now_ts - v.get("timestamp", 0)) < window_sec}
    p.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def mark_item_as_seen(seen_dict: Dict[str, Any], item_id: str, title: str) -> None:
    seen_dict[item_id] = {
        "title": title,
        "timestamp": time.time(),
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def save_digest_snapshot(snapshot: Dict[str, Any], path: Optional[str | Path] = None) -> Path:
    p = Path(path) if path else Path(digest_config.DEFAULTS["paths"]["snapshot_file"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def get_digest_item_by_index(idx_str: str, path: Optional[str | Path] = None) -> Optional[Dict[str, Any]]:
    """按用户回复的编号（'3' / '做3' → 3）从最近一期快照反查条目。"""
    p = Path(path) if path else Path(digest_config.DEFAULTS["paths"]["snapshot_file"])
    if not p.exists():
        return None
    try:
        snapshot = json.loads(p.read_text(encoding="utf-8"))
        return snapshot.get(str(idx_str).strip())
    except Exception as exc:
        logger.warning(f"快照读取失败（{p}）：{type(exc).__name__}: {exc}")
        return None


# ── 过滤 / 去重 ─────────────────────────────────────────────────
def filter_and_dedup(
    candidates: List[Dict[str, Any]],
    seen_dict: Dict[str, Any],
    count: int,
    max_days: Optional[int] = None,
    now_cst: Optional[datetime.datetime] = None,
    fill_gap: bool = True,
    stats: Optional[Dict[str, int]] = None,
) -> List[Dict[str, Any]]:
    """时效门禁 + 去重。

    fill_gap=False 就是 R3 的「宁缺勿凑」：新鲜条目不够就少出，绝不回捞看过的凑数
    （旧行为反向：从有效候选里顺延补齐，这正是「每天都是那几个」的元凶）。

    stats：可选计数器。板块抓空时必须能区分「源真的 0 条」和「候选都被去重窗口吃了」，
    否则正文只能写一句万金油「上游抓取为空」，把去重问题误报成上游故障。
    """
    if now_cst is None:
        now_cst = datetime.datetime.now(TZ_SHANGHAI)
    if stats is None:
        stats = {}
    for k in ("candidates", "out_of_window", "in_seen", "fresh"):
        stats.setdefault(k, 0)
    stats["candidates"] += len(candidates)

    valid_time: List[Dict[str, Any]] = []
    for it in candidates:
        raw_info = it.get("raw", {}) or {}
        raw_pub = raw_info.get("created_at") or raw_info.get("published_at") or it.get("published_at")
        dt_cst = parse_to_cst(raw_pub)
        if max_days is not None and not is_within_days(dt_cst, max_days, now_cst):
            stats["out_of_window"] += 1
            continue
        if dt_cst:
            it["formatted_cst"] = dt_cst.strftime("%Y-%m-%d %H:%M (UTC+8)")
        elif it.get("date_unknown"):
            # 官方列表页/sitemap 没给日期 —— 老老实实说不知道，不许装成「今日实时」
            it["formatted_cst"] = "官网未标日期"
        else:
            it["formatted_cst"] = "今日实时 (UTC+8)"
        valid_time.append(it)

    fresh: List[Dict[str, Any]] = []
    for it in valid_time:
        uid = it.get("unique_id", it.get("url"))
        if uid not in seen_dict:
            fresh.append(it)
            if len(fresh) >= count:
                break
        else:
            stats["in_seen"] += 1

    stats["fresh"] += len(fresh)

    picked = fresh[:count]
    if fill_gap and len(picked) < count:
        # 旧行为（fill_gap=True）：新鲜不够就顺延补齐，允许回捞本窗口内已展示过的条目
        for it in valid_time:
            if it not in picked:
                picked.append(it)
            if len(picked) >= count:
                break
    return picked[:count]



# ── 跨源实体（R1 合并池用）──────────────────────────────────────
def entity_keys(item: Dict[str, Any]) -> List[str]:
    """同一实体的归一化 key：GitHub 用 owner/repo，Reddit 从标题里抽 owner/repo。"""
    raw = item.get("raw", {}) or {}
    keys: List[str] = []
    repo = raw.get("repo") or raw.get("full_name")
    if repo:
        keys.append(str(repo).lower())
    title = f"{raw.get('raw_title', '')} {item.get('title', '')}"
    import re
    for m in re.finditer(r"\b([A-Za-z0-9][\w.-]{0,38}/[A-Za-z0-9][\w.-]{0,38})\b", title):
        keys.append(m.group(1).lower())
    return keys


def merge_pool(items: List[Dict[str, Any]], grouped: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """合并池排序：同源内名次归一化（1.0 = 该源第一）后跨源比较，再按新鲜度断平。

    这样既尊重「GitHub 按今日涨星、Reddit 按新鲜度」各自的排序口径，又不需要把
    stars 和 reddit score 硬凑成一个量纲。
    """
    rank: Dict[int, float] = {}
    for src, lst in grouped.items():
        n = max(len(lst), 1)
        for i, it in enumerate(lst):
            rank[id(it)] = 1.0 - (i / n)

    def recency(it: Dict[str, Any]) -> float:
        dt = parse_to_cst((it.get("raw") or {}).get("published_at") or it.get("published_at"))
        return dt.timestamp() if dt else 0.0

    return sorted(items, key=lambda it: (-rank.get(id(it), 0.0), -recency(it)))


def _stars_today(item: Dict[str, Any]) -> int:
    """真实数据里 stars_today 是带千分位的字符串（'1,925'），不能直接 int()。"""
    import re
    raw = (item.get("raw") or {}).get("stars_today")
    if isinstance(raw, (int, float)):
        return int(raw)
    digits = re.sub(r"[^\d]", "", str(raw or ""))
    return int(digits) if digits else 0


def _sort_source(name: str, items: List[Dict[str, Any]], cfg_src: Dict[str, Any]) -> List[Dict[str, Any]]:
    if cfg_src.get("sort") == "stars_today":
        return sorted(items, key=_stars_today, reverse=True)
    return items


# ── X 三组查询（R4）─────────────────────────────────────────────
def fetch_x_pool(xcfg: Dict[str, Any], fallback_limit: int = 8) -> List[Dict[str, Any]]:
    queries = [q for q in (xcfg.get("queries") or []) if str(q).strip()]
    if not queries:  # 旧行为：一次默认查询
        return fetch_twitter_x_tech(limit=fallback_limit)

    exclude = [e.lower() for e in (xcfg.get("exclude") or [])]
    limit = int(xcfg.get("limit_per_query", 5))
    timeout = int(xcfg.get("timeout_sec", 10))

    merged: List[Dict[str, Any]] = []
    seen_uid = set()
    for q in queries:
        batch = fetch_twitter_x_tech(query=q, limit=limit, timeout_sec=timeout)
        print(f"[X] query={q!r} → {len(batch)} 条", file=sys.stderr)
        for it in batch:
            title_desc = f"{it.get('title', '')} {it.get('desc', '')}".lower()
            if any(word and word in title_desc for word in exclude):
                continue
            uid = it.get("unique_id") or it.get("url")
            if uid in seen_uid:
                continue
            seen_uid.add(uid)
            merged.append(it)

    merged.sort(key=lambda it: (parse_to_cst(
        (it.get("raw") or {}).get("created_at") or it.get("published_at")) or datetime.datetime(1970, 1, 1, tzinfo=TZ_SHANGHAI)
    ), reverse=True)
    return merged


# ── 板块 ────────────────────────────────────────────────────────
def _collect_section(sec: Dict[str, Any], cfg: Dict[str, Any], seen: Dict[str, Any],
                     now_cst: datetime.datetime) -> Tuple[List[Dict[str, Any]], List[str],
                                                           List[Dict[str, Any]], Dict[str, Any]]:
    """按板块配置抓取 + 过滤，返回 (条目, 告警, 线索池条目, 诊断)。

    R7：rumor 一律不进正文，沉到线索池；官方位为空时**不准用 rumor 补位**（R9）。
    诊断（diag）用来在正文里说清「为什么这一块是空的」：源真的 0 条（no_candidates）
    / 候选都被时效窗口挡掉（out_of_window）/ 候选都在去重窗口里出现过（all_seen）
    / 只有 rumor（only_rumor）。以前这四种情况一律写「上游抓取为空」，把去重问题
    误报成上游故障。
    """
    notes: List[str] = []
    total = int(sec["total"])
    used = 0
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    pool: List[Dict[str, Any]] = []
    rumors: List[Dict[str, Any]] = []
    official_sources = [s["name"] for s in sec["sources"] if s["name"] in ("blog", "media")]
    diag: Dict[str, Any] = {"section": sec.get("id"), "sources": [], "stats": {
        "candidates": 0, "out_of_window": 0, "in_seen": 0, "fresh": 0}}

    for src in sec["sources"]:
        name = src["name"]
        if name in PAPER_SOURCES and not cfg.get("papers", True):
            continue
        count = src.get("count", None)
        want = (total - used) if count is None else int(count)
        # 合并池：多取 2 条当备胎 —— 跨源同实体去重会把唯一条目（rd_1 与 gh_high 同仓库）
        # 整条丢掉，不预取备胎时该板块会莫名少一条
        if sec.get("merge"):
            want += 2
        if want <= 0:
            continue
        src_stat = {"name": name, "candidates": 0, "out_of_window": 0,
                    "in_seen": 0, "fresh": 0, "kept": 0, "error": ""}
        try:
            if name == "x":
                raw = fetch_x_pool(cfg.get("x") or {}, fallback_limit=int(src.get("limit", 8)))
            else:
                raw = FETCHERS[name](limit=int(src.get("limit", 6)),
                                     timeout_sec=src.get("timeout_sec", 20),
                                     max_days=src.get("max_days"))
        except Exception as exc:  # 单源失败不拖垮整轮
            notes.append(f"信源 {name} 抓取异常：{type(exc).__name__}: {exc}")
            _warn(notes[-1])
            raw = []
            src_stat["error"] = f"{type(exc).__name__}"

        raw = _sort_source(name, raw, src)
        stats: Dict[str, int] = {}
        picked = filter_and_dedup(raw, seen, count=want,
                                  max_days=src.get("max_days"),
                                  now_cst=now_cst,
                                  fill_gap=bool(cfg.get("fill_gap", True)),
                                  stats=stats)
        src_stat.update({k: stats.get(k, 0) for k in ("candidates", "out_of_window", "in_seen", "fresh")})
        for k, v in stats.items():
            diag["stats"][k] = diag["stats"].get(k, 0) + v

        # 第三处 R6/R7：打可信度档位；rumor 不进正文，沉线索池
        if credibility.enabled():
            keep: List[Dict[str, Any]] = []
            for it in picked:
                tier = credibility.assign(it)
                if credibility.is_credible(tier):
                    keep.append(it)
                else:
                    it["credibility"] = tier
                    rumors.append(it)
                    # 注意：告警里**不写标题**，否则 rumor 文案会从告警行漏进正文
                    notes.append(f"{name} 源 1 条属 {tier}，已沉到线索池（共 {len(rumors)} 条）")
            picked = keep

        src_stat["kept"] = len(picked)
        diag["sources"].append(src_stat)
        grouped[name] = picked
        pool.extend(picked)
        used += len(picked)

    if sec.get("merge"):
        pool = merge_pool(pool, grouped)
        # 跨源同一实体只留一条（GitHub 星标数据更硬，保留先出现的 GitHub 条目）
        kept: List[Dict[str, Any]] = []
        seen_entities: set = set()
        for it in pool:
            keys = set(entity_keys(it))
            if keys & seen_entities:
                notes.append(f"跨源去重：{it.get('unique_id')} 与已选条目同实体，跳过")
                continue
            seen_entities |= keys
            kept.append(it)
        pool = kept[:total]
        if len(pool) < int(sec.get("min_expected", 1)):
            notes.append(f"板块「{sec['id']}」只凑到 {len(pool)} 条（期望 ≥{sec.get('min_expected')}）："
                         f"宁缺勿凑，未用已看过的条目补齐")
    else:
        pool = pool[:total]

    # R9：官方位为空时明确告警，且**不允许 rumor 补位**（上面已把 rumor 抽走）
    if credibility.enabled() and official_sources:
        if not any(it.get("credibility") == "official" for it in pool):
            notes.append("本期官方源为空（OpenAI/Anthropic/DeepMind 等），首条可能为媒体或论文")

    diag["reason"] = _empty_reason(pool, rumors, diag["stats"], sec)
    return pool, notes, rumors, diag


def _empty_reason(pool: List[Dict[str, Any]], rumors: List[Dict[str, Any]],
                  stats: Dict[str, int], sec: Dict[str, Any]) -> str:
    """板块为空的真实原因（供正文如实展示，不许再用万金油文案）。"""
    if pool:
        return ""
    cands = int(stats.get("candidates", 0))
    out_win = int(stats.get("out_of_window", 0))
    in_seen = int(stats.get("in_seen", 0))
    fresh = int(stats.get("fresh", 0))
    if cands == 0:
        return "no_candidates"
    if fresh > 0 and rumors:
        return "only_rumor"
    if fresh == 0 and in_seen > 0 and out_win == 0:
        return "all_seen"
    if fresh == 0 and out_win > 0 and in_seen == 0:
        return "out_of_window"
    return "mixed"


def empty_reason_text(reason: str, diag: Dict[str, Any], sec: Dict[str, Any],
                      dedupe_days: Optional[float] = None) -> str:
    """把空态原因翻译成一句人话（正文用）。"""
    st = (diag or {}).get("stats") or {}
    cands = int(st.get("candidates") or 0)
    out_win = int(st.get("out_of_window") or 0)
    in_seen = int(st.get("in_seen") or 0)
    days = f"{dedupe_days:g}" if isinstance(dedupe_days, (int, float)) else "?"
    max_days = next((s.get("max_days") for s in (sec or {}).get("sources", []) if s.get("max_days")), None)
    if reason == "no_candidates":
        names = "、".join(s["name"] for s in (diag or {}).get("sources", [])) or "本板块源"
        return f"⚠️ **上游 0 条**：{names} 全部抓空/异常（逐源原因见末尾「源异常」）"
    if reason == "all_seen":
        return (f"⚠️ **无新增可发**：{cands} 条候选全部在 {days} 天去重窗口内出现过，"
                f"按「宁缺勿凑」不回捞旧条目")
    if reason == "out_of_window":
        return (f"⚠️ **时效内无新增**：{cands} 条候选均超出本板块时效窗口"
                f"{f'（近 {max_days} 天）' if max_days else ''}")
    if reason == "only_rumor":
        return "⚠️ **本轮只有未核实线索**：可信度不足的条目已全部沉入下方线索池（R7 不进正文）"
    if reason == "mixed":
        return (f"⚠️ **无新增可发**：候选 {cands} 条（{out_win} 条超出时效、"
                f"{in_seen} 条已在 {days} 天去重窗口内），按「宁缺勿凑」跳过")
    return "⚠️ **本轮该板块无可用条目**"



def render_digest(sections_out: List[Tuple],
                  now_cst: datetime.datetime,
                  rumors: Optional[List[Dict[str, Any]]] = None,
                  health_warnings: Optional[List[str]] = None,
                  dedupe_days: Optional[float] = None) -> Tuple[str, Dict[str, Any]]:
    date_str = now_cst.strftime("%Y-%m-%d %H:%M (UTC+8)")
    lines = [f"# 🚀 【全网前沿 AI 实时技术与热点综合速报】({date_str})\n"]
    snapshot: Dict[str, Any] = {}
    idx = 1
    for entry in sections_out:
        sec, items, notes = entry[0], entry[1], entry[2]
        diag = entry[3] if len(entry) > 3 else {}
        lines.append(f"## {sec['title']}")
        if not items:
            reason = str((diag or {}).get("reason") or "")
            lines.append("- " + empty_reason_text(reason, diag, sec, dedupe_days) + "\n")
            continue
        if notes:
            lines.append(f"- ⚠️ {'；'.join(notes)}")
        for it in items:
            key = str(idx)
            snapshot[key] = it
            zh_title = translate_to_zh(it.get("title", ""))
            zh_desc = translate_to_zh(it.get("desc", ""))
            badge = f" ({it.get('badge')})" if it.get("badge") else ""
            lines.append(f"### {key}. {zh_title}{badge}")
            lines.append(f"- **核心亮点**: {zh_desc}")
            lines.append(f"- **发布时间**: `{it.get('formatted_cst', '今日实时 (UTC+8)')}`")
            lines.append(f"- **原文链接**: [{sec.get('link_label', '查看原文')}]({it['url']})\n")
            idx += 1

    # R7：线索池（未核实）—— **不带编号**，避免被「回复编号制片」直接选中
    if rumors:
        lines.append("### 🕵️ 线索池（未核实 · 不建议直接做片）")
        for i, it in enumerate(rumors, start=1):
            snapshot[f"线索{i}"] = {**it, "credibility": "rumor"}
            src = str(it.get("source") or "X")
            when = str(it.get("formatted_cst") or "今日实时 (UTC+8)")
            hint = it.get("verify_hint") or "建议核实官方博客/新闻室"
            zh_title = translate_to_zh(it.get("title", ""))
            # 不带编号：避免被「回复编号制片」直接选中（R7）
            lines.append(f"· {zh_title}（{src} · {when}）→ {hint}")
        lines.append("")

    # R4：连续 3 轮抓空的源
    for w in (health_warnings or []):
        lines.append(f"⚠️ {w}")
    if health_warnings:
        lines.append("")

    lines.append("───────────────────────────────")
    lines.append("🎬 **一键制片**：直接在群聊中回复对应编号（如 `3` 或 `做3`），即可立刻自动锁定该 AI 热点生成短视频！")
    return "\n".join(lines), snapshot


def _health_state_path(cfg: Dict[str, Any]) -> Path:
    p = cfg.get("paths", {}).get("source_health_file")
    if p:
        return Path(p)
    return Path(cfg["paths"]["snapshot_file"]).with_name("source_health.json")


def _update_source_health(health: Dict[str, Any], state_path: Path,
                          writing: bool = True) -> List[str]:
    """R4：连续 3 轮为空的源 → 速报末尾「⚠️ 源异常：xxx」。"""
    try:
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        state = {}

    warnings: List[str] = []
    for name, info in (health or {}).items():
        rec: Dict[str, Any] = state.get(name) or {"empty_streak": 0}
        if info.get("count", 0) > 0:
            rec["empty_streak"] = 0
        else:
            rec["empty_streak"] = int(rec.get("empty_streak", 0)) + 1
            if rec["empty_streak"] >= 3:
                warnings.append(f"源异常：{info.get('label') or name}（连续 {rec['empty_streak']} 轮 0 条，"
                                f"原因 {info.get('reason') or 'unknown'}）")
        rec["reason"] = info.get("reason") or ""
        rec["updated"] = datetime.datetime.now(TZ_SHANGHAI).strftime("%Y-%m-%d %H:%M")
        state[name] = rec

    if writing:
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as exc:
            _warn(f"源健康度落盘失败：{exc}")
    return warnings


def build_unified_hotspot_digest(cfg: Optional[Dict[str, Any]] = None,
                                 writing: bool = True) -> Tuple[str, Dict[str, Any]]:
    """跑一轮速报。cfg=None 时读 config/trends.yaml。

    writing=False 只读（不写去重库/快照），供回归与对比使用。
    """
    cfg = cfg or digest_config.load()
    if not cfg.get("papers", True):
        print(f"papers=off, skipped 2 fetchers ({'/'.join(PAPER_SOURCES)})", file=sys.stderr)
    for msg in digest_config.missing_path_warnings(cfg):
        _warn(msg)

    now_cst = datetime.datetime.now(TZ_SHANGHAI)
    seen_path = cfg["paths"]["seen_file"]
    snap_path = cfg["paths"]["snapshot_file"]
    seen = load_seen_trends(seen_path)

    sections_out = []
    all_rumors: List[Dict[str, Any]] = []
    for sec in cfg["sections"]:
        items, notes, rumors, diag = _collect_section(sec, cfg, seen, now_cst)
        if not cfg.get("papers", True) and not any(s["name"] not in PAPER_SOURCES for s in sec["sources"]):
            _warn(f"板块「{sec['id']}」只有论文源，papers=off 时整块跳过")
            continue
        for it in items:
            uid = str(it.get("unique_id") or it.get("url") or "")
            if uid:
                mark_item_as_seen(seen, uid, it.get("title", ""))
        # 线索池：去重 + 上限 5 条；**不**写去重库（未核实，下轮还可以再提）
        for it in rumors:
            uid = str(it.get("unique_id") or it.get("url") or "")
            if uid and any(str(r.get("unique_id") or r.get("url") or "") == uid for r in all_rumors):
                continue
            all_rumors.append(it)
        sections_out.append((sec, items, notes, diag))

    # R4：源健康度（官方 + 媒体层的抓空）
    from src.crawlers.atomic_fetchers import LAST_SOURCE_HEALTH
    health_warnings = _update_source_health(LAST_SOURCE_HEALTH, _health_state_path(cfg),
                                            writing=writing)

    text, snapshot = render_digest(sections_out, now_cst,
                                   rumors=all_rumors[:5],
                                   health_warnings=health_warnings,
                                   dedupe_days=cfg.get("dedupe_window_days"))
    if writing:
        save_seen_trends(seen, seen_path, float(cfg["dedupe_window_days"]))
        save_digest_snapshot(snapshot, snap_path)
    return text, snapshot


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="科技速报编排（流水线内唯一实现）")
    ap.add_argument("--config", default=None, help="配置文件路径，默认 config/trends.yaml")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不写去重库/快照")
    args = ap.parse_args(argv)
    text, snapshot = build_unified_hotspot_digest(digest_config.load(args.config),
                                                  writing=not args.dry_run)
    print(text)
    print(f"\n[Info: Snapshot {'(dry-run 未写)' if args.dry_run else 'successfully saved'} with {len(snapshot)} items]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
