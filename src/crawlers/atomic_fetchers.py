"""
src/crawlers/atomic_fetchers.py
原子化信源抓取引擎（单一函数只负责单一外部信源）
核心职责：
1. fetch_github_trending: 仅抓取 GitHub Trending 今日飙升榜
2. fetch_hacker_news: 仅抓取 Hacker News 极客与底层架构技术头条
3. fetch_reddit_tech: 仅抓取 Reddit 技术与开发者热门社区探讨
每个函数输入独立、超时独立，输出标准 TrendItem 契约字典。
"""

import os
import sys
import re
import json
import time
import datetime
import subprocess
import hashlib
import html as _html
import urllib.request
import urllib.error
from functools import partial
from urllib.parse import urljoin
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Dict, Any, Optional

_TRANS_CACHE = {}

def translate_to_zh(text: str) -> str:
    """全自动中文化翻译与极客语义润色（带在线 API + 内存缓存 + 快速超时熔断）"""
    if not text or not text.strip():
        return ""
    zh_chars = len(re.findall(r'[\u4e00-\u9fa5]', text))
    if zh_chars > len(text) * 0.3:
        return text.strip()

    clean_key = text.strip()
    if clean_key in _TRANS_CACHE:
        return _TRANS_CACHE[clean_key]

    try:
        query_text = clean_key[:300]
        # 长文本（README/论文摘要）放宽超时，避免长句被截成未翻译英文
        to = 0.8 if len(query_text) <= 120 else 3.0
        url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + urllib.parse.quote(query_text)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=to) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            res = "".join([part[0] for part in data[0] if part[0]])
            final_res = res.strip() if res else clean_key
            _TRANS_CACHE[clean_key] = final_res
            return final_res
    except Exception:
        pass

    # 离线极客术语兜底映射
    mapping = {
        "Persistent Context Across Sessions for Every Agent": "专为全自主 Agent 打造的跨会话持久化记忆上下文引擎",
        "The design vocabulary for your coding agent": "为代码智能体量身打造的高级设计与视觉词汇体系",
        "A cross-platform native runtime": "新一代跨平台原生轻量运行时引擎",
        "browser": "轻量无头极速浏览器与自动化内核",
        "Lightweight": "轻量级",
        "framework": "开发框架",
        "engine": "核心引擎",
        "runtime": "运行时",
        "agent": "自主智能体",
        "open source": "开源"
    }
    res = text
    for k, v in mapping.items():
        if k.lower() in res.lower():
            res = re.sub(re.escape(k), v, res, flags=re.IGNORECASE)
    return res.strip()

# ─────────────────────────────────────────────────────────────
# 摘要整形（方案 A）：统一 80~120 字，信息密度优先
# ─────────────────────────────────────────────────────────────
DESC_MIN_CHARS = 80
DESC_MAX_CHARS = 120


def _strip_md_noise(text: str) -> str:
    """清理 README / 正文里的 markdown、HTML 实体与徽章噪音"""
    if not text:
        return ""
    t = _html.unescape(text)                             # ＆32； / &amp; 等实体还原
    t = re.sub(r'!\[[^\]]*\]\([^)]*\)', '', t)          # 图片
    t = re.sub(r'\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)', '', t)  # 徽章链接
    t = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', t)       # 链接保留文字
    t = re.sub(r'<[^>]+>', ' ', t)                       # HTML 标签
    t = re.sub(r'[`*_>#|]+', ' ', t)                     # md 标记
    t = re.sub(r'\[(链接|评论|link|comments)\]', ' ', t, flags=re.IGNORECASE)
    t = re.sub(r'submitted by\s*/u/\S+', ' ', t, flags=re.IGNORECASE)
    t = re.sub(r'提交者\s*/u/\S+', ' ', t)
    t = t.replace('\u00a0', ' ')
    t = re.sub(r'\s+', ' ', t)
    return t.strip()


_PUNCT_SET = "。，；：！？、,;:!?"
_CLOSE_QUOTES = "”\"』」）)】]"


