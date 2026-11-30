#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LLM 请求头验收（CPA 下线 → opencode zen/go 迁移，2026-11-30）。

背景：CPA（127.0.0.1 的本地代理，2026-11-30 全线下线）停用后，流水线 LLM 改指
opencode zen 网关。该网关强制三条头，缺 x-opencode-session 直接 400：
    {'type':'error','error':{'type':'MissingSessionID', ...}}
本门禁锁四件事：

  T1 pipeline.yaml 声明的「头名 → 环境变量名」映射能被 LLMClient 读到
  T2 三个头最终进了 OpenAI 客户端的 default_headers（构造参数断言，不打网络）
  T3 环境变量缺失时不抛错、也不发空值头（避免半配状态静默发垃圾头）
  T4 --live：真打一次 llm.fast，证明 400 MissingSessionID 已消失（需要 .env + 额度）

用法：
    python3.14 scripts/test_llm_headers.py          # 离线（默认）
    python3.14 scripts/test_llm_headers.py --live   # 加跑真实调用
"""
import os
import sys
import types
from pathlib import Path

PROJ = Path("/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")
sys.path.insert(0, str(PROJ))

REQUIRED = ("User-Agent", "x-opencode-client", "x-opencode-session")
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


def _client(slot: str = "llm.fast"):
    from src.llm.client import LLMClient
    return LLMClient(slot)


def t1_mapping() -> None:
    from src.pipeline.contracts import load_pipeline
    cfg = load_pipeline(PROJ / "pipeline.yaml")
    for slot in ("llm.main", "llm.fast"):
        hm = (cfg["providers"][slot].get("headers") or {})
        check(f"T1 {slot} 声明了 headers 映射", isinstance(hm, dict) and len(hm) == 3, f"{sorted(hm)}")
        check(f"T1 {slot} 头名齐全",
              all(h in hm for h in REQUIRED), f"{sorted(hm)}")


def t2_client_headers() -> None:
    c = _client()
    got = c.default_headers
    check("T2 default_headers 含三条头",
          all(h in got for h in REQUIRED), f"{sorted(got)}")
    check("T2 x-opencode-session 非空",
          bool(got.get("x-opencode-session")), f"len={len(got.get('x-opencode-session', ''))}")


def t3_openai_kwargs() -> None:
    """用假 openai 模块截获构造参数，证明头真的传给了客户端。"""
    captured = {}

    class FakeCompletions:
        def create(self, **kw):
            raise RuntimeError("not used")

    class FakeChat:
        completions = FakeCompletions()

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.chat = FakeChat()

    fake = types.ModuleType("openai")
    fake.OpenAI = FakeOpenAI
    old = sys.modules.get("openai")
    sys.modules["openai"] = fake
    try:
        c = _client()
        c._openai()
    finally:
        if old is not None:
            sys.modules["openai"] = old
        else:
            sys.modules.pop("openai", None)

    dh = captured.get("default_headers") or {}
    check("T3 构造 OpenAI 时带 default_headers", bool(dh), f"{sorted(dh)}")
    check("T3 三条头全部落到客户端",
          all(h in dh for h in REQUIRED), f"{sorted(dh)}")
    check("T3 base_url 指向 opencode", "opencode.ai" in str(captured.get("base_url")),
          str(captured.get("base_url")))


def t4_missing_env() -> None:
    """把映射指向不存在的环境变量：不抛错，也不发空值头。

    注意不能用 pop(os.environ) —— LLMClient 内部 load_dotenv 会把 .env 的值再灌回来。
    """
    from src.pipeline.contracts import load_pipeline
    from src.llm.client import LLMClient

    cfg = load_pipeline(PROJ / "pipeline.yaml")
    providers = cfg["providers"]
    providers["llm.fast"] = {
        **providers["llm.fast"],
        "headers": {
            "User-Agent": "LLM_HEADER_USER_AGENT",
            "x-opencode-client": "LLM_HEADER_NOT_SET_XYZ",
        },
    }
    try:
        c = LLMClient("llm.fast", cfg=cfg)
        ok = "x-opencode-client" not in c.default_headers and c.default_headers.get("User-Agent")
        check("T4 映射指向未设置的 env → 跳过该头不抛错", bool(ok), f"{sorted(c.default_headers)}")
    except Exception as exc:  # noqa: BLE001
        check("T4 映射指向未设置的 env → 跳过该头不抛错", False, f"{type(exc).__name__}: {exc}")


def t5_live() -> None:
    c = _client("llm.fast")
    try:
        out = c.complete([{"role": "user", "content": "只回复一个字：好"}], temperature=0, task="header_smoke")
        check("T5 真实调用返回内容（400 已消失）", bool(out.strip()), repr(out[:40]))
    except Exception as exc:  # noqa: BLE001
        check("T5 真实调用返回内容（400 已消失）", False, f"{type(exc).__name__}: {str(exc)[:160]}")


def main() -> int:
    t1_mapping()
    t2_client_headers()
    t3_openai_kwargs()
    t4_missing_env()
    if "--live" in sys.argv:
        t5_live()
    total = PASS + len(FAIL)
    print(f"\n{'-' * 60}\n{PASS}/{total} PASS" + (f"，失败：{FAIL}" if FAIL else "，全部通过"))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
