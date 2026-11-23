#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""速报可信度改造验收（SPEC-20261120 A1~A6）。

全部用假信源跑，不打网络；A5 用抛 timeout 的假 _blog_get。
"""
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

from src.digest import credibility, orchestrator  # noqa: E402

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


def item(source: str, title: str, uid: str, days_ago: int = 0) -> dict:
    import datetime
    # parse_to_cst 把无时区串当 UTC 再转 +8，所以这里用 UTC 时间生成，避免被时效门禁误杀
    dt = (datetime.datetime.utcnow() - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return {"title": title, "desc": title, "url": f"https://ex.com/{uid}", "source": source,
            "unique_id": uid, "published_at": dt, "formatted_cst": dt,
            "raw": {"published_at": dt}}


def make_cfg(tmp: Path, with_x: bool = True) -> dict:
    srcs = [{"name": "blog", "count": 2, "max_days": 7, "limit": 5, "timeout_sec": 5},
            {"name": "media", "count": 1, "max_days": 3, "limit": 5, "timeout_sec": 5}]
    if with_x:
        srcs.append({"name": "x", "count": 1, "max_days": 2})
    return {
        "papers": True, "dedupe_window_days": 5, "fill_gap": False,
        "paths": {"seen_file": str(tmp / "seen.json"),
                  "snapshot_file": str(tmp / "snap.json")},
        "x": {"queries": ["q"], "limit_per_query": 3, "timeout_sec": 3},
        "sections": [
            {"id": "official_x", "title": "Section 1 官方", "link_label": "原文", "total": 3, "sources": srcs},
            {"id": "papers", "title": "Section 2 论文", "link_label": "论文", "total": 2,
             "sources": [{"name": "hf", "count": 1, "max_days": 3, "limit": 5, "timeout_sec": 5}]},
            {"id": "open_source", "title": "Section 3 开源", "link_label": "原文", "total": 2,
             "merge": True, "min_expected": 1,
             "sources": [{"name": "github", "count": 2, "max_days": None, "limit": 5, "timeout_sec": 5}]},
        ],
    }


class FakeFetchers:
    """可编排的假信源。"""

    def __init__(self, blog=(), media=(), hf=(), github=(), x=()):
        self.blog, self.media, self.hf, self.github, self.x = blog, media, hf, github, x
        self._orig = dict(orchestrator.FETCHERS)
        self._orig_x = orchestrator.fetch_x_pool

    def __enter__(self):
        orchestrator.FETCHERS.update({
            "blog": lambda limit, timeout_sec, **_: list(self.blog),
            "media": lambda limit, timeout_sec, **_: list(self.media),
            "hf": lambda limit, timeout_sec, **_: list(self.hf),
            "github": lambda limit, timeout_sec, **_: list(self.github),
        })
        orchestrator.fetch_x_pool = lambda *a, **k: list(self.x)
        return self

    def __exit__(self, *exc):
        orchestrator.FETCHERS.clear()
        orchestrator.FETCHERS.update(self._orig)
        orchestrator.fetch_x_pool = self._orig_x
        return False


def run(cfg, writing=False):
    return orchestrator.build_unified_hotspot_digest(cfg, writing=writing)


def main() -> int:
    # ── A1 正常一轮 ───────────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg = make_cfg(tmp)
        blog = [item("openai", "OpenAI 发布新模型", "b1")]
        media = [item("reuters", "路透报道某公司", "m1")]
        x = [item("x", "@leaker: Gemini 4 评估泄露", "x1")]
        with FakeFetchers(blog=blog, media=media, x=x,
                          hf=[item("hf", "论文 A", "p1")],
                          github=[item("github", "repo/x 爆火", "g1")]):
            text, snap = run(cfg)
        sec1 = text.split("## Section 2")[0]
        check("A1 Section1 至少 1 条 official", "OpenAI 发布新模型" in sec1, sec1.splitlines()[1][:30] if sec1 else "")
        check("A1 正文 0 条 rumor（X 不在正文）", "@leaker" not in text.split("### 🕵️ 线索池")[0])
        check("A1 线索池存在且含该条", "🕵️ 线索池" in text and "评估泄露" in text)
        check("A1 线索池行不带编号", "· " in text.split("🕵️ 线索池")[1])
        check("A1 snapshot 编号只给可信条目",
              all(not str(k).startswith("线索") for k in snap if snap[k].get("credibility") != "rumor"))
        check("A1 snapshot 线索条目单独命名空间", any(str(k).startswith("线索") for k in snap))

    # ── A2 官方源全空 ────────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with FakeFetchers(blog=[], media=[item("arstechnica", "Ars 报道", "m2")],
                          x=[item("x", "@leaker: 听说内部人士爆料", "x2")],
                          hf=[], github=[]):
            text, snap = run(make_cfg(tmp))
        body = text.split("### 🕵️ 线索池")[0]
        check("A2 官方空时不用 rumor 补位", "听说内部人士爆料" not in body)
        check("A2 末尾出现官方源为空告警", "本期官方源为空" in text)
        check("A2 正文里没有 rumor 条目", all(v.get("credibility") != "rumor" for k, v in snap.items()
                                            if not str(k).startswith("线索")))

    # ── A3 论文板块 ──────────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with FakeFetchers(blog=[item("anthropic", "Anthropic 公告", "b3")],
                          hf=[item("hf", "arXiv:2611.10488 多模态对齐", "p3")], github=[]):
            text, snap = run(make_cfg(tmp))
        check("A3 出现论文板块", "Section 2 论文" in text)
        check("A3 论文条目 credibility=paper",
              any(v.get("credibility") == "paper" for v in snap.values()))
        check("A3 论文在 Section1 之后", text.index("Section 1") < text.index("Section 2 论文"))

    # ── A4 X 只有爆料 ───────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        with FakeFetchers(blog=[], media=[], github=[],
                          x=[item("x", "@a: 泄露一", "x4a"), item("x", "@b: 听说二", "x4b")]):
            text, snap = run(make_cfg(tmp))
        check("A4 正文 0 条 rumor", "@a" not in text.split("### 🕵️ 线索池")[0])
        check("A4 线索池 ≥1 条", "线索池" in text and text.count("· ") >= 1)
        check("A4 线索池无编号行", not any(ln.strip()[:2] in ("1.", "2.") for ln in
                                     text.split("### 🕵️ 线索池")[1].splitlines()))

    # ── A5 单源超时不拖累其他源 ─────────────────────────────────
    import src.crawlers.atomic_fetchers as af
    orig_get = af._blog_get
    calls = {"n": 0}

    def flaky_get(url, timeout=20):
        calls["n"] += 1
        if "deepmind" in url:
            raise TimeoutError("timed out")
        if "nvidianews" in url:
            return "<rss><channel><item><title>NVIDIA 新品</title><link>https://n/1</link></item></channel></rss>"
        raise TimeoutError("timed out")   # 其余源全部超时

    try:
        af._blog_get = flaky_get
        af.LAST_SOURCE_HEALTH.clear()
        items = af.fetch_official_blog_posts(limit=5, timeout_sec=2, max_days=7)
    finally:
        af._blog_get = orig_get
    check("A5 单源成功即出条目（其他源超时不影响）",
          any("NVIDIA 新品" == i["title"] for i in items), f"{len(items)} 条")
    check("A5 抓空源记录了 timeout 原因",
          any(v.get("reason") == "timeout" for v in af.LAST_SOURCE_HEALTH.values()),
          str({k: v.get("reason") for k, v in list(af.LAST_SOURCE_HEALTH.items())[:3]}))

    # ── A6 回滚开关 ─────────────────────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        os.environ["DIGEST_CREDIBILITY"] = "off"
        try:
            check("A6 开关生效", credibility.enabled() is False)
            with FakeFetchers(blog=[item("openai", "官方一条", "b6")],
                              x=[item("x", "@leaker: 爆料进正文", "x6")], github=[]):
                text, snap = run(make_cfg(tmp))
        finally:
            os.environ.pop("DIGEST_CREDIBILITY", None)
        check("A6 off 时无线索池", "线索池" not in text)
        check("A6 off 时 rumor 照旧进正文", "爆料进正文" in text)
        check("A6 on 时有线索池（对照）", credibility.enabled() is True)

    # ── A7 同源细分（HF 博客 vs HF 论文）─────────────────────────
    hf_blog = {"source": "huggingface", "url": "https://huggingface.co/blog/x", "unique_id": "huggingface_ab"}
    hf_paper = {"source": "huggingface", "url": "https://huggingface.co/papers/2611.26232",
                "unique_id": "hf_2611.26232"}
    arxiv_item = {"source": "arxiv", "url": "http://arxiv.org/abs/2611.10488", "unique_id": "arxiv_2611.10488"}
    check("A7 HF 博客 = official", credibility.assign(hf_blog) == "official")
    check("A7 HF 论文 = paper", credibility.assign(hf_paper) == "paper")
    check("A7 arXiv = paper", credibility.assign(arxiv_item) == "paper")
    check("A7 历史条目缺字段 = media（R10）",
          credibility.assign({"source": "unknown_src", "url": "u"}) == "media")

    print(f"\nPASS {PASS} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
    return 1 if FAIL else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