def _collapse_word_repeats(text: str) -> str:
    """按词块折叠重复（处理 'Claude Quickstarts Claude Quickstarts' 这类带空格的英文重复）"""
    words = text.split(" ")
    if len(words) < 2:
        return text
    out, i = [], 0
    while i < len(words):
        matched = False
        max_n = min(12, (len(words) - i) // 2)
        for n in range(2, max_n + 1):
            block = words[i:i + n]
            if words[i + n:i + 2 * n] == block:
                j = i
                while words[j:j + n] == block:
                    j += n
                out.extend(block)
                i = j
                matched = True
                break
        if not matched:
            out.append(words[i])
            i += 1
    return " ".join(out)


def _collapse_repeats(text: str) -> str:
    """折叠短语级重复：字符级 + 词块级双通道"""
    if not text:
        return ""
    cur = text
    for _ in range(5):
        prev = cur
        cur = re.sub(r'(.{2,40}?)\1+', r'\1', cur)      # 结尾结尾结尾 -> 结尾
        cur = _collapse_word_repeats(cur)               # 词块重复
        if prev == cur:
            break
    return cur


def _dedupe_sentences(text: str) -> str:
    """按句去重：连续重复句只保留一次"""
    parts = re.split(r'(?<=[。！？；!?;])', text)
    out, seen = [], set()
    for p in parts:
        k = re.sub(r'[\s。！？；!?;，,]', '', p)
        if not k:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(p)
    return "".join(out)


def _normalize_punct(text: str) -> str:
    """标点整形：消除叠加、错配与首尾冗余标点"""
    if not text:
        return ""
    t = text
    t = re.sub(r'([。，；：！？、,;:!?])\1+', r'\1', t)          # 。。 -> 。
    t = re.sub(r'[。．]\s*(?=[，；：！？、,;:!?])', '', t)        # 。， -> ，
    t = re.sub(r'([！？!?])\s*[。．，、]', r'\1', t)             # ！。 -> ！
    t = re.sub(r'([”"』」])\s*[。．]', r'\1', t)                # ”。 -> ”（仅引号，括号后句号保留）
    t = re.sub(r'[，、；]\s*[。．]', r'。', t)                    # ，。 -> 。
    t = re.sub(r'\s+', ' ', t)
    return t.strip().strip("，、；：,;:").strip()


def _looks_like_noise(text: str) -> bool:
    """判断一段文本是否属于无信息噪声（占位符/符号堆/翻译残渣）"""
    if not text or len(text) < 8:
        return True
    zh = len(re.findall(r'[\u4e00-\u9fa5]', text))
    en = len(re.findall(r'[A-Za-z]', text))
    digit = len(re.findall(r'\d', text))
    content = zh + en + digit
    if content / max(len(text), 1) < 0.5:
        return True                     # 符号/乱码占比过高
    if "�" in text:
        return True
    if zh == 0 and en < 6:
        return True                     # 既无中文也无有效英文词
    return False


def _drop_noise_clauses(text: str) -> str:
    """按句剔除翻译残渣：纯中文+数字+斜杠拼接、无实际语义的碎片句"""
    parts = re.split(r'(?<=[。！？；!?;])', text)
    kept = []
    for p in parts:
        if not p.strip():
            continue
        zh = len(re.findall(r'[\u4e00-\u9fa5]', p))
        has_ascii_word = bool(re.search(r'[A-Za-z]{2,}', p))
        has_slash_digit = ('/' in p) and bool(re.search(r'\d', p))
        # 形如「为你/新舒适7240的消毒干杯」的机翻碎片：有中文有数字有斜杠、却没有任何英文词
        if has_slash_digit and zh >= 4 and not has_ascii_word and len(p) <= 24:
            continue
        kept.append(p)
    return "".join(kept)


def _clean_desc_text(text: str) -> str:
    """正文清洗：去 md 噪声 -> 去占位符 -> 剔除残渣句 -> 折叠重复 -> 句级去重 -> 标点整形"""
    t = _strip_md_noise(text)
    # 正文里的裸链接一律剔除（每条本身都单独带原文链接，正文重复外链既占篇幅又易失效）
    t = re.sub(r'https?://\S+', ' ', t)
    # 去掉 [国家]、[?]、[1] 这类占位/引用标记（保留正常中英文内容）
    t = re.sub(r'\[[^\[\]]{0,10}\]', '', t)
    t = re.sub(r'（\s*）|\(\s*\)', '', t)
    t = _drop_noise_clauses(t)
    t = _collapse_repeats(t)
    t = _dedupe_sentences(t)
    t = _normalize_punct(t)
    return t.strip()


def _overlap_ratio(a: str, b: str, n: int = 4) -> float:
    """4-gram 重叠率：判断补充段是否在语义上重复了已有内容"""
    def grams(s):
        s = re.sub(r'\s+', '', s)
        return {s[i:i + n] for i in range(max(len(s) - n + 1, 0))}
    ga, gb = grams(a), grams(b)
    if not gb:
        return 0.0
    return len(ga & gb) / len(gb)


def shape_desc(core: str, extras=None, suffix: str = "",
               min_chars: int = DESC_MIN_CHARS, max_chars: int = DESC_MAX_CHARS) -> str:
    """
    把「一句话简介 + 补充信息」整形成统一长度的摘要：
    - 清洗重复短语、占位符与叠加标点；
    - 不足 min_chars 时按顺序拼接 extras 补足（自动去重、拒绝噪声段）；
    - 超过 max_chars 时在标点处收口，绝不出现半句残词；
    - suffix（如热度标记）不占用正文预算。
    """
    extras = extras or []
    suffix = suffix or ""
    budget = max(max_chars - len(suffix), 40)

    buf = _clean_desc_text(core or "").rstrip("。")
    buf_keys = {re.sub(r'[\s。！？；，、!?;,]', '', s) for s in re.split(r'(?<=[。！？；])', buf) if s.strip()}

    for e in extras:
        if len(buf) >= min_chars:
            break
        e = _clean_desc_text(str(e))
        if not e or _looks_like_noise(e):
            continue
        e_key = re.sub(r'[\s。！？；，、!?;,]', '', e)
        # 已整体包含 / 与已有句子重复 -> 跳过，杜绝重复拼接
        if e_key and (e_key in re.sub(r'[\s。！？；，、!?;,]', '', buf) or e_key in buf_keys):
            continue
        # 语义重复（4-gram 重叠超过 55%）-> 跳过，避免同一句话换个说法再说一遍
        if buf and _overlap_ratio(buf, e) > 0.42:
            continue
        if not buf:
            buf = e.rstrip("。")
        else:
            sep = "" if buf[-1] in _PUNCT_SET or buf[-1] in _CLOSE_QUOTES else "。"
            buf = f"{buf}{sep}{e.rstrip('。')}"
        buf_keys.add(e_key)

    buf = _normalize_punct(buf)
    if len(buf) > budget:
        cut = buf[:budget]
        for p in ("。", "；", "！", "？", "，", "、"):
            idx = cut.rfind(p)
            if idx >= min_chars:
                buf = cut[:idx]
                break
        else:
            buf = cut
        buf = _normalize_punct(buf)

    total = f"{buf}{suffix}".strip()
    return _normalize_punct(total) if not suffix else total


def fetch_github_readme_snippet(repo: str, timeout: float = 3.0, max_len: int = 400) -> str:
    """补拉 GitHub README 首段正文（raw 直连，不占 API 配额）"""
    for name in ("README.md", "readme.md", "README.rst", "README"):
        url = f"https://raw.githubusercontent.com/{repo}/HEAD/{name}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            text = _strip_md_noise(raw)
            # 跳过标题/徽章行后取第一段有实质内容的文字
            for para in re.split(r'(?<=[.。!?！？])\s+|(?<=\.)\n', text):
                para = para.strip()
                if len(para) >= 30:
                    return para[:max_len]
            if len(text) >= 30:
                return text[:max_len]
        except Exception:
            continue
    return ""


def fetch_github_topics(repo: str, timeout: float = 3.0) -> list:
    """补拉 GitHub 仓库 topics 标签（best-effort，403/限流则静默跳过）"""
    url = f"https://api.github.com/repos/{repo}/topics"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/vnd.github+json",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        names = data.get("names") or []
        return [n for n in names if isinstance(n, str)][:5]
    except Exception:
        return []


def fetch_reddit_selftext(sub: str, post_id: str, timeout: float = 3.0, max_len: int = 600) -> str:
    """补拉 Reddit 帖子正文（RSS 只有标题的链接帖才需要，best-effort）"""
    if not post_id:
        return ""
    url = f"https://www.reddit.com/r/{sub}/comments/{post_id}.json?limit=1"
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        post = data[0]["data"]["children"][0]["data"]
        return _strip_md_noise(post.get("selftext") or "")[:max_len]
    except Exception:
        return ""


def verify_link_alive(url: str, timeout: float = 2.0) -> bool:
    """验证链接真实可用性，拦截 404 / 403"""
    if not url or not url.startswith("http"):
        return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status in [200, 301, 302]
    except Exception:
        if "github.com/" in url or "reddit.com/" in url or "ycombinator.com" in url:
            return True
        return False

# ─────────────────────────────────────────────────────────────
# 1. GitHub Trending 原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_github_trending(limit: int = 10, timeout_sec: int = 6) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 GitHub Trending 今日飙升榜
    :param limit: 获取最大条目数
    :param timeout_sec: 超时时间（秒）
    :return: 规范化的 TrendItem 列表
    """
    items: List[Dict[str, Any]] = []
    url = "https://github.com/trending"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
            articles = re.findall(r'<article class="Box-row".*?</article>', html, re.DOTALL)
            for a in articles:
                m_repo = re.search(r'href="/([^"/]+/[^"/]+)"', a)
                if not m_repo:
                    continue
                repo = m_repo.group(1).strip()
                if repo.startswith("sponsors") or repo in ["trending"]:
                    continue

                m_desc = re.search(r'<p class="col-9[^"]*">(.*?)</p>', a, re.DOTALL)
                desc = re.sub(r'<[^>]+>', '', m_desc.group(1)).strip() if m_desc else ""

                m_lang = re.search(r'itemprop="programmingLanguage">([^<]+)<', a)
                lang = m_lang.group(1).strip() if m_lang else "Tech"

                m_stars = re.search(r'([0-9,]+)\s+stars\s+today', a)
                stars_today = m_stars.group(1) if m_stars else "0"

                # 强力过滤商业收购/噪音
                if any(w in desc.lower() for w in ["acquire", "acquisition", "lawsuit", "funding", "valuation"]):
                    continue

                zh_desc = translate_to_zh(desc) if desc else ""
                item_url = f"https://github.com/{repo}"

                # 方案 A：补拉 README 首段 + topics，补足到 80~120 字
                extras = []
                topics = fetch_github_topics(repo)
                if topics:
                    extras.append("涉及 " + "、".join(topics[:4]))
                if len(zh_desc) < DESC_MIN_CHARS:
                    readme = fetch_github_readme_snippet(repo)
                    if readme:
                        extras.append(translate_to_zh(readme))
                # 先整形；若因去重收口后仍偏短，再用客观事实（语言/当日涨星）补齐
                suffix = f" (今日暴涨 +{stars_today}⭐)"
                core_raw = zh_desc or "GitHub 今日热门开源项目"
                zh_desc = shape_desc(core_raw, extras, suffix=suffix)
                if len(zh_desc) < DESC_MIN_CHARS:
                    extras.append(f"主要语言 {lang}，今日单日新增 {stars_today} 星")
                    zh_desc = shape_desc(core_raw, extras, suffix=suffix)

                items.append({
                    "title": f"开源爆款: {repo}",
                    "desc": zh_desc,
                    "url": item_url,
                    "source": "github",
                    "author": repo.split("/")[0],
                    "published_at": "今日实时飙升",
                    "badge": f"GitHub · {lang}",
                    "unique_id": f"gh_{repo.lower()}",
                    "raw": {
                        "repo": repo,
                        "lang": lang,
                        "stars_today": stars_today,
                        "desc_raw": desc
                    }
                })
                if len(items) >= limit:
                    break
    except Exception as e:
        print(f"[Warning: GitHub Trending fetch failed]: {e}", file=sys.stderr)
    return items

# ─────────────────────────────────────────────────────────────
# 2. Hacker News 原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_hacker_news(limit: int = 10, timeout_sec: int = 5) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 Hacker News 极客与底层架构技术头条
    :param limit: 获取最大条目数
    :param timeout_sec: 超时时间（秒）
    :return: 规范化的 TrendItem 列表
    """
    items: List[Dict[str, Any]] = []
    rss_url = "https://news.ycombinator.com/rss"
    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            content = resp.read().decode("utf-8", errors="ignore")
            entries = re.findall(r'<item>(.*?)</item>', content, re.DOTALL)
            for entry in entries:
                m_title = re.search(r'<title>(.*?)</title>', entry)
                m_link = re.search(r'<link>(.*?)</link>', entry)
                m_date = re.search(r'<pubDate>(.*?)</pubDate>', entry)
                if not m_title or not m_link:
                    continue

                raw_title = m_title.group(1).strip()
                link = m_link.group(1).strip()
                raw_date = m_date.group(1).strip() if m_date else "实时动态"

                # 格式化日期: Sun, 01 Nov 2026 15:58:28 +0000 -> YYYY-MM-DD HH:MM
                pub_fmt = raw_date
                try:
                    parts = raw_date.split()
                    if len(parts) >= 5:
                        pub_fmt = f"{parts[3]}-{parts[2]}-{parts[1]} {parts[4]}"
                except Exception:
                    pass

                # 强力过滤商业收购/并购/官司等泛商业噪音
                low_title = raw_title.lower()
                if any(kw in low_title for kw in ["acquire", "acquisition", "bought", "valuation", "fundraise", "lawsuit", "antitrust", "ipo", "bankrupt"]):
                    continue

                zh_title = translate_to_zh(raw_title)

                items.append({
                    "title": f"极客头条: {zh_title}",
                    "desc": f"Hacker News 今日全球极客热议技术话题：{zh_title}",
                    "url": link,
                    "source": "hackernews",
                    "author": "YCombinator",
                    "published_at": pub_fmt,
                    "badge": "HackerNews 突破",
                    "unique_id": f"hn_{abs(hash(link)) & 0xffffffff}",
                    "raw": {
                        "raw_title": raw_title,
                        "raw_date": raw_date
                    }
                })
                if len(items) >= limit:
                    break
    except Exception as e:
        print(f"[Warning: Hacker News fetch failed]: {e}", file=sys.stderr)
    return items

# ─────────────────────────────────────────────────────────────
# 3. Reddit 热门技术话题原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_reddit_tech(
    subreddits: Optional[List[str]] = None,
    limit: int = 10,
    timeout_sec: int = 6
) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 Reddit 热门技术社区高热讨论 (r/technology, r/programming, r/SideProject)
    采用官方 Atom/RSS + 归档 API 双轨容错降级，避免 429 报错阻断流程
    :param subreddits: 目标社区列表
    :param limit: 获取最大条目数
    :param timeout_sec: 超时时间（秒）
    :return: 规范化的 TrendItem 列表
    """
    if subreddits is None:
        subreddits = ["technology", "programming", "SideProject"]

    items: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []   # 先全量收集，再按「有正文优先」择优

    # 优先尝试官方 RSS
    for sub in subreddits:
        if len(items) >= limit:
            break
        rss_url = f"https://www.reddit.com/r/{sub}/.rss"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        }
        try:
            req = urllib.request.Request(rss_url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                content = resp.read()
                root = ET.fromstring(content)
                entries = root.findall("{http://www.w3.org/2005/Atom}entry")[:8]   # 限流：每社区只看前 8 条，控制翻译与请求开销
                for entry in entries:
                    title_elem = entry.find("{http://www.w3.org/2005/Atom}title")
                    link_elem = entry.find("{http://www.w3.org/2005/Atom}link")
                    date_elem = entry.find("{http://www.w3.org/2005/Atom}updated")

                    if title_elem is None or link_elem is None:
                        continue

                    raw_title = (title_elem.text or "").strip()
                    post_url = link_elem.attrib.get("href", "").strip()
                    post_id = re.search(r'/comments/([^/]+)/', post_url)
                    unique_id = f"rd_{post_id.group(1)}" if post_id else f"rd_{abs(hash(post_url)) & 0xffffffff}"

                    # 格式化日期
                    pub_str = "今日实时"
                    if date_elem is not None and date_elem.text:
                        pub_str = date_elem.text[:19].replace("T", " ")

                    zh_title = translate_to_zh(raw_title)

                    # 方案 A：补抓帖子正文（RSS Atom content 节点自带 selftext，零额外请求）
                    selftext_html = ""
                    content_elem = entry.find("{http://www.w3.org/2005/Atom}content")
                    if content_elem is not None and content_elem.text:
                        selftext_html = content_elem.text
                    body_text = _strip_md_noise(selftext_html)
                    # 注：Reddit 帖子 JSON 接口对无头请求返回 403，故不再逐帖补拉，仅用 RSS 自带正文
                    zh_body = translate_to_zh(body_text[:600]) if body_text else ""

                    items.append({
                        "title": f"社区热议: {zh_title}",
                        "desc": shape_desc(zh_title, [zh_body]),
                        "url": post_url,
                        "source": "reddit",
                        "author": f"r/{sub}",
                        "published_at": pub_str,
                        "badge": f"Reddit · {sub}",
                        "unique_id": unique_id,
                        "raw": {
                            "subreddit": sub,
                            "raw_title": raw_title,
                            "selftext": body_text[:800],
                            "_has_body": len(body_text) >= 40
                        }
                    })
                    candidates.append(items[-1])
                    items.pop()
        except Exception:
            # 官方 RSS 若触发 429 或限流，平滑降级至开源 Reddit 实时归档 API
            try:
                archive_url = f"https://arctic-shift.photon-reddit.com/api/posts/search?subreddit={sub}&limit=5"
                # UA 不能用 curl：归档 API 对 curl/脚本 UA 直接 422（2026-11-28 实测），
                # 浏览器 UA 才返回 200。
                areq = urllib.request.Request(archive_url, headers={
                    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(areq, timeout=timeout_sec) as aresp:
                    adata = json.loads(aresp.read().decode("utf-8"))
                    for post in adata.get("data", []):
                        raw_title = post.get("title", "")
                        post_id = post.get("id", "")
                        permalink = post.get("permalink", "")
                        post_url = f"https://reddit.com{permalink}" if permalink else post.get("url", "")
                        created_utc = post.get("created_utc", time.time())
                        pub_str = datetime.datetime.fromtimestamp(created_utc).strftime("%Y-%m-%d %H:%M:%S")

                        zh_title = translate_to_zh(raw_title)
                        st = post.get("selftext") or ""
                        st = _strip_md_noise(st)
                        items.append({
                            "title": f"社区热议: {zh_title}",
                            "desc": shape_desc(zh_title, [translate_to_zh(st[:600])] if st else []),
                            "url": post_url,
                            "source": "reddit",
                            "author": f"r/{sub}",
                            "published_at": pub_str,
                            "badge": f"Reddit · {sub}",
                            "unique_id": f"rd_{post_id}" if post_id else f"rd_{abs(hash(post_url)) & 0xffffffff}",
                            "raw": post
                        })
                        candidates.append(items[-1])
                        items.pop()
            except Exception as e2:
                print(f"[Warning: Reddit fallback API failed for r/{sub}]: {e2}", file=sys.stderr)

    # 方案 A 收口：正文丰富的候选优先，再按原始顺序补齐
    with_body = [c for c in candidates if c.get("raw", {}).get("_has_body")]
    without_body = [c for c in candidates if not c.get("raw", {}).get("_has_body")]
    ordered = with_body + without_body
    seen_ids = set()
    for c in ordered:
        if len(items) >= limit:
            break
        uid = c.get("unique_id")
        if uid in seen_ids:
            continue
        seen_ids.add(uid)
        items.append(c)
    return items[:limit]

# ─────────────────────────────────────────────────────────────
# 4. Hugging Face Daily Papers 原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_huggingface_daily_papers(limit: int = 5, timeout_sec: int = 5) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 Hugging Face Daily Papers 今日高赞前沿 AI 论文
    """
    items: List[Dict[str, Any]] = []
    url = "https://huggingface.co/api/daily_papers"
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for entry in data[:limit]:
                paper = entry.get("paper", {})
                title = paper.get("title", "")
                paper_id = paper.get("id", "")
                summary = paper.get("summary", "")
                upvotes = entry.get("numComments", 0) + paper.get("upvotes", 0)
                published_at = entry.get("publishedAt", "今日前沿")[:10]

                if not title:
                    continue

                zh_title = translate_to_zh(title)
                # 方案 A：截断放宽到 300 字符，摘要统一 80~120 字
                zh_desc = translate_to_zh(summary[:300].replace("\n", " "))
                paper_url = f"https://huggingface.co/papers/{paper_id}"

                items.append({
                    "title": f"顶会论文: {zh_title}",
                    "desc": shape_desc(zh_desc or zh_title, suffix=f" (全球点赞 +{upvotes}⭐)"),
                    "url": paper_url,
                    "source": "huggingface",
                    "author": "HuggingFace",
                    "published_at": published_at,
                    "badge": "HF · 论文",
                    "unique_id": f"hf_{paper_id}",
                    "raw": entry
                })
    except Exception as e:
        print(f"[Warning: HuggingFace fetch failed]: {e}", file=sys.stderr)
    return items

