#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音发布表单「填 + 自证」单一实现（provider 与 CLI 共用）。

2026-11-15 事故链（两条通道都中招）：
  · 标题被拼进简介：标题框 `作品标题` 从头空着 → 平台上「无作品描述 / 空标题」；
  · 简介用 `innerHTML=''` + `execCommand('insertText')` 直接改 DOM：React state 不更新，
    点发布时正文被整体丢弃 —— 而自检读的是 DOM，所以是**假绿**。
  · 17:57 那次（CLI 通道）作品数 44→45、回读 8 次全 miss，就是上面两条叠加。

本模块只做一件事：**点「发布」之前，必须能读回标题与正文**。
谁调用都要遵守 fail-closed：自证不过 → 不许点发布。
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: 抖音「作品标题」输入框的候选选择器（placeholder 会微调，多给几个兜底）
TITLE_SELECTORS = (
    'input[placeholder*="标题"]',
    'input[placeholder*="作品标题"]',
    'input[placeholder*="填写作品"]',
    'input[placeholder*="流量"]',
    'input[maxlength="30"]',
    'textarea[placeholder*="标题"]',
)

CAPTION_SELECTOR = 'div[contenteditable="true"]'


def _find_title_input(page):
    for sel in TITLE_SELECTORS:
        loc = page.locator(sel).first
        try:
            if loc.count() > 0 and loc.is_visible():
                return loc
        except Exception:  # noqa: BLE001 — 选择器不可用就试下一个
            continue
    return None


def title_value(page) -> str:
    """当前标题框的值（找不到框 / 读不到都返回空串）。"""
    loc = _find_title_input(page)
    if loc is None:
        return ""
    try:
        return (loc.input_value() or "").strip()
    except Exception:  # noqa: BLE001
        return ""


OVERLAY_HINTS = ("章节要点", "封面建议", "画质提示", "发布设置", "智能生成")
OVERLAY_CLOSE_TEXTS = ("关闭", "我知道了", "知道了", "取消", "暂不", "不用了")


def dismiss_blocking_overlays(page, log_obj=None) -> int:
    """关掉上传页上的教程/建议类浮层（幂等，没有就零操作）。

    只点 `.semi-modal-wrap` / `.semi-portal` **内部**、文案在白名单里的按钮，
    不按 Esc（会把正编辑器一起关掉）。返回关掉的层数。
    """
    log = log_obj or logger
    try:
        n = page.evaluate(
            """({hints, closes}) => {
              const seen = new Set();
              let closed = 0;
              const wraps = [...document.querySelectorAll('.semi-modal-wrap,.semi-portal')]
                .filter(e => e.offsetWidth || e.offsetHeight);
              for (const w of wraps) {
                const txt = (w.innerText || '').trim();
                if (!txt || !hints.some(h => txt.includes(h))) continue;
                if (seen.has(w)) continue;
                seen.add(w);
                const btns = [...w.querySelectorAll('button,[role=button],span,div')]
                  .filter(b => (b.offsetWidth || b.offsetHeight)
                            && closes.includes((b.innerText || '').trim()));
                const btn = btns[btns.length - 1];
                if (btn) { btn.click(); closed++; }
              }
              return closed;
            }""",
            {"hints": list(OVERLAY_HINTS), "closes": list(OVERLAY_CLOSE_TEXTS)},
        )
        if n:
            log.info(f"[douyin] 已关闭 {n} 个遮挡浮层")
        return int(n or 0)
    except Exception as exc:  # noqa: BLE001
        log.debug(f"[douyin] 关浮层跳过：{type(exc).__name__}: {exc}")
        return 0


