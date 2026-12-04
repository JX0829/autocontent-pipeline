"""抖音「作品描述」排版：构造 / 一次插入 / 回读校验（唯一实现）。

背景（2026-10 实测）：旧写法 `editor.type(caption, delay=10)` 是**逐字符**输入，
① contenteditable 把 `\n` 吞成空格，三段被压成一行；
② 每敲一个 `#` 都会唤起话题联想，编辑器在话题前后插入 `\u200b` + `\xa0`。
平台读回的真实文本：换行 0、零宽 5、NBSP 8 —— 手机上看起来像乱码。

修法：
- 排版改三段式（标题 / 简介 / 话题），话题放最后，符合抖音阅读习惯；
- 一次性写入，不逐字符：JS 按段落插 `<div>` → `keyboard.insert_text` → `fill` 逐级降级；
- 写完**回读编辑页文本**做校验（换行数 / 零宽 / NBSP / 正文一致），
  不合格自动重试一次，仍不合格就返回问题清单，由调用方记录并告警（不再静默）。

本模块被 `scripts/publish_douyin_cdp.py`、`src/providers/douyin.py`、
`src/utils/video_desc.py` 共用 —— 三处口径必须一致，别再各写一套。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable, List, Optional, Sequence

INVISIBLE = "\u200b\u200c\u200d\ufeff"   # 零宽字符（话题芯片插入的产物）
NBSP = "\xa0"
MIN_NEWLINES = 2                          # 标题 / 简介 / 话题 三段 = 至少 2 个换行


def _norm_tag(t: Any) -> str:
    s = str(t or "").strip()
    return s if s.startswith("#") else f"#{s}"


def build_caption(title: str, body: str, tags: Optional[Sequence[Any]] = None) -> str:
    """三段式：`标题` / `简介` / `#话题1 #话题2 …`，空段自动省略。

    旧格式是 `标题 #话题\\n正文`（话题夹在标题后），它正是触发编辑器逐字联想的入口，
    且平台读回时把整段压平，所以话题统一挪到末尾。
    """
    tag_str = " ".join(_norm_tag(t) for t in (tags or []) if str(t or "").strip())
    parts = [str(title or "").strip(), str(body or "").strip(), tag_str]
    return "\n\n".join(p for p in parts if p)


def split_paragraphs(text: str) -> List[str]:
    """段落切分：**任何**换行都算段界（旧实现只认空行 `\n{2,}`，导致
    「多段但只有一个 \n」的简介被整体当一段写入 → 后台被压平，2026-11-18 事故）。"""
    return [x.strip() for x in re.split(r"\n+", str(text or "")) if x.strip()]


def normalize(actual: str) -> str:
    """比对用归一化：去掉零宽、NBSP 当空格、压缩所有空白。"""
    s = str(actual or "")
    for c in INVISIBLE:
        s = s.replace(c, "")
    s = s.replace(NBSP, " ")
    return re.sub(r"\s+", "", s)


def verify_caption(actual: str, expected: str, min_newlines: int = MIN_NEWLINES,
                   newlines_advisory: bool = False) -> dict:
    """回读校验。返回 {ok, problems, notes, ...}。

    2026-11-23 第三次复发：以前「换行数 / 零宽 / NBSP」与「正文一致」一起决定 ok，
    平台把 `\n\n` 折叠成 `\n` 时换行数变少 → 内容一字不差也判失败（237 vs 238 就是这么来的，
    用户只能每次手工把 `\n\n` 改成 `\n` 绕过）。

    现在口径：
      · **ok 只由「去空白后的正文内容」决定**（内容保真才是硬约束）
      · 换行/零宽/NBSP 一律进 notes（排版证据，平台行为，不拦发布）
      · newlines_advisory 参数保留兼容，已无实际作用
    """
    text = str(actual or "")
    problems: List[str] = []
    notes: List[str] = []
    zw = sum(text.count(c) for c in INVISIBLE)
    nbsp = text.count(NBSP)
    newlines = text.count("\n")
    if zw:
        notes.append(f"零宽字符 {zw} 个")
    if nbsp:
        notes.append(f"NBSP {nbsp} 个（话题联想分隔符）")
    if newlines < min_newlines:
        notes.append(f"换行只有 {newlines} 个，期望 ≥{min_newlines}（平台并段/压平，不拦发布）")
    a, e = normalize(text), normalize(expected)
    if a != e:
        i = next((k for k in range(min(len(a), len(e))) if a[k] != e[k]), min(len(a), len(e)))
        problems.append(
            f"正文不一致（归一化后长度 {len(a)} vs {len(e)}，"
            f"首个差异在第 {i} 字：实际 {a[i:i + 12]!r} vs 期望 {e[i:i + 12]!r}）")
    return {"ok": not problems, "problems": problems, "notes": notes,
            "newlines": newlines, "zw": zw, "nbsp": nbsp, "len_norm": len(a), "len_expect": len(e)}


# ── 写入：一次插入，不逐字符 ────────────────────────────────────
_HTML_INSERT_JS = """
(editor, text) => {
  // 按空行切段，每段一个 <div>：contenteditable 只认块级元素当换行，
  // 直接插裸 \\n 会被折叠成空格（这正是旧写法被压平的机理）。
  editor.innerHTML = '';
  const paragraphs = String(text).split(/\\n+/);
  for (const p of paragraphs) {
    const div = document.createElement('div');
    for (const line of p.split('\\n')) {
      const span = document.createElement('span');
      span.textContent = line;
      div.appendChild(span);
      div.appendChild(document.createElement('br'));
    }
    if (!div.textContent) div.appendChild(document.createElement('br'));
    editor.appendChild(div);
  }
  editor.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' }));
  return editor.innerText;
}
"""


def read_caption(editor: Any) -> str:
    """读回编辑页当前文本（拿不到就当空串，由 verify 判不合格）。"""
    try:
        return editor.inner_text() or ""
    except Exception as exc:  # noqa: BLE001 — 读不到就是不合格，不抛栈
        logging.getLogger(__name__).warning(f"读取描述编辑器文本失败：{type(exc).__name__}: {exc}")
        return ""


def focus_caption_editor(page: Any) -> bool:
    """把光标放进描述编辑器 —— **不点**。

    2026-11-22 P0：`editor.click()` 在抖音上传页上稳定
    `Locator.click: Timeout 30000ms exceeded`（页面持续动效，Playwright 的
    「稳定/可点击」判据永远不满足；同因见 fill_title）。清空描述也用 click，
    于是表单填一半就卡 30s。这里统一改成 JS 直接 focus，不参与可点击性判定。
    """
    try:
        return bool(page.evaluate(
            """() => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed) return false;
              ed.focus();
              return document.activeElement === ed;
            }"""))
    except Exception:  # noqa: BLE001
        return False


def clear_caption_editor(page: Any, log: Optional[logging.Logger] = None,
                         verify: bool = True) -> bool:
    """清空描述编辑器：focus(JS) → 全选(JS Range / Meta+A) → Backspace(原生键) → **回读自证**。

    保留原生按键删除，是为了让 React 受控状态同步（直接改 innerHTML 会
    「回读正常但作品描述为空」，2026-11-15 踩过）。

    2026-11-25（dcs-power-1）：真机取证发现清空**没生效但返回 True** →
    insert_caption 的多策略重试把正文叠着写，回读一度出现 337 / 503 / 671 字
    （正文重复 2~4 遍），最后回读里就多出段落断点/空白，被判 CAPTION_MISMATCH。
    现在清完必须回读到空；三次仍不空就返回 False（由上层 fail-closed，不再静默叠加）。
    """
    lg = log or logging.getLogger(__name__)
    for attempt in range(3):
        if not focus_caption_editor(page):
            lg.warning("清空描述：编辑器 focus 失败（可能还没渲染出来）")
            return False
        try:
            page.evaluate(
                """() => {
                  const ed = document.querySelector('div[contenteditable="true"]');
                  if (!ed) return false;
                  const r = document.createRange();
                  r.selectNodeContents(ed);
                  const sel = window.getSelection();
                  sel.removeAllRanges();
                  sel.addRange(r);
                  return true;
                }"""
            )
            page.keyboard.press("Backspace")
            if attempt >= 1:                       # 第二、三轮补一次 ⌘A，覆盖 Range 选不中的情况
                page.keyboard.press("Meta+a")
                page.keyboard.press("Backspace")
        except Exception as exc:  # noqa: BLE001
            lg.warning(f"清空描述失败：{type(exc).__name__}: {exc}")
            return False
        if not verify:
            return True
        left = ""
        try:
            _raw = page.evaluate(
                """() => {
                  const ed = document.querySelector('div[contenteditable="true"]');
                  if (!ed) return '';
                  const w = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
                  let out = '', n;
                  while ((n = w.nextNode())) out += n.textContent || '';
                  return out;
                }"""
            )
            if not isinstance(_raw, str):      # 桩/异常返回非字符串 → 当作读不到
                return True
            left = _raw
        except Exception:  # noqa: BLE001
            return True                        # 读不到就不纠缠，交给回读判
        if not left.strip().replace("\u200b", ""):
            return True
        lg.warning("清空描述未生效（残留 %d 字），重试 %d/3", len(left.strip()), attempt + 1)
    lg.error("CAPTION_CLEAR_FAILED: 三次仍未清空，拒绝在脏编辑器上继续写（避免正文重复）")
    return False

def insert_caption(page: Any, editor: Any, caption: str,
                   logger: Optional[logging.Logger] = None) -> dict:
    """一次性写入描述，逐级降级；返回 {ok, strategy, detail}。

    策略顺序（**原生事件优先**，DOM 直改兜底）：
      1. `native_paragraphs` —— `insert_text` 写段 + `Enter`×2 造段（原生按键 → React 状态同步）；
      2. `insert_text`       —— 整段 `page.keyboard.insert_text`（单次 Input.insertText）；
      3. `html_div`          —— JS 直接改 innerHTML（**只改 DOM，不改 React 状态**：
         2026-11-15 实测出现过「回读正常、发布作品却是『无作品描述』」，所以只当兜底）。
    """
    log = logger or logging.getLogger(__name__)
    expected = caption.strip()

    # 2026-11-25：清空失败**不再**「继续写」—— 脏编辑器上叠加写入会把正文写 2~4 遍
    # （真机回读到 337/503/671 字），最后被判 CAPTION_MISMATCH。这里 fail-closed。
    try:
        if not clear_caption_editor(page, log):
            return {"ok": False, "strategy": "clear_failed", "actual": "",
                    "verify": {"ok": False, "problems": ["CAPTION_CLEAR_FAILED：清空未生效，拒绝叠加写入"]}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "strategy": "clear_failed", "actual": "",
                "verify": {"ok": False, "problems": [f"清空异常：{type(exc).__name__}: {exc}"]}}

    attempts = []

    # ① 原生按键造段：段间 Enter×2 —— 编辑器自己生成块级节点，React 状态同步
    try:
        if not clear_caption_editor(page, log):
            raise RuntimeError("clear_failed")
        segments = split_paragraphs(expected) or [expected]
        page.keyboard.insert_text(segments[0])
        for seg in segments[1:]:
            page.keyboard.press("Enter")
            page.keyboard.insert_text(seg)
        attempts.append(("native_paragraphs", read_caption(editor)))
    except Exception as exc:  # noqa: BLE001 — 该策略不可用就降级
        log.warning(f"native_paragraphs 策略失败：{type(exc).__name__}: {exc}")

    # ② 整段 insert_text（单次 Input.insertText）
    try:
        if not clear_caption_editor(page, log):
            raise RuntimeError("clear_failed")
        page.keyboard.insert_text(expected)
        attempts.append(("insert_text", read_caption(editor)))
    except Exception as exc:  # noqa: BLE001
        log.warning(f"insert_text 策略失败：{type(exc).__name__}: {exc}")

    # ③ html_div 直改已停用（2026-11-18 真机实测：直接改 innerHTML 不同步 React 模型，
    #    平台随后又渲染一份 ace-line → 正文重复一份，后台读到两遍）。保留函数供手工排障，
    #    这里不再执行，也不再参与成功判定。

    for strategy, actual in attempts:
        verdict = verify_caption(actual, expected, newlines_advisory=True)
        if verdict["ok"]:
            log.info(f"描述写入成功（策略 {strategy}）：换行 {verdict['newlines']}")
            return {"ok": True, "strategy": strategy, "actual": actual, "verify": verdict}
        log.warning(f"策略 {strategy} 回读不合格：{'；'.join(verdict['problems'])}")

    # 兜底：fill
    try:
        editor.fill(expected)
        actual = read_caption(editor)
        verdict = verify_caption(actual, expected, newlines_advisory=True)
        if verdict["ok"]:
            log.info("描述写入成功（策略 fill）")
            return {"ok": True, "strategy": "fill", "actual": actual, "verify": verdict}
        attempts.append(("fill", actual))
    except Exception as exc:  # noqa: BLE001
        log.warning(f"fill 策略失败：{type(exc).__name__}: {exc}")

    actual = attempts[-1][1] if attempts else read_caption(editor)
    verdict = verify_caption(actual, expected)
    return {"ok": False, "strategy": "failed", "actual": actual, "verify": verdict}


def describe(verdict: dict) -> str:
    """一行摘要，给日志/回执用。"""
    if verdict.get("ok"):
        return f"ok 换行={verdict['newlines']} 零宽={verdict['zw']} NBSP={verdict['nbsp']}"
    return "⚠️ 简介排版异常：" + "；".join(verdict.get("problems") or ["未知"])