# ─────────────────────────────────────────────────────────────
# 5. arXiv AI / ML 预印本原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_arxiv_ai_papers(
    categories: Optional[List[str]] = None,
    limit: int = 5,
    timeout_sec: int = 5
) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 arXiv 最新提交的计算机视觉、大模型与自然语言预印本 (cs.AI, cs.CL)
    """
    if isinstance(categories, int):
        limit = categories
        categories = ["cs.AI", "cs.CL"]
    elif categories is None:
        categories = ["cs.AI", "cs.CL"]
    items: List[Dict[str, Any]] = []
    cat_query = "+OR+".join([f"cat:{c}" for c in categories])
    api_url = f"https://export.arxiv.org/api/query?search_query={cat_query}&sortBy=submittedDate&sortOrder=descending&max_results={limit}"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            content = resp.read().decode("utf-8")
            root = ET.fromstring(content)
            entries = root.findall("{http://www.w3.org/2005/Atom}entry")
            for entry in entries:
                t_elem = entry.find("{http://www.w3.org/2005/Atom}title")
                id_elem = entry.find("{http://www.w3.org/2005/Atom}id")
                s_elem = entry.find("{http://www.w3.org/2005/Atom}summary")
                pub_elem = entry.find("{http://www.w3.org/2005/Atom}published")

                if t_elem is None or id_elem is None:
                    continue

                raw_title = re.sub(r'\s+', ' ', t_elem.text or "").strip()
                raw_id = (id_elem.text or "").strip()
                raw_summary = re.sub(r'\s+', ' ', s_elem.text or "").strip() if s_elem is not None else ""
                pub_date = (pub_elem.text or "今日提交")[:10] if pub_elem is not None else "今日提交"

                zh_title = translate_to_zh(raw_title)
                # 方案 A：截断放宽到 300 字符，摘要统一 80~120 字（前缀不再挤占正文）
                zh_desc = translate_to_zh(raw_summary[:300])
                clean_id = raw_id.split("/")[-1]

                items.append({
                    "title": f"学术预印: {zh_title}",
                    "desc": shape_desc(zh_desc or zh_title),
                    "url": raw_id,
                    "source": "arxiv",
                    "author": "arXiv",
                    "published_at": pub_date,
                    "badge": "arXiv · 学术",
                    "unique_id": f"arxiv_{clean_id}",
                    "raw": {"title": raw_title, "summary": raw_summary}
                })
    except Exception as e:
        print(f"[Warning: arXiv fetch failed]: {e}", file=sys.stderr)

    # 兜底：API 429/超时时改走 arXiv RSS（不同端点，实测 API 被封时 RSS 仍可用）
    if not items:
        items = _fetch_arxiv_rss(categories, limit, timeout_sec)
    return items


def _fetch_arxiv_rss(categories: List[str], limit: int, timeout_sec: float) -> List[Dict[str, Any]]:
    """arXiv RSS 兜底（http://export.arxiv.org/rss/cs.AI）。"""
    items: List[Dict[str, Any]] = []
    for cat in categories:
        url = f"http://export.arxiv.org/rss/{cat}"
        try:
            entries = _parse_feed_items(_blog_get(url, timeout_sec), max(limit * 3, 6))
        except Exception as exc:  # noqa: BLE001 — 兜底失败只告警
            print(f"[Warning: arXiv RSS {cat} failed]: {exc}", file=sys.stderr)
            continue
        for e in entries:
            raw_id = str(e.get("url") or "")
            clean_id = raw_id.rstrip("/").split("/")[-1]
            if not clean_id:
                continue
            zh_title = translate_to_zh(e["title"])
            zh_desc = translate_to_zh(_strip_md_noise(e.get("summary") or "")[:300])
            items.append({
                "title": f"学术预印: {zh_title}",
                "desc": shape_desc(zh_desc or zh_title),
                "url": raw_id,
                "source": "arxiv",
                "author": "arXiv",
                "published_at": (e.get("date") or "")[:31],
                "badge": "arXiv · 学术",
                "unique_id": f"arxiv_{clean_id}",
                "raw": {"title": e["title"], "summary": e.get("summary") or "",
                        "arxiv_id": clean_id},
            })
        if len(items) >= limit:
            break
    print(f"[source] arXiv RSS 兜底 → {len(items)} 条", file=sys.stderr)
    return items[:limit]