def fill_title(page, title: str, *, attempts: int = 3) -> tuple[bool, str, str]:
    """把标题填进「作品标题」框并回读自证。返回 (ok, landed, err)。

    2026-11-20 P0：连续三轮卡在 `Locator.click: Timeout 30000ms exceeded`。
    真机实证（真机探针，上传后页面）：
      · 输入框存在且可见（`count=2, vis=1`，placeholder「填写作品标题…」）
      · `elementFromPoint(中心)` 命中的就是 INPUT 自己 → **没有被遮挡**
      · 但页面上同时有 3 个可见的 `.semi-modal-wrap/.semi-portal`
      · `click()` 3s/30s 一律超时 —— 这是 Playwright「等待元素稳定/可点击」的判据
        在持续动效的页面上永远不满足，不是选择器错、也不是被盖住
    所以：**不点**，直接 `fill()`（不要求 hit-target），失败再退 JS 原生 setter + input 事件。
    """
    want = (title or "").strip()[:30]
    if not want:
        return False, "", "标题为空"
    loc = _find_title_input(page)
    if loc is None:
        return False, "", "页面上找不到「作品标题」输入框"

    try:
        dismiss_blocking_overlays(page, logger)
    except Exception:  # noqa: BLE001 — 关弹层失败不该阻断填标题
        pass

    landed = ""
    how = ""
    for i in range(attempts):
        # ① 直接 fill（不点、不等可点击；这是绕开 30s 卡点的关键）
        try:
            loc.fill(want, timeout=4000)
            landed = (loc.input_value() or "").strip()
            how = "fill"
        except Exception as exc:  # noqa: BLE001
            logger.info(f"标题 fill 第 {i + 1} 轮不可用（{type(exc).__name__}），改 JS 写入")
            landed = ""
        # ② JS 原生 setter + input 事件（React 受控组件也认）
        if not landed:
            try:
                page.evaluate(
                    """({sel, val}) => {
                      const el = document.querySelector(sel);
                      if (!el) return false;
                      const proto = el.tagName === 'TEXTAREA'
                        ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                      const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                      setter.call(el, val);
                      el.dispatchEvent(new Event('input', {bubbles: true}));
                      el.dispatchEvent(new Event('change', {bubbles: true}));
                      return true;
                    }""",
                    {"sel": TITLE_SELECTORS[0], "val": want},
                )
                time.sleep(0.4)
                landed = (loc.input_value() or "").strip()
                how = "js-setter"
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"标题 JS 写入第 {i + 1} 轮异常: {type(exc).__name__}: {exc}")

        if landed and landed[:10] == want[:10]:
            logger.info(f"标题已落位（第 {i + 1} 轮/{how}）: {landed[:30]!r}")
            return True, landed, ""
        time.sleep(0.6)

    # 失败现场：候选计数 + 是否被遮挡 + 截图，便于下次一眼定位
    dbg = ""
    try:
        info = page.evaluate(
            """(sels) => {
              const out = [];
              for (const s of sels) {
                const els = [...document.querySelectorAll(s)];
                out.push({sel: s, count: els.length,
                          vis: els.filter(e => e.offsetWidth || e.offsetHeight).length});
              }
              const el = document.querySelector('input[placeholder*="标题"]');
              const r = el && el.getBoundingClientRect();
              const top = r ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null;
              return {cands: out, topTag: top ? top.tagName : null,
                      modals: [...document.querySelectorAll('.semi-modal-wrap,.semi-portal')]
                                .filter(e => e.offsetWidth).length};
            }""",
            list(TITLE_SELECTORS),
        )
        d = Path("output/douyin_diag")
        d.mkdir(parents=True, exist_ok=True)
        shot = d / f"title_fill_fail_{int(time.time())}.png"
        try:
            page.screenshot(path=str(shot), timeout=5000)
        except Exception:  # noqa: BLE001
            shot = None
        dbg = f"cands={info.get('cands')} top={info.get('topTag')} modals={info.get('modals')} shot={shot}"
        logger.error(f"TITLE_FILL_FAILED: {dbg}")
    except Exception as exc:  # noqa: BLE001
        logger.error(f"TITLE_FILL_FAILED（现场采集失败 {type(exc).__name__}） landed={landed!r}")

    return False, landed, f"回读不一致 filled={landed[:40]!r}｜{dbg}"


