#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""国内厂商官方源接入回归（2026-11-25）。

覆盖三件事：
  1) trends.yaml 里的官方源清单结构合法、全部 official 档；
  2) 每个 URL 的**域名确实属于该厂商**（防止把第三方转载/搬运站当官方源）；
  3) 解析器对 SSR 列表页 / sitemap 的行为（fixture，离线可跑）。
"""
import sys

sys.path.insert(0, "/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")

from src.crawlers.atomic_fetchers import _parse_html_list, _parse_sitemap  # noqa: E402
from src.digest.config import official_disabled, official_sources  # noqa: E402
from src.digest.credibility import tier_for  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, got=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} {name}" + (f" | {got}" if got and not cond else ""))


# 厂商 → 允许的官方域名（子域可放宽）
OFFICIAL_HOSTS = {
    "zhipu": ("zhipuai.cn", "z.ai", "bigmodel.cn"),
    "minimax": ("minimaxi.com", "minimax.io", "minimax.cn"),
    "deepseek": ("deepseek.com",),
    "kimi": ("moonshot.cn", "platform.kimi.com"),
    "qwen": ("qwenlm.github.io", "github.com"),
    "hunyuan": ("github.com", "hunyuan.tencent.com"),
    "stepfun": ("github.com", "stepfun.com"),
    "modelbest": ("github.com", "modelbest.cn"),
}

REQUIRED_VENDORS = ("zhipu", "minimax", "deepseek", "kimi", "qwen", "hunyuan", "stepfun", "modelbest")

srcs = {d["name"]: d for d in official_sources()}
for v in REQUIRED_VENDORS:
    check(f"① {v} 已登记官方源", v in srcs)

check("① 官方源数量 ≥ 16（8 海外 + 8 国内）", len(srcs) >= 16, str(len(srcs)))
for name, d in srcs.items():
    check(f"① {name} 的档位 = official", tier_for(name) == "official", tier_for(name))
    check(f"① {name} 的 kind 合法", d["kind"] in ("rss", "html", "sitemap"), d["kind"])
    check(f"① {name} 的 URL 全是 http(s)", all(u.startswith("http") for u in d["urls"]), str(d["urls"]))
    if d["kind"] in ("html", "sitemap"):
        check(f"① {name} 有 link_pattern", bool(d.get("link_pattern")), "")

for v, hosts in OFFICIAL_HOSTS.items():
    if v not in srcs:
        continue
    ok = all(any(h in u for h in hosts) for u in srcs[v]["urls"])
    check(f"② {v} 的域名属于厂商自有域", ok, str(srcs[v]["urls"]))

disabled = {d["name"]: d for d in official_disabled()}
check("② Seed 未接入但有原因（不许静默丢）",
      "seed" in disabled and bool(disabled["seed"].get("reason")),
      str(disabled.get("seed")))
check("② disabled 里的源不会出现在抓取清单", all(n not in srcs for n in disabled))

# ── ③ 解析器 fixture（离线）────────────────────────────────────
HTML = """
<html><body>
 <a href="/blog/minimax-h3">MiniMax H3MiniMax H3</a>
 <a href="/m-plan">M Plan</a>
 <a href="/blog/minimax-m3">MiniMax M3</a>
 <a href="https://www.minimaxi.com/blog/minimax-h3">MiniMax H3 重复</a>
 <a href="/blog/minimax-music">MiniMax Music 3.0</a>
</body></html>
"""
items = _parse_html_list(HTML, 5, base_url="https://www.minimaxi.com/news",
                         link_pattern="/blog/")
check("③ html：只捞匹配 pattern 的链接", all("/blog/" in i["url"] for i in items), str(items))
check("③ html：相对链接补成绝对链接",
      all(i["url"].startswith("https://www.minimaxi.com/") for i in items), str(items[0]["url"] if items else ""))
check("③ html：重复半段标题折叠", any(i["title"] == "MiniMax H3" for i in items), str([i["title"] for i in items]))
check("③ html：按 URL 去重", len({i["url"] for i in items}) == len(items), str(len(items)))

SM = """<?xml version="1.0"?><urlset>
<url><loc>https://api-docs.deepseek.com/news/news0725/</loc><changefreq>weekly</changefreq></url>
<url><loc>https://api-docs.deepseek.com/news/news1101/</loc><changefreq>weekly</changefreq></url>
<url><loc>https://api-docs.deepseek.com/guides/vision/</loc><changefreq>weekly</changefreq></url>
</urlset>"""
sm = _parse_sitemap(SM, 5, base_url="https://api-docs.deepseek.com", link_pattern="/news/",
                    fetch_titles=False)
check("③ sitemap：只保留 news 条目", len(sm) == 2, str([i["url"] for i in sm]))
check("③ sitemap：由新到旧（slug 倒序）", sm[0]["url"].endswith("news1101/"), str([i["url"] for i in sm]))
check("③ sitemap：无标题时用 slug 兜底并去掉连字符",
      sm[0]["title"] == "news1101", sm[0]["title"])

print(f"\nPASS {len(PASS)} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
sys.exit(1 if FAIL else 0)