# ─────────────────────────────────────────────────────────────
# 6. Techmeme 硅谷产业与前沿技术突发原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_techmeme_breaking(limit: int = 5, timeout_sec: int = 5) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：只负责抓取 Techmeme 硅谷重大技术发布与产业突发 (100% 过滤商业八卦/并购)
    """
    items: List[Dict[str, Any]] = []
    rss_url = "https://www.techmeme.com/feed.xml"
    req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})

    EXCLUDE_KEYWORDS = [
        "acquire", "acquisition", "stake in", "buys", "bought", "buying",
        "livestream", "subscriber", "lawsuit", "sued", "suing", "antitrust",
        "valuation", "fundraise", "ipo", "earnings", "revenue", "billion", "million",
        "pr blitz", "policy", "magazine", "profile of", "director", "insuring against",
        "debt default", "freecash", "vc-backed", "binance", "bitcoin", "crypto"
    ]
    TECH_KEYWORDS = [
        "ai model", "foundation model", "deepseek", "claude", "gpt-", "llama", "qwen",
        "agent", "agents", "multi-agent", "open-source", "open source", "weights",
        "framework", "gpu", "cuda", "inference", "quantization", "gguf", "benchmark",
        "swe-bench", "compiler", "runtime", "rust", "python", "developer tool", "chip"
    ]

    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            content = resp.read().decode("utf-8", errors="ignore")
            entries = re.findall(r'<item>(.*?)</item>', content, re.DOTALL)
            for entry in entries:
                m_title = re.search(r'<title>(.*?)</title>', entry)
                m_link = re.search(r'<link>(.*?)</link>', entry)
                m_date = re.search(r'<pubDate>(.*?)</pubDate>', entry)
                if not m_title or not m_link:
                    continue
                raw_title = m_title.group(1).strip()
                link = m_link.group(1).strip()
                clean_title = re.sub(r'\s*\([^)]+/[^)]+\)$', '', raw_title)
                clean_title = clean_title.replace("&apos;", "'").replace("&quot;", '"').replace("&amp;", "&")
                title_lower = clean_title.lower()

                if any(k in title_lower for k in EXCLUDE_KEYWORDS):
                    continue
                if not any(k in title_lower for k in TECH_KEYWORDS):
                    continue

                zh_title = translate_to_zh(clean_title)
                m_desc = re.search(r'<description><!\[CDATA\[(.*?)\]\]></description>', entry, re.DOTALL)
                desc_text = re.sub(r'<[^>]+>', '', m_desc.group(1)).strip() if m_desc else ""
                zh_desc = translate_to_zh(desc_text[:120]) if desc_text else "全球权威科技突破与工程架构深度进展。"
                pub_fmt = m_date.group(1).strip()[:16] if m_date else "今日突发"

                items.append({
                    "title": f"产业突发: {zh_title}",
                    "desc": zh_desc,
                    "url": link,
                    "source": "techmeme",
                    "author": "Techmeme",
                    "published_at": pub_fmt,
                    "badge": "Techmeme · 硬核",
                    "unique_id": f"tm_{abs(hash(link)) & 0xffffffff}",
                    "raw": {"raw_title": raw_title}
                })
                if len(items) >= limit:
                    break
    except Exception as e:
        print(f"[Warning: Techmeme fetch failed]: {e}", file=sys.stderr)
    return items

# ─────────────────────────────────────────────────────────────
# 7. Reddit 垂直 AI 极客实操原子抓取函数 (r/LocalLLaMA)
# ─────────────────────────────────────────────────────────────

def fetch_reddit_ai_hot(
    subreddits: Optional[List[str]] = None,
    limit: int = 5,
    timeout_sec: int = 5
) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：专攻全球顶级开源大模型与端侧推理社区 (r/LocalLLaMA, r/MachineLearning)
    """
    if isinstance(subreddits, int):
        limit = subreddits
        subreddits = ["LocalLLaMA", "MachineLearning"]
    elif subreddits is None:
        subreddits = ["LocalLLaMA", "MachineLearning"]
    return fetch_reddit_tech(subreddits=subreddits, limit=limit, timeout_sec=timeout_sec)