def fill_caption(page, text: str) -> bool:
    """正文写入：委托 `src/utils/douyin_caption.insert_caption`（唯一实现）。

    为什么不自己写：这里的旧实现只比对前 20 个字，抓不到「换行被压平 / 话题前后
    夹零宽字符与 NBSP」这类手机上看得见、前 20 字看不出的毛病（2026-11-15 用户
    截图就是这种）。现在统一走三段式构造 + 一次性写入 + 回读校验（换行数 / 零宽 /
    NBSP / 全文一致），不合格会重试并降级策略。
    """
    from src.utils.douyin_caption import describe, insert_caption

    body = (text or "").strip()
    if not body:
        return False
    editor = page.locator(CAPTION_SELECTOR).first
    if editor.count() == 0:
        ta = page.locator("textarea").first
        if ta.count() == 0:
            return False
        ta.click()
        ta.fill(body)
        return True
    def _dom_ok() -> tuple[bool, dict]:
        d = page.evaluate(
            r"""(exp) => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed) return {ok: false, reason: 'no_editor'};
              const ZW = [0x200b, 0x200c, 0x200d, 0xfeff];
              const stripZW = x => [...String(x || '')].filter(c => !ZW.includes(c.codePointAt(0))).join('');
              const isSpace = c => [0x20, 0x0a, 0x0d, 0x09, 0x00a0, 0x3000].includes(c.codePointAt(0));
              const norm = s => [...stripZW(s)].filter(c => !isSpace(c)).join('');
              const flat = ed.innerText || '';
              // 2026-11-18 事故：`.ace-line` 在现版编辑器里 0 命中 → lines 恒 0 → 判据恒红。
              // 现在按「块级子节点数」判分段（div/p/li 各算一段，退化用 innerText 换行数），
              // wantLines 按任意换行切（String.fromCharCode(10)），与写入侧 split_paragraphs 同一口径。
              const blocks = [...ed.children].filter(e => {
                const t = stripZW(e.innerText || '').trim();
                return t.length > 0 || e.querySelector('br,img,[data-mention]');
              }).length;
              const NL = String.fromCharCode(10);
              const innerLines = flat.split(NL).filter(x => x.trim()).length;
              const lines = Math.max(blocks, blocks === 0 ? innerLines : blocks);
              const wantLines = String(exp).split(NL).filter(x => x.trim()).length;
              const want = norm(exp);
              const gotNorm = norm(flat);
              // 2026-11-23 第三次复发：`lines >= wantLines` 曾与内容一致**同在一个 ok 判据里**，
              // 平台把 `\n\n` 折叠成 `\n`（或直接并段）时块数变少 → 明明内容一字不差却判失败，
              // 只能每次手工把 `\n\n` 改成 `\n` 绕过。排版是平台行为，不能卡发布：
              //   · textOk  = 去空白后内容一致（硬判据）
              //   · layoutOk = 段数是否保持（仅证据，不拦）
              return {ok: gotNorm === want,
                      textOk: gotNorm === want,
                      layoutOk: lines >= wantLines,
                      merged: Math.max(0, wantLines - lines),
                      lines, blocks, innerLines, wantLines,
                      linesSource: blocks ? 'block_children' : 'inner_text',
                      gotLen: gotNorm.length, wantLen: want.length};
            }""",
            body,
        )
        return bool(d.get("ok")), d

    def _clear() -> None:
        """清空描述框（重试前必须清，否则正文会叠加成两遍）。

        2026-11-22：不再 `editor.click()`（上传页上稳定 30s 超时），
        改走 douyin_caption.clear_caption_editor：JS focus + Range 全选 + 原生 Backspace。
        """
        from src.utils.douyin_caption import clear_caption_editor
        if not clear_caption_editor(page, logger):
            logger.warning("清空描述框失败（继续重试）")

    res = insert_caption(page, editor, body, logger=logger)
    ok, dom = _dom_ok()
    if ok and dom.get("merged"):
        # 内容一致、只是平台把空行并掉了 —— 记录证据，不拦发布（2026-11-23 第三次复发）
        logger.info("CAPTION_LAYOUT_MERGED: 段落被平台合并 merged=%s lines=%s wantLines=%s，"
                    "内容一致（内容长度 %s==%s）→ 放行",
                    dom.get("merged"), dom.get("lines"), dom.get("wantLines"),
                    dom.get("gotLen"), dom.get("wantLen"))
    if not ok:
        # insert_caption 的「换行数 ≥2」在 ACE 编辑器里是假红（段落是 .ace-line div，
        # innerText 不含 \n），所以以 DOM 判据为准；真不合格才清空重试一次。
        logger.warning("正文 DOM 校验不合格，清空重试一次：%s", dom)
        _clear()
        res = insert_caption(page, editor, body, logger=logger)
        ok, dom = _dom_ok()
        if ok and dom.get("merged"):
            logger.info("CAPTION_LAYOUT_MERGED（重试后）: merged=%s，内容一致 → 放行",
                        dom.get("merged"))
        if not ok:
            logger.error("CAPTION_TEXT_MISMATCH: gotLen=%s wantLen=%s lines=%s wantLines=%s "
                         "（只有内容不一致才拦；段数差异不拦）",
                         dom.get("gotLen"), dom.get("wantLen"), dom.get("lines"), dom.get("wantLines"))
    logger.info("正文写入 策略=%s 校验=%s", res["strategy"], dom)
    return ok