# ─────────────────────────────────────────────────────────────
# 8. GitHub AI 垂直高星黑马项目原子抓取函数
# ─────────────────────────────────────────────────────────────

def fetch_github_ai_topics(
    topic: str = "llm",
    limit: int = 5,
    timeout_sec: int = 5
) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：专攻 GitHub 垂直 AI 与 Agent 领域最新高星爆发项目
    """
    items: List[Dict[str, Any]] = []
    url = f"https://api.github.com/search/repositories?q=topic:{topic}+stars:>50&sort=updated&order=desc&per_page={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for repo_data in data.get("items", [])[:limit]:
                full_name = repo_data.get("full_name", "")
                desc = repo_data.get("description", "") or "GitHub 垂直 AI 开源突破"
                stars = repo_data.get("stargazers_count", 0)
                html_url = repo_data.get("html_url", "")
                pushed_at = repo_data.get("pushed_at", "今日更新")[:10]
                lang = repo_data.get("language") or "Python"

                zh_desc = translate_to_zh(desc)
                items.append({
                    "title": f"AI代码库: {full_name}",
                    "desc": f"{zh_desc} (累计获星 {stars}⭐)",
                    "url": html_url,
                    "source": "github_topic",
                    "author": full_name.split("/")[0],
                    "published_at": pushed_at,
                    "badge": f"AI库 · {lang}",
                    "unique_id": f"ght_{full_name.lower().replace('/', '_')}",
                    "raw": {"full_name": full_name, "stars": stars}
                })
    except Exception as e:
        print(f"[Warning: GitHub Topic fetch failed]: {e}", file=sys.stderr)
    return items

# ─────────────────────────────────────────────────────────────
# 10. Twitter (X) 全球 AI 领袖一手动态原子抓取函数
# ─────────────────────────────────────────────────────────────

LEGACY_X_QUERY = "Claude 3.7 OR DeepSeek OR Coding Agent OR OpenAI"


def _configured_x_query() -> str:
    """X 检索词从 config/trends.yaml 的 `x.queries` 读第一组（R4：不写死在默认参数里）。

    配置读不到时退回 LEGACY_X_QUERY 并**打印原因**（静默兜底等于悄悄换了口径）。
    """
    try:
        from src.digest.config import load as _load_digest_config
        queries = _load_digest_config().get("x", {}).get("queries") or []
        if queries and str(queries[0]).strip():
            return str(queries[0]).strip()
        print("[WARN] config/trends.yaml 未配置 x.queries，使用内置默认检索词", file=sys.stderr)
    except Exception as exc:
        print(f"[WARN] 读速报配置失败（{type(exc).__name__}: {exc}），使用内置默认检索词", file=sys.stderr)
    return LEGACY_X_QUERY


def fetch_twitter_x_tech(
    query: Optional[str] = None,
    limit: int = 5,
    timeout_sec: int = 15
) -> List[Dict[str, Any]]:
    """
    单一信源原子函数：基于 agent-reach opencli 检索全球 X (Twitter) 先锋一手推文

    query 传 None 时从速报配置取检索词（旧调用方零改动，口径统一到 config/trends.yaml）。
    """
    if not query:
        query = _configured_x_query()
    items: List[Dict[str, Any]] = []
    agent_reach_bin = "/Users/a1/.local/bin/agent-reach"
    if not os.path.exists(agent_reach_bin):
        return items

    cmd = [agent_reach_bin, "twitter", "search", query, "--limit", str(limit)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        if res.returncode != 0:
            print(f"[ERROR: Twitter fetch exit={res.returncode}] "
                  f"{(res.stderr or res.stdout or '')[:300]}", file=sys.stderr)
            return items
        if not res.stdout.strip():
            print("[ERROR: Twitter fetch returned empty stdout]", file=sys.stderr)
            return items
        data = json.loads(res.stdout)
        # 🚨 agent-reach 在 backend 不可用时返回 returncode=0 + ok=false + items=[]，
        #    旧逻辑静默返回空列表，导致 Section 1 长期消失且无任何日志。
        if data.get("ok") is False:
            _err = data.get("error") or {}
            _attempts = (data.get("meta") or {}).get("attempts") or []
            print(f"[ERROR: Twitter backend unavailable] code={_err.get('code')} "
                  f"msg={_err.get('message')} attempts={json.dumps(_attempts, ensure_ascii=False)[:300]}",
                  file=sys.stderr)
            return items
        for it in data.get("items", []):
                text_content = it.get("text") or it.get("title") or ""
                url = it.get("url") or ""
                author = it.get("author") or "AI Researcher"
                pub_at = it.get("published_at") or "实时动态"
                
                # 简单清洗推文正文作为摘要与标题
                clean_lines = [l.strip() for l in text_content.splitlines() if l.strip()]
                first_line = clean_lines[0] if clean_lines else "全球 AI 前沿动态突破"
                if len(first_line) > 35:
                    first_line = first_line[:35] + "..."
                
                # 提取 tweet_id
                tweet_id = url.split("status/")[-1].split("?")[0] if "status/" in url else hashlib.md5(text_content.encode()).hexdigest()[:12]
                zh_desc = translate_to_zh(text_content[:200])

                items.append({
                    "title": f"推特先锋: @{author}: {first_line}",
                    "desc": zh_desc or text_content[:150],
                    "url": url,
                    "source": "twitter",
                    "author": author,
                    "published_at": pub_at[:16] if len(pub_at) >= 16 else pub_at,
                    "badge": "X · 先锋推文",
                    "unique_id": f"tw_{tweet_id}",
                    "raw": it
                })
    except Exception as e:
        print(f"[ERROR: Twitter fetch failed]: {type(e).__name__}: {e}", file=sys.stderr)
    if not items:
        print("[WARN: Twitter/Section 1 本轮抓取 0 条 —— 请检查 9222 端口占用与 opencli 登录态]",
              file=sys.stderr)
    return items[:limit]




# ---------------------------------------------------------------------------
# 官方厂商博客通道（Anthropic / OpenAI / DeepMind）
# 目的：Claude 5.2 这类官方公告能结构性进入速报，而非只靠 X 转发
# ---------------------------------------------------------------------------

# 第一层：公司/实验室官方（可当事实陈述）。value 是 URL 列表，按顺序兜底重试。
OFFICIAL_FEEDS = [
    ("openai", "OpenAI 官方", ["https://openai.com/news/rss.xml", "https://openai.com/index/rss.xml"]),
    ("deepmind", "DeepMind 官方", ["https://deepmind.google/blog/rss.xml"]),
    ("googleai", "Google AI 官方", ["https://blog.google/technology/ai/rss/"]),
    # ai.meta.com/blog/rss 2026-11-28 实测 400（该出口已不可用），改抓 Meta 官方工程博客
    ("metaai", "Meta 官方工程博客", ["https://engineering.fb.com/feed/"]),
    ("msr", "微软研究院", ["https://www.microsoft.com/en-us/research/feed/"]),
    ("nvidia", "NVIDIA 新闻", ["https://nvidianews.nvidia.com/rss"]),
    ("huggingface", "Hugging Face 官方", ["https://huggingface.co/blog/feed.xml"]),
]
OFFICIAL_HTML = [
    ("anthropic", "Anthropic 官方", "https://www.anthropic.com/news"),
]
# 第二层：具名权威媒体（credibility=media，不进「官方」位）
# Reuters 官方 RSS（www.reuters.com/technology/rss）2026-11-28 实测返回 401，
# feeds.reuters.com 更是 SSL EOF（域名已停用），所以改走 Google News 的 site: 检索源
# —— 条目仍然是 Reuters 原文（title 尾部带 " - Reuters"），不拿第三方转载冒充。
MEDIA_FEEDS = [
    ("reuters", "Reuters 科技",
     ["https://news.google.com/rss/search?q=when:3d+site:reuters.com+technology&hl=en-US&gl=US&ceid=US:en"]),
    ("arstechnica", "Ars Technica", ["https://feeds.arstechnica.com/arstechnica/technology-lab"]),
    ("verge", "The Verge AI", ["https://www.theverge.com/rss/ai-artificial-intelligence/index.xml"]),
    ("ieee", "IEEE Spectrum", ["https://spectrum.ieee.org/feeds/feed.rss"]),
    ("electrek", "Electrek", ["https://electrek.co/feed/"]),
]
# ── 官方源通用解析（2026-11-25 增补国内厂商：官网多是 SSR 列表页 / sitemap，没有 RSS）──
_HTML_DATE_RE = re.compile(r"20\d{2}\s*[-/年.]\s*\d{1,2}\s*[-/月.]\s*\d{1,2}")
_HTML_NAV_JUNK = {"english", "中文（中国）", "中文", "首页", "home", "更多", "查看更多", "view more",
                  "next", "previous", "上一页", "下一页", "登录", "login", "文档", "docs", "menu"}


def _clean_html_title(raw: str) -> str:
    """去标签/压空白；把「MiniMax H3MiniMax H3」这类重复半段折成一个。"""
    txt = re.sub(r"<[^>]+>", "", raw)
    txt = re.sub(r"\s+", " ", txt).strip()
    half = len(txt) // 2
    if len(txt) >= 8 and half and txt[:half].strip() == txt[half:].strip():
        txt = txt[:half].strip()
    return txt


def _parse_html_list(html_text: str, limit: int, base_url: str = "",
                     link_pattern: str = "") -> List[Dict[str, Any]]:
    """服务端渲染的官方列表页 → [{title,url,date,summary}]（按页面顺序 = 由新到旧）。"""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    pat = re.compile(link_pattern) if link_pattern else None
    for m in re.finditer(r'<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html_text, re.S):
        href, inner = m.group(1), m.group(2)
        if pat and not pat.search(href):
            continue
        title = _clean_html_title(inner)
        if not (4 <= len(title) <= 90) or title.lower() in _HTML_NAV_JUNK:
            continue
        url = urljoin(base_url, href) if base_url else href
        if url in seen:
            continue
        seen.add(url)
        seg = html_text[max(0, m.start() - 300):m.end() + 300]
        d = _HTML_DATE_RE.search(seg)
        out.append({"title": title, "url": url,
                    "date": d.group(0).replace("年", "-").replace("月", "-").replace("日", "")
                    .replace("/", "-").replace(".", "-") if d else "",
                    "summary": ""})
        if len(out) >= limit:
            break
    return out


def _parse_sitemap(xml_text: str, limit: int, base_url: str = "",
                   link_pattern: str = "", fetch_titles: bool = True,
                   timeout_sec: float = 8.0) -> List[Dict[str, Any]]:
    """sitemap.xml → 条目链接（再逐条取页面 <title>，因为 sitemap 只有 loc）。

    2026-11-25 DeepSeek：官网 /news/ 是 404、/updates 客户端渲染、GitHub releases 空，
    唯一机器可读的官方出口就是 api-docs 的 sitemap（只有 URL，无标题无日期）。
    """
    pat = re.compile(link_pattern) if link_pattern else None
    locs = [u.strip() for u in re.findall(r"<loc>([^<]+)</loc>", xml_text)]
    cand = [u for u in locs if (pat.search(u) if pat else True)]
    cand.sort(reverse=True)          # slug 通常是日期型，倒序≈由新到旧
    out: List[Dict[str, Any]] = []
    for url in cand[:max(limit * 2, limit)]:
        title, date = "", ""
        if fetch_titles:
            try:
                page = _blog_get(url, min(timeout_sec, 8.0))
                tm = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
                title = _clean_html_title(tm.group(1)) if tm else ""
                dm = _HTML_DATE_RE.search(re.sub(r"<[^>]+>", " ", page)[:4000])
                date = dm.group(0) if dm else ""
            except Exception:  # noqa: BLE001 — 单条取标题失败不影响整源
                title = ""
        if not title:
            slug = [p for p in url.rstrip("/").split("/") if p][-1]
            title = re.sub(r"[-_]+", " ", slug).strip()
        out.append({"title": title, "url": url, "date": date, "summary": ""})
        if len(out) >= limit:
            break
    return out


# 源健康度（R4）：name → {"count": n, "reason": "" | "timeout" | "empty" | "parse_error"}
LAST_SOURCE_HEALTH: Dict[str, Dict[str, Any]] = {}
_UA_BLOG = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


def _blog_get(url: str, timeout: float = 20.0) -> str:
    """带 gzip 解压的 GET（DeepMind 的 RSS 是 gzip 压缩流）"""
    import gzip
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA_BLOG,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, identity",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        # 2026-11-28 Meta 事故：源早被下线（ai.meta.com/blog/rss 返回 404/400），
        # 旧代码只报 `fetch_error:HTTPError`，看不出是「源地址死了」还是「网络抖」，
        # 于是连着 54 轮被当成临时故障。这里把状态码带出来。
        raise FeedFetchError(f"HTTP{exc.code} {exc.reason}", status=exc.code, url=url) from exc
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw.decode("utf-8", errors="replace")


class FeedFetchError(Exception):
    """抓取阶段的错误（带 HTTP 状态码，供 source health 精确归因）。"""

    def __init__(self, msg: str, status: int = 0, url: str = ""):
        super().__init__(msg)
        self.status = status
        self.url = url


def _looks_like_html(text: str) -> bool:
    """响应体是网页而不是 feed —— CDN 拦截/登录墙的典型表现。

    之前这种响应会一路走到 `ET.fromstring` 才炸，日志报「RSS 解析失败」，
    把「源被挡了」误诊成「解析器坏了」（NVIDIA 就是这么被误判的）。
    """
    head = (text or "")[:600].lstrip().lower()
    return head.startswith("<!doctype html") or head.startswith("<html") or "<head" in head


class FeedParseError(Exception):
    """解析阶段的错误：拿到的东西根本不是一个 feed（或 XML 坏了）。"""


def _parse_feed_items(xml_text: str, limit: int) -> List[Dict[str, Any]]:
    """解析 RSS 2.0 / Atom，返回 title/link/date/summary"""
    out: List[Dict[str, Any]] = []
    if _looks_like_html(xml_text):
        # 不是解析器的问题：拿到的是网页（反爬/登录墙），据实报出来
        raise FeedParseError("响应是 HTML 网页而不是 RSS/Atom（大概率被 CDN 拦截）")
    try:
        root = ET.fromstring(xml_text.encode("utf-8", errors="replace"))
    except Exception as exc:
        raise FeedParseError(f"{exc}") from exc

    def _txt(el) -> str:
        return "".join(el.itertext()).strip() if el is not None else ""

    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        title = link = date = summary = ""
        for ch in list(node):
            name = ch.tag.split("}")[-1]
            if name == "title":
                title = _txt(ch)
            elif name == "link":
                link = (ch.get("href") or _txt(ch) or "").strip()
            elif name in ("pubDate", "published", "updated", "date"):
                date = _txt(ch)
            elif name in ("description", "summary", "content"):
                summary = _txt(ch)
        if title and link:
            out.append({"title": title, "url": link, "date": date,
                        "summary": _strip_md_noise(summary)})
        if len(out) >= limit:
            break
    return out


def _parse_anthropic_html(html_text: str, limit: int) -> List[Dict[str, Any]]:
    """Anthropic 无 RSS，从 /news 列表页解析标题与摘要"""
    out: List[Dict[str, Any]] = []
    pattern = re.compile(
        r'href="(/news/[a-z0-9\-]+)"[^>]*>\s*<span[^>]*>\s*<span[^>]*>\s*<h3[^>]*>(.*?)</h3>',
        re.S,
    )
    seen = set()
    for m in pattern.finditer(html_text):
        href, raw_title = m.group(1), m.group(2)
        if href in seen:
            continue
        seen.add(href)
        title = _strip_md_noise(re.sub(r"<[^>]+>", "", raw_title)).strip()
        if not title or title.lower() in ("announcements", "news"):
            continue
        out.append({"title": title, "url": "https://www.anthropic.com" + href,
                    "date": "", "summary": ""})
        if len(out) >= limit:
            break
    return out


def _fetch_one_feed(key: str, label: str, urls, parser, limit: int, timeout_sec: float,
                    max_days: Optional[int], badge: str) -> List[Dict[str, Any]]:
    """抓单个源（多 URL 兜底），失败把原因写进 LAST_SOURCE_HEALTH（R4：不许静默）。"""
    global LAST_SOURCE_HEALTH
    entries: List[Dict[str, Any]] = []
    reason = "empty"
    for url in (urls if isinstance(urls, (list, tuple)) else [urls]):
        try:
            text = _blog_get(url, timeout_sec)
        except FeedFetchError as exc:
            # 带状态码：404/400 = 源地址已失效（要换 URL），429/503 = 限流（等下一轮）
            reason = f"fetch_error:HTTP{exc.status or '?'}"
            print(f"[source] {label} ← {url} 抓取失败（{exc.status or '?'}）", file=sys.stderr)
            continue
        except Exception as exc:  # noqa: BLE001 — 单源失败只记账，不影响其他源
            low = str(exc).lower()
            reason = "timeout" if ("timed out" in low or "timeout" in low) else f"fetch_error:{type(exc).__name__}"
            continue
        try:
            entries = parser(text, max(limit * 3, 6))
        except FeedParseError as exc:
            reason = f"parse_error:{str(exc)[:60]}"
            print(f"[WARN: {label} 不是有效 feed：{exc}]", file=sys.stderr)
            entries = []
            continue
        except Exception as exc:  # noqa: BLE001
            reason = f"parse_error:{type(exc).__name__}"
            entries = []
            continue
        if entries:
            break

    now = datetime.datetime.now()
    out: List[Dict[str, Any]] = []
    for e in entries:
        dt = None
        if e.get("date"):
            try:
                dt = parsedate_to_datetime_safe(e["date"])
            except Exception:  # noqa: BLE001 — 日期坏了不该丢掉这条
                dt = None
        if max_days is not None and dt is not None and (now - dt).days > max_days:
            continue
        desc = (shape_desc(e.get("title", ""), [e.get("summary", "")])
                if e.get("summary") else e.get("title", ""))
        out.append({
            "title": e["title"],
            "desc": desc,
            "url": e["url"],
            "source": key,
            "badge": badge,
            "published_at": e.get("date") or "",
            # 无日期的官方条目（智谱/MiniMax/Kimi 列表页、DeepSeek sitemap 都没有日期）
            # 必须显式标记：渲染层不许把它说成「今日实时」（那是编新鲜度）。
            "date_unknown": not e.get("date"),
            "formatted_cst": e.get("date") or "官网未标日期",
            "unique_id": f"{key}_{hashlib.md5(e['url'].encode()).hexdigest()[:12]}",
        })

    LAST_SOURCE_HEALTH[key] = {"label": label, "count": len(out),
                               "reason": "" if out else reason}
    print(f"[source] {label} → {len(out)} 条" + ("" if out else f"（原因：{reason}）"),
          file=sys.stderr)
    return out


def _dispatch_feeds(feeds, parser, limit: int, timeout_sec: float,
                    max_days: Optional[int], badge_fmt: str) -> List[Dict[str, Any]]:
    """并发抓多个源（R5：总预算 ≤45s，任一源超时不拖累其他源）。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    items: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(feeds)))) as pool:
        futs = [pool.submit(_fetch_one_feed, key, label, urls, parser,
                            limit, timeout_sec, max_days, badge_fmt.format(label=label))
                for key, label, urls in feeds]
        for fut in as_completed(futs):
            try:
                items.extend(fut.result() or [])
            except Exception as exc:  # noqa: BLE001 — 兜底，绝不中断整轮
                print(f"[WARN: 官方/媒体源并发任务异常: {type(exc).__name__}: {exc}]", file=sys.stderr)
    return items