def fill_topics(page, topics, log_obj=None, expected_body: Optional[str] = None) -> dict:
    """把 `#话题` 变成抖音的**真话题节点**（不是纯文本）。

    2026-11-16 实测：纯文本 `#大模型` 发布后在抖音只是文字；只有在描述框里
    敲 `#关键词` 并从联想面板点选，编辑器才会插入真话题节点：

        <span data-mention="#"><span style="background: rgba(1,118,247,.12)">#大模型</span></span>

    所以这里逐个话题：敲 `#关键词` → 等联想项 → 点匹配项 → 数 `[data-mention="#"]` 增量。
    没有匹配项时如实记录（不假装成功），并补一个空格让后续话题不粘连。

    2026-11-25（glm54-1）：联想项把 `#GLM-5.4` 插成 `#GLM5`，剩下的 `4#G455LLM`
    当纯文本留在正文尾部；旧清理只认「声明 tag 的后缀」，这种碎片全不匹配 → 放行 → 发布被
    CAPTION_MISMATCH 拦。现在两处收紧：
      · 芯片文字与声明不符 **不计数**，并把这个错插的芯片删掉（不再留着当「已落地」）；
      · 传入 expected_body 时用 `enforce_body_text()` 按**正文本身**兜底，多一个字都不许过。

    返回 {"declared": [...], "landed": [...], "ok": bool, "problems": [...]}
    """
    log = log_obj or logger
    want = [str(t).strip().lstrip("#") for t in (topics or []) if str(t).strip()]
    declared, landed, problems = list(want), [], []
    if not want:
        return {"declared": [], "landed": [], "ok": True, "problems": []}

    # 光标移到描述末尾，避免话题插进正文中间
    moved = page.evaluate(
        """() => {
          const ed = document.querySelector('div[contenteditable="true"]');
          if (!ed) return false;
          ed.focus();
          const r = document.createRange();
          r.selectNodeContents(ed); r.collapse(false);
          const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
          return true;
        }"""
    )
    if not moved:
        return {"declared": declared, "landed": [], "ok": False, "problems": ["描述编辑器不存在"]}

    def _count() -> int:
        """话题芯片数（容忍多种结构：data-mention / span.topic / data-type=topic）。"""
        try:
            return int(page.evaluate(
                """() => {
                  const sel = '[data-mention], span.topic, span[data-type="topic"]';
                  const ed = document.querySelector('div[contenteditable="true"]');
                  return (ed || document).querySelectorAll(sel).length;
                }"""))
        except Exception:  # noqa: BLE001 — 数不到就当归零
            return 0

    # 抖音的联想面板只在「新行里重新打 #」时稳定弹出（同一行接着打，面板可能不刷新）
    try:
        page.keyboard.press("Enter")
        page.wait_for_timeout(250)
    except Exception:  # noqa: BLE001 — 按键失败就按原位置继续
        pass

    def _caret_to_end() -> None:
        """把光标放到编辑器内容真正末尾（芯片之后）—— 否则接着打字会覆盖前一个话题。"""
        try:
            page.evaluate(
                """() => {
                  const ed = document.querySelector('div[contenteditable="true"]');
                  if (!ed) return false;
                  ed.focus();
                  const r = document.createRange();
                  r.selectNodeContents(ed);
                  r.collapse(false);
                  const sel = window.getSelection();
                  sel.removeAllRanges();
                  sel.addRange(r);
                  return true;
                }""")
            page.wait_for_timeout(120)
        except Exception:  # noqa: BLE001 — 定位失败就按原位置继续
            pass

    def _drop_typed(tag: str) -> bool:
        """只删掉「刚才敲进去的 #tag 纯文本」，绝不盲按 Backspace（会吃掉真话题芯片）。"""
        try:
            picked = page.evaluate(
                """(kw) => {
                  const ed = document.querySelector('div[contenteditable="true"]');
                  if (!ed) return false;
                  const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
                  let node = null, n;
                  while ((n = walker.nextNode())) {
                    const p = n.parentElement;
                    if (p && p.closest('[data-mention], span.topic, span[data-type="topic"]')) continue;
                    const t = (n.textContent || '').trim();
                    if (t && (t === kw || t.endsWith(kw))) node = n;
                  }
                  if (!node) return false;
                  const txt = node.textContent || '';
                  const idx = txt.lastIndexOf(kw);
                  if (idx < 0) return false;
                  const r = document.createRange();
                  r.setStart(node, idx);
                  r.setEnd(node, idx + kw.length);
                  const sel = window.getSelection();
                  sel.removeAllRanges();
                  sel.addRange(r);
                  return true;
                }""",
                f"#{tag}",
            )
            if not picked:
                return False
            page.keyboard.press("Backspace")
            page.wait_for_timeout(220)
            return True
        except Exception:  # noqa: BLE001
            return False

    tag_cleanups: list = []
    for tag in want:
        got = False
        for attempt in (1, 2):                   # 每个话题最多试两次（面板偶尔不刷新）
            before = _count()
            _caret_to_end()
            page.keyboard.type(f"#{tag}", delay=160)
            clicked = ""
            for _ in range(16):                  # 最多等 ~4.8s 联想面板
                page.wait_for_timeout(300)
                clicked = page.evaluate(
                    """(kw) => {
                      const names = [...document.querySelectorAll('[class*=tag-hash-view-name]')]
                          .filter(e => e.offsetHeight);
                      // 只认**精确匹配**：startswith 会点到 #GLM5 这种半截话题（glm54-1 的残渣来源）
                      const pick = names.find(e => (e.innerText || '').trim() === kw);
                      if (!pick) return '';
                      const item = pick.closest('[class*=tag-hash]').parentElement
                                || pick.closest('[class*=tag-]');
                      (item || pick).click();
                      return (pick.innerText || '').trim();
                    }""",
                    tag,
                )
                if clicked:
                    break
            page.wait_for_timeout(500)
            _now = _count()
            if _now > before:
                # 2026-11-22：芯片文字校验 —— 联想项只吃一部分时会插进
                # 「技观察」（#科技观察 少了「科」）、「歌AI歌AI」这种残片。
                # 只要最后一个 chip 的文字 != 期望 tag，就记 problem 并尝试删掉该 chip。
                chip = ""
                try:
                    chip = str(page.evaluate(
                        """() => {
                          const sel = '[data-mention], span.topic, span[data-type="topic"]';
                          const ed = document.querySelector('div[contenteditable="true"]');
                          const nodes = [...(ed || document).querySelectorAll(sel)];
                          const last = nodes[nodes.length - 1];
                          return last ? (last.innerText || last.textContent || '').trim() : '';
                        }""") or "")
                except Exception:  # noqa: BLE001
                    chip = ""
                _chip_clean = chip.lstrip("#").strip()
                if _chip_clean and _chip_clean != tag:
                    # 平台只吃了半截（#GLM-5.4 → #GLM5），留着它等于把一个错话题发出去，
                    # 而且被裁掉的部分会以纯文本形式留在正文里（4#G455LLM 就这么来的）。
                    log.error(f"[douyin] 话题芯片文字不符：期望 #{tag}，实际 {chip!r} → 撤回该芯片")
                    _chip_removed = _drop_last_chip(page, log)
                    if not _chip_removed and _count_mentions(page) > before:
                        _chip_removed = _undo_to_chip_baseline(page, before, log)
                    problems.append(f"#{tag} 落地芯片被平台改写为 {chip!r}，"
                                    + ("已撤回（话题未生效）" if _chip_removed else "撤回失败（按正文兜底清残渣）"))
                    _drop_typed(tag)
                    if expected_body:
                        _bc = enforce_body_text(page, expected_body, log)
                        tag_cleanups.extend(_bc.get("removed") or [])
                    got = False
                    continue
                landed.append(tag)
                got = True
                log.info(f"[douyin] 话题落地 #{tag}（联想项 {clicked or '?'}，chip={chip!r}，第 {attempt} 次）")
                break
            # 没落地：只退掉刚敲的 #tag 纯文本再重试（不再盲按 Backspace）
            if not _drop_typed(tag):
                log.warning(f"[douyin] #{tag} 未落地且无法安全回退，停止重试")
                break
            page.wait_for_timeout(300)
        if not got:
            # 2026-11-18 18:50 真机（作品 57《英伟达圣诞季送Steam现金》）：残留「#显卡 卡卡」
            # 的正是在这条「联想列表无匹配」路径上 —— 敲进去的 #tag 是纯文本，平台的联想
            # 插入逻辑只吃掉一部分，留下 `卡卡` 这种尾巴，而按 chip 设计的清理判据摸不到。
            # 处置：**无匹配就不写纯文本**（纯文本话题本来也不生效，只会制造残渣）。
            problems.append(f"#{tag} 无匹配联想项，已跳过（不写纯文本，避免尾部残渣）")
            log.warning(f"[douyin] 话题 #{tag} 无匹配联想项，跳过不写（防尾部残渣）")

    # ── R7：清尾部游离文本 ──
    # 有 expected_body 就用「正文锚定」判据（任何形状的多余文字都清）；
    # 没有才退回旧的「声明 tag 后缀」启发式（兼容老调用方）。
    repaired: list = []
    body_check = {"ok": True, "removed": [], "reason": "skipped"}
    if expected_body:
        body_check = enforce_body_text(page, expected_body, log)
        repaired = list(body_check.get("removed") or [])
    else:
        repaired = _repair_tail(page, want, log)

    # ── R8：终态校验 —— 真话题数 == 声明数，且尾部无游离文本 ──
    final_count = _count()
    tail = _editor_tail(page)
    stray = _stray_tail(tail, want)
    # 真话题数不足：平台联想面板没给出该词（如 #Qwen4 无匹配）时属平台能力边界，
    # 记 problem 但不阻断发布；**尾部游离文本才是必须拦的**（用户截图里的 `据隐私`/`wen4`）。
    if final_count < len(declared):
        problems.append(f"真话题节点 {final_count} != 声明 {len(declared)}（按纯文本保留）")
    if stray:
        problems.append(f"描述尾部残留游离文本 {stray!r}")
    if expected_body and not body_check.get("ok"):
        stray = stray or f"正文多出文字（{body_check.get('reason')}）"
        problems.append(f"正文回读与期望正文不一致：{body_check.get('reason')}"
                        f"{'，已清 ' + str(body_check.get('removed')) if body_check.get('removed') else ''}")
        ok = False
    ok = not stray and (body_check.get("ok") if expected_body else True)
    if not ok:
        log.error(f"[douyin] 话题终态不合格：count={final_count}/{len(declared)} tail={tail!r} stray={stray!r}")
    return {"declared": declared, "landed": landed, "ok": ok, "problems": problems,
            "count": final_count, "tail": tail, "tail_repaired": repaired + tag_cleanups,
            "stray": stray, "body_check": body_check}