def _official_source_specs() -> List[Dict[str, Any]]:
    """官方源清单：优先 trends.yaml `official.sources`，读不到就回落内置 8 源。

    配置解析失败**不能**让整个速报挂掉（速报是本机定时任务，宁可少几个源也要出片），
    所以这里吞异常并打 WARN —— 与 config.validate 的 fail-fast 是两层：配置**写好**时
    写错会当场炸；这里只是兜住「yaml 都读不出来」的极端情况。
    """
    try:
        from src.digest.config import official_sources
        return official_sources()
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN: 官方源配置读取失败，回落内置 8 源: {type(exc).__name__}: {exc}]",
              file=sys.stderr)
        return ([{"name": k, "label": lb, "kind": "rss", "urls": list(u)} for k, lb, u in OFFICIAL_FEEDS]
                + [{"name": k, "label": lb, "kind": "html", "urls": [u], "link_pattern": "/news/"}
                   for k, lb, u in OFFICIAL_HTML])


def fetch_official_blog_posts(limit: int = 4, timeout_sec: float = 25.0,
                              max_days: int = 7) -> List[Dict[str, Any]]:
    """抓取官方厂商博客（7 个 RSS + Anthropic HTML），并发执行且每源独立失败。

    R1：官方第一层补齐；R4：抓空必须打印 `[source] X → 0 条（原因）`；
    R5：并发抓取，单源超时不拖累其他源。
    """
    specs = _official_source_specs()
    items: List[Dict[str, Any]] = []
    rss_specs = [d for d in specs if d.get("kind") == "rss"]
    if rss_specs:
        items += _dispatch_feeds([(d["name"], d["label"], d["urls"]) for d in rss_specs],
                                 _parse_feed_items, limit, timeout_sec, max_days, "📢 {label}")
    for d in specs:
        kind = d.get("kind")
        if kind not in ("html", "sitemap"):
            continue
        base = (d.get("urls") or [""])[0]
        pat = d.get("link_pattern") or ""
        if kind == "html":
            # Anthropic 用专用解析（结构特殊），其余走通用列表页解析
            parser = (_parse_anthropic_html if d["name"] == "anthropic"
                      else partial(_parse_html_list, base_url=base, link_pattern=pat))
        else:
            parser = partial(_parse_sitemap, base_url=base, link_pattern=pat,
                             fetch_titles=True, timeout_sec=min(timeout_sec, 8.0))
        items += _dispatch_feeds([(d["name"], d["label"], d["urls"])], parser,
                                 limit, timeout_sec, None, "📢 {label}")

    if not items:
        print("[WARN: 官方博客通道本轮 0 条 —— 各源均已失败或全部超期]", file=sys.stderr)
        return []

    # 按来源轮转交错，避免单一源（OpenAI 条目多）挤掉其他厂商
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        buckets.setdefault(str(it.get("source")), []).append(it)
    order = [d["name"] for d in specs]
    merged: List[Dict[str, Any]] = []
    while len(merged) < limit and any(buckets.get(k) for k in order):
        for k in order:
            if buckets.get(k):
                merged.append(buckets[k].pop(0))
                if len(merged) >= limit:
                    break
    return merged


def fetch_media_news(limit: int = 3, timeout_sec: float = 20.0,
                     max_days: Optional[int] = 3) -> List[Dict[str, Any]]:
    """R2 第二层：具名权威媒体（Reuters / Ars / Verge / IEEE / Electrek）。

    条目标记 `credibility=media`，由编排层打标；这里只保证来源与结构。
    """
    items = _dispatch_feeds(MEDIA_FEEDS, _parse_feed_items, limit, timeout_sec,
                            max_days, "📰 {label}")
    if not items:
        print("[WARN: 媒体层本轮 0 条]", file=sys.stderr)
        return []
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for it in items:
        buckets.setdefault(str(it.get("source")), []).append(it)
    order = [k for k, _, _ in MEDIA_FEEDS]
    merged: List[Dict[str, Any]] = []
    while len(merged) < limit and any(buckets.get(k) for k in order):
        for k in order:
            if buckets.get(k):
                merged.append(buckets[k].pop(0))
                if len(merged) >= limit:
                    break
    return merged


def parsedate_to_datetime_safe(s: str) -> Optional[datetime.datetime]:
    """RSS 日期兼容解析（RFC822 / ISO8601）"""
    from email.utils import parsedate_to_datetime
    s = str(s).strip()
    try:
        return parsedate_to_datetime(s).replace(tzinfo=None)
    except (TypeError, ValueError) as exc:
        print(f"[DEBUG: RSS 日期非 RFC822 格式，回退 ISO 解析: {s[:24]} ({exc})]", file=sys.stderr)
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.datetime.strptime(s[:len("2026-11-10T12:00:00+00:00")], fmt)
            return dt.replace(tzinfo=None)
        except ValueError as exc:
            print(f"[DEBUG: 日期格式不匹配 {fmt}: {exc}]", file=sys.stderr)
    print(f"[WARN: RSS 日期无法解析，按无日期处理: {s[:24]}]", file=sys.stderr)
    return None