def _editor_tail(page, n: int = 24) -> str:
    """描述编辑器尾部 n 个字符（**只取纯文本，跳过话题芯片**）。

    2026-11-18 真机教训：早先直接 slice innerText，会把这几个话题芯片的文字
    （`#AI安全`）也算进尾部，于是把正常话题误判成残渣（实测误删 3 个真话题）。
    """
    try:
        return str(page.evaluate(
            """(n) => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed) return '';
              const ZW = [0x200b, 0x200c, 0x200d, 0xfeff];
              const strip = x => [...String(x || '')]
                  .filter(c => !ZW.includes(c.codePointAt(0))).join('');
              const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
              let out = '', node;
              while ((node = walker.nextNode())) {
                const p = node.parentElement;
                if (p && p.closest('[data-mention], span.topic, span[data-type="topic"]')) continue;
                out += strip(node.textContent || '');
              }
              return out.slice(-n);
            }""", n) or "")
    except Exception:  # noqa: BLE001
        return ""


_CHIP_SEL_JS = '[data-mention], span.topic, span[data-type="topic"]'


def _norm_body(text: str) -> str:
    """正文比对口径：去零宽/NBSP/全部空白（与 providers/douyin._content_key 同源思路）。"""
    t = str(text or "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    t = t.replace("\ufeff", "").replace("\xa0", " ").replace("\u3000", " ")
    return re.sub(r"\s+", "", t)


def _body_text(page) -> str:
    """描述编辑器的**纯正文**（跳过话题芯片），原样返回。"""
    try:
        return str(page.evaluate(
            """() => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed) return '';
              const sel = '[data-mention], span.topic, span[data-type="topic"]';
              const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
              let out = '', node;
              while ((node = walker.nextNode())) {
                const p = node.parentElement;
                if (p && p.closest(sel)) continue;
                out += node.textContent || '';
              }
              return out;
            }"""
        ) or "")
    except Exception:  # noqa: BLE001
        return ""


def _select_tail_chars(page, n: int) -> bool:
    """选中纯正文末尾 n 个**原始字符**（跳过芯片），交给原生 Backspace 删。"""
    try:
        return bool(page.evaluate(
            """(n) => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed || n <= 0) return false;
              const sel = '[data-mention], span.topic, span[data-type="topic"]';
              const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
              const chars = [];
              let node;
              while ((node = walker.nextNode())) {
                const p = node.parentElement;
                if (p && p.closest(sel)) continue;
                const t = node.textContent || '';
                for (let i = 0; i < t.length; i++) chars.push([node, i]);
              }
              if (chars.length < n) return false;
              const a = chars[chars.length - n], b = chars[chars.length - 1];
              const r = document.createRange();
              r.setStart(a[0], a[1]);
              r.setEnd(b[0], b[1] + 1);
              const s = window.getSelection();
              s.removeAllRanges();
              s.addRange(r);
              ed.focus();
              return true;
            }""", n))
    except Exception:  # noqa: BLE001
        return False


def _drop_last_chip(page, log) -> bool:
    """删掉最后一个话题芯片（联想项插错字时用；先 Range 选中再原生 Backspace）。"""
    before = _count_mentions(page)
    try:
        picked = page.evaluate(
            """() => {
              const sel = '[data-mention], span.topic, span[data-type="topic"]';
              const ed = document.querySelector('div[contenteditable="true"]');
              const nodes = [...(ed || document).querySelectorAll(sel)];
              if (!nodes.length) return false;
              const last = nodes[nodes.length - 1];
              const r = document.createRange();
              r.selectNode(last);
              const s = window.getSelection();
              s.removeAllRanges();
              s.addRange(r);
              ed.focus();
              return true;
            }"""
        )
        if not picked:
            return False
        page.keyboard.press("Backspace")
        page.wait_for_timeout(200)
    except Exception as exc:  # noqa: BLE001
        log.warning(f"[douyin] 删除错插芯片失败：{type(exc).__name__}: {exc}")
        return False
    after = _count_mentions(page)
    if after >= before:
        log.warning(f"[douyin] 删除错插芯片未生效（{before}→{after}）")
        return False
    return True


def _undo_to_chip_baseline(page, base: int, log, max_steps: int = 3) -> bool:
    """把话题芯片数撤回 baseline（编辑器 undo）。

    2026-11-25 真机：`[data-mention]` 芯片是 ProseMirror 原子节点，**Range 选中 + Backspace/Delete
    五种组合全部无效**（1→1）；但 `⌘Z` 能撤掉。撤一次只把芯片变回文本 `#GLM`，
    撤两次才彻底消失 —— 所以撤完必须再用 `enforce_body_text` 清掉这段残留文本。
    """
    for _ in range(max_steps):
        try:
            if _count_mentions(page) <= base:
                return True
            page.keyboard.press("Meta+z")
            page.wait_for_timeout(420)
        except Exception as exc:  # noqa: BLE001
            log.warning(f"[douyin] undo 撤回芯片失败：{type(exc).__name__}: {exc}")
            return False
    left = _count_mentions(page)
    if left > base:
        log.error(f"[douyin] 芯片撤回未达成（{base}→{left}），后续按正文兜底清残渣")
    return left <= base


def enforce_body_text(page, expected_body: str, log, rounds: int = 3) -> dict:
    """**正文锚定**的残渣清理：芯片之外的文字必须等于期望正文。

    2026-11-25 glm54-1：联想项把 `#GLM-5.4` 插成 `#GLM5`，剩下的 `4#G455LLM`
    作为纯文本留在正文尾部；旧判据 `_stray_tail()` 只认「声明 tag 的后缀」，
    这种碎片一个都不匹配 → 判 ok=True 放行 → 发布时回读 244 vs 237 判死。

    现在的判据不看碎片长什么样，只看**正文本身有没有多东西**：
      1. 归一化（去空白/零宽）后与期望一致 → 通过；
      2. 只是尾部多出 N 个字符 → 选中尾部 N 个原始字符，原生 Backspace 删；
      3. 差异在中间（正文被改/丢字/乱序）→ 不许猜，报 BODY_TEXT_MISMATCH 交上层拦。
    每轮删完都比一次话题芯片数，减少就立刻中止（不许吃芯片）。
    """
    exp_key = _norm_body(expected_body)
    removed = []
    if not exp_key:
        return {"ok": True, "removed": [], "reason": "no_expect"}
    for _ in range(rounds):
        view = _body_text(page)
        view_key = _norm_body(view)
        if view_key == exp_key:
            return {"ok": True, "removed": removed, "reason": ""}
        if not view_key.startswith(exp_key):
            log.error(f"[douyin] 正文已被改写（非尾部残渣），拒绝自动修："
                      f"view={view_key[:40]!r} expect={exp_key[:40]!r}")
            return {"ok": False, "removed": removed, "reason": "BODY_TEXT_MISMATCH"}
        extra = len(view_key) - len(exp_key)
        n_raw, cnt = 0, 0
        for ch in reversed(view):
            n_raw += 1
            if ch not in " \t\n\r\u00a0\u3000\u200b\u200c\u200d\ufeff":
                cnt += 1
            if cnt >= extra:
                break
        before_chips = _count_mentions(page)
        if not _select_tail_chars(page, n_raw):
            log.warning(f"[douyin] 尾部残渣 {n_raw} 字无法选中（可能跨芯片），停止清理")
            return {"ok": False, "removed": removed, "reason": "RESIDUE_NOT_SELECTABLE"}
        try:
            page.keyboard.press("Backspace")
            page.wait_for_timeout(220)
        except Exception as exc:  # noqa: BLE001
            log.warning(f"[douyin] 清尾部残渣失败：{type(exc).__name__}: {exc}")
            return {"ok": False, "removed": removed, "reason": "BACKSPACE_FAILED"}
        after_chips = _count_mentions(page)
        if after_chips < before_chips:
            log.error(f"[douyin] 清残渣误伤芯片（{before_chips}→{after_chips}），中止")
            return {"ok": False, "removed": removed, "reason": "CHIP_DAMAGED"}
        removed.append(view[-n_raw:])
        log.warning(f"[douyin] 清掉正文尾部残渣 {view[-n_raw:]!r}（{n_raw} 字）")
    view_key = _norm_body(_body_text(page))
    ok = view_key == exp_key
    if not ok:
        log.error(f"[douyin] 正文残渣清理 {rounds} 轮未收敛：仍多 {len(view_key) - len(exp_key)} 字")
    return {"ok": ok, "removed": removed, "reason": "" if ok else "RESIDUE_REMAINS"}


def _stray_tail(tail: str, tags) -> str:
    """尾部游离文本判定：末尾（去掉空格）等于某 tag 的后缀（如 数据隐私→据隐私、Qwen4→wen4）。"""
    t = (tail or "").rstrip()
    if not t:
        return ""
    for tag in tags:
        for cut in (1, 2):
            suf = str(tag)[cut:]
            if len(suf) >= 3 and t.endswith(suf):
                return suf
        if t.endswith(str(tag)):          # 整个 tag 都在（含 # 被吃掉的情况）
            return str(tag)
    return ""


def _repair_tail(page, tags, log) -> list:
    """清掉话题尾部游离文本（不改 DOM，用 Range 选中 + 原生 Backspace）。

    2026-11-18 真机教训：早先版本「End + 连续 Backspace」在焦点落在正文而非末尾时
    会把整段正文/话题芯片一起删掉（实测 count 6→0、正文只剩 \u200b）。现在：
      1. 先用 JS 精确选中「尾部游离文本节点」（range.createContextualRange 到该文本）；
      2. 按一次 Backspace（原生事件 → React 状态同步）；
      3. 每次前后比 `[data-mention="#"]` 数量，**一旦减少立即中止**，并把这个情况报上去。
    最多修 3 轮，每轮只删一个游离片段。
    """
    fixed = []
    for _ in range(3):
        tail = _editor_tail(page)
        stray = _stray_tail(tail, tags)
        if not stray:
            break
        before = _count_mentions(page)
        selected = page.evaluate(
            r"""(stray) => {
              const ed = document.querySelector('div[contenteditable="true"]');
              if (!ed) return false;
              const walker = document.createTreeWalker(ed, NodeFilter.SHOW_TEXT);
              let node = null, n;
              while ((n = walker.nextNode())) {
                const ZW = [0x200b, 0x200c, 0x200d, 0xfeff];
                const t = [...String(n.textContent || '')]
                    .filter(c => !ZW.includes(c.codePointAt(0))).join('').trim();
                if (t && t.endsWith(stray)) node = n;
              }
              if (!node) return false;
              const txt = node.textContent || '';
              const idx = txt.lastIndexOf(stray);
              const r = document.createRange();
              r.setStart(node, Math.max(0, idx));
              r.setEnd(node, Math.min(txt.length, idx + stray.length));
              const sel = window.getSelection();
              sel.removeAllRanges();
              sel.addRange(r);
              ed.focus();
              return true;
            }""",
            stray,
        )
        if not selected:
            log.warning(f"[douyin] 尾部游离文本 {stray!r} 无法定位（不是纯文本节点），放弃自动清理")
            break
        try:
            page.keyboard.press("Backspace")   # 删掉选中的游离片段（一次，不连按）
            page.wait_for_timeout(240)
        except Exception as exc:  # noqa: BLE001
            log.warning(f"[douyin] 清理尾部残渣失败：{type(exc).__name__}: {exc}")
            break
        after = _count_mentions(page)
        if after < before:
            log.error(f"[douyin] 清理残渣误伤话题节点（{before}→{after}），中止清理")
            fixed.append(f"{stray}(DAMAGED)")
            break
        fixed.append(stray)
        log.warning(f"[douyin] 清掉话题尾部游离文本 {stray!r}（话题节点 {before}→{after}）")
    return fixed


def _count_mentions(page) -> int:
    try:
        return int(page.evaluate(
            """() => {
                  const sel = '[data-mention], span.topic, span[data-type="topic"]';
                  const ed = document.querySelector('div[contenteditable="true"]');
                  return (ed || document).querySelectorAll(sel).length;
                }"""))
    except Exception:  # noqa: BLE001
        return 0


def count_topics(page) -> int:
    """描述框里当前的真话题节点数（`[data-mention="#"]`）。"""
    try:
        return int(page.evaluate(
            "() => document.querySelectorAll('[data-mention=\"#\"]').length"))
    except Exception:  # noqa: BLE001
        return 0


def caption_text(page) -> str:
    editor = page.locator(CAPTION_SELECTOR).first
    try:
        if editor.count() == 0:
            return ""
        return (editor.inner_text() or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def assert_form_ready(page, title: str, caption: str) -> tuple[bool, dict]:
    """**点发布前最后一道**：读回标题与正文，任一不达标就 fail-closed。

    放在话题、AIGC 勾选、可见性选择**之后**调用 —— 这些操作会触发 React 重渲染，
    早填好的标题可能被清掉，所以必须在最后一刻验。
    """
    want_title = (title or "").strip()[:10]
    want_cap = (caption or "").strip()[:20]

    got_title = title_value(page)
    got_cap = caption_text(page)
    detail = {
        "title_want": (title or "")[:30],
        "title_got": got_title[:30],
        "caption_want": (caption or "")[:20],
        "caption_got": got_cap[:40],
        "title_ok": bool(want_title) and got_title[:10] == want_title,
        "caption_ok": bool(want_cap) and want_cap in got_cap,
    }
    ok = detail["title_ok"] and detail["caption_ok"]

    if not ok:
        # 先尝试就地补填再验一次（一次机会，避免把偶发重渲染当成永久失败）
        if not detail["title_ok"]:
            ok_t, landed, _ = fill_title(page, title)
            detail["title_got"] = landed[:30]
            detail["title_ok"] = ok_t
        if not detail["title_ok"] and want_title:
            logger.error(f"SUBMIT_BLOCKED: 标题读回为空/不符 {detail}")
            return False, detail
        if not detail["caption_ok"]:
            fill_caption(page, caption)
            detail["caption_got"] = caption_text(page)[:40]
            detail["caption_ok"] = want_cap in detail["caption_got"]
        ok = detail["title_ok"] and detail["caption_ok"]

    if not ok:
        logger.error(f"SUBMIT_BLOCKED: 表单自证不通过 {detail}")
    else:
        logger.info(f"表单自证通过: title={detail['title_got']!r} caption_len={len(got_cap)}")
    return ok, detail


# ── 封面（SPEC-20261118 R1~R3）───────────────────────────────────────────────
