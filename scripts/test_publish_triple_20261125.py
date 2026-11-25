#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音发布三处卡点回归（2026-11-25 · 方案 A）。

① 换行比对误判：dcs-power-1（176/176 差换行，平台换行变 ZWSP）+ glm54-1（244 vs 237 真残渣）
② 话题联想失败留残渣：#GLM-5.4 → 芯片被改成 #GLM5，余下 `4#G455LLM` 漏进正文
③ 文案三源不同步：materials body / run manifest.body / draft.video_desc
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/Users/a1/Downloads/workspace/team/project/autocontent-pipeline")

from src.providers.douyin import _caption_matches  # noqa: E402
from src.providers.douyin_form import enforce_body_text, fill_topics  # noqa: E402
from src.utils.desc_sync import sync_desc  # noqa: E402

import logging  # noqa: E402

_LOG = logging.getLogger("test")

PASS, FAIL = [], []


def check(name, cond, got=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'} {name}" + (f" | {got}" if got and not cond else ""))


class FakePage:
    """够用的假页面：body 是纯正文，chips 是话题芯片数。

    · 只有「选中尾部 n 字符」那一类 JS（带 int 参数）才会真正建立选区；
      其余 Range 操作一律忽略 —— 避免 _drop_typed 的 selectNodeContents 把整段删掉。
    · 点击联想项 → chips += 1（模拟插入真话题芯片）。
    """

    def __init__(self, body="", chips=0):
        self.body = body
        self._chips = chips
        self.sel = None
        self._pending_chip_delete = False
        self.keys = []
        self.dropped_chips = 0
        self.panel = []

    def evaluate(self, js, arg=None):
        if "nodes[nodes.length - 1]" in js:              # _drop_last_chip
            if self._chips <= 0:
                return False
            self._pending_chip_delete = True
            return True
        if isinstance(arg, int):                         # _select_tail_chars
            if arg <= 0 or len(self.body) < arg:
                return False
            self.sel = (len(self.body) - arg, len(self.body))
            return True
        if "tag-hash-view-name" in js:                   # 联想面板点击
            if not self.panel:
                return ""
            picked = self.panel.pop(0)
            self._chips += 1
            return picked
        if "tag-hash" in js:
            return ""
        if "querySelectorAll(sel).length" in js:      # _count / _count_mentions
            return self._chips
        if "createTreeWalker" in js:                  # _body_text / _editor_tail
            return self.body
        return True

    @property
    def keyboard(self):
        outer = self

        class KB:
            def press(self, k):
                outer.keys.append(k)
                if k != "Backspace":
                    return
                if outer._pending_chip_delete:
                    outer._pending_chip_delete = False
                    outer._chips -= 1
                    outer.dropped_chips += 1
                    return
                if outer.sel:
                    a, b = outer.sel
                    outer.body = outer.body[:a] + outer.body[b:]
                    outer.sel = None

            def type(self, text, delay=0):
                outer.keys.append(f"type:{text}")

            def insert_text(self, text):
                outer.keys.append(f"text:{text[:8]}")
        return KB()

    def wait_for_timeout(self, ms):
        return None


# ── ① 换行比对：两个真实事故样本 ─────────────────────────────
real_176 = ("国家能源局刚公布的数据：前 10 个月全社会用电量同比增长 3.7%，看着很平稳。\n"
            "拆开看，互联网等数据服务业用电量同比增速超过 40%。\n同一天，国家数据局启动行动计划。")
check("① dcs-power-1：平台换行变 ZWSP（177/0 换行）→ 放行",
      _caption_matches(real_176.replace("\n", "\u200b") + "\u200b", real_176))
check("① dcs-power-1：并段成 0 换行 → 放行", _caption_matches(real_176.replace("\n", ""), real_176))

glm_expected = ("智谱 11 月 23 日发布 GLM-5.4，第一代 Loop Transformer 架构的旗舰。它把 GLM-5 的 28 层"
                "拿回来跑两遍，参数不增加，智能水平却对标 2T 到 3T 参数的模型。\n对照实验：30B 同参数量"
                "只多花约一成算力，数学、科学推理和长上下文提升最明显，思考 token 反而少 10% 到 14%。\n"
                "代价也有：官方承认它容易陷进过长的马拉松式思考。目前 GLM Coding Plan 用户已可用，"
                "API 待安全评估，开源权重计划在加固后放出。")
glm_actual = glm_expected.replace("\n", "") + "4#G455LLM"
check("① glm54-1：尾部残渣 4#G455LLM（244 vs 237）→ 必须拦", not _caption_matches(glm_actual, glm_expected))
check("① glm54-1：残渣清掉后 → 放行", _caption_matches(glm_expected.replace("\n", ""), glm_expected))

# ── ② 正文锚定残渣清理 ──────────────────────────────────────
body = "正文第一段。正文第二段。"
page = FakePage(body=body + "4#G455LLM", chips=2)
res = enforce_body_text(page, body, _LOG)
check("② 任意形状的尾部残渣都能清掉（不再只认声明 tag 后缀）",
      res["ok"] and page.body == body, f"{res} body={page.body!r}")
check("② 清掉的内容有据可查", res["removed"] == ["4#G455LLM"], str(res["removed"]))
check("② 清理过程没动话题芯片", page._chips == 2, str(page._chips))

page = FakePage(body="被改写过的正文。", chips=1)
res = enforce_body_text(page, body, _LOG)
check("② 正文被改写（中间差异）→ 不猜，报 BODY_TEXT_MISMATCH",
      not res["ok"] and res["reason"] == "BODY_TEXT_MISMATCH", str(res))

class NoDeletePage(FakePage):
    """Backspace 按了但删不动（模拟焦点丢失/编辑器吞键）。"""

    @property
    def keyboard(self):
        outer = self

        class KB:
            def press(self, k):
                outer.keys.append(k)          # 只记录，不改 body

            def type(self, text, delay=0):
                outer.keys.append(f"type:{text}")

            def insert_text(self, text):
                outer.keys.append("text")
        return KB()()


page = NoDeletePage(body=body + "尾巴", chips=1)
res = enforce_body_text(page, body, _LOG)
check("② 删不动时 fail-closed（不许假绿）", not res["ok"], str(res))

# fill_topics：芯片文字被平台改写 → 不计数 landed
page = FakePage(body=body, chips=0)
page.panel = ["GLM5"]          # 联想项只给 #GLM5
tp = fill_topics(page, ["GLM-5.4"], expected_body=body)
check("② 芯片文字不符 → 不计 landed", tp["landed"] == [], str(tp["landed"]))
check("② 芯片文字不符 → 删掉错插芯片", page.dropped_chips >= 1, str(page.dropped_chips))
check("② 芯片文字不符 → problems 里写明",
      any("改写" in p for p in tp["problems"]), str(tp["problems"]))

# ── ③ 简介三源对齐 ──────────────────────────────────────────
def _mk(tmp, material_body, manifest_body, draft_desc):
    root = Path(tmp)
    (root / "materials").mkdir(parents=True, exist_ok=True)
    mat = root / "materials" / "m.json"
    mat.write_text(json.dumps({"title": "t", "body": material_body}, ensure_ascii=False), encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({"title": "t", "body": manifest_body}, ensure_ascii=False),
                                       encoding="utf-8")
    (root / "draft_script.json").write_text(json.dumps({"title": "t", "video_desc": draft_desc},
                                                       ensure_ascii=False), encoding="utf-8")
    (root / "material_binding.json").write_text(json.dumps({"source": str(mat)}, ensure_ascii=False),
                                               encoding="utf-8")
    return root


tmp = tempfile.mkdtemp()
run = _mk(tmp, "物料正文。第二段。", "旧 snapshot 正文。", "草稿里的正文。")
res = sync_desc(run)
check("③ 三源不一致 → 以物料为准回填", res["ok"] and res["truth"] == "material.body", str(res))
man = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
draft = json.loads((run / "draft_script.json").read_text(encoding="utf-8"))
check("③ manifest 被回填", man["body"] == "物料正文。第二段。", man["body"])
check("③ draft 被回填且标来源", draft["video_desc"] == "物料正文。第二段。"
      and draft["video_desc_source"] == "material.body", str(draft.get("video_desc_source")))
check("③ 分歧被记录（不再静默覆盖）", len(res["divergences"]) == 2, str(res["divergences"]))
check("③ 证据落盘 desc_sync.json", (run / "desc_sync.json").exists())

res2 = sync_desc(run)
check("③ 幂等：第二次不再改写", res2["ok"] and res2["changed"] == {}, str(res2["changed"]))

tmp2 = tempfile.mkdtemp()
run2 = _mk(tmp2, "", "manifest 正文。", "draft 正文不一样。")
(run2 / "material_binding.json").unlink()
res3 = sync_desc(run2)
check("③ 无物料且 manifest≠draft → fail-closed（不许猜）",
      not res3["ok"] and "CONFLICT" in res3["error"], str(res3.get("error")))

tmp3 = tempfile.mkdtemp()
run3 = _mk(tmp3, "物料正文。\n第二段。", "物料正文。第二段。", "物料正文。\n第二段。")
res4 = sync_desc(run3)
check("③ 仅空白差异 → 按物料原文对齐且不报错",
      res4["ok"] and res4["divergences"] == [] and "manifest" in res4["changed"], str(res4))

# ③-b 物料 intake 后被改过 → 必须按物料原文回填并记「被改过」
import hashlib as _hl

tmp4 = tempfile.mkdtemp()
run4 = _mk(tmp4, "物料正文。", "物料正文。", "物料正文。")
mat4 = Path(tmp4) / "materials" / "m.json"
old_body = "物料正文。"
old_sha = _hl.sha256(old_body.encode("utf-8")).hexdigest()[:16]
(run4 / "material_source.json").write_text(json.dumps({"path": str(mat4), "body_sha256": old_sha,
                                                       "body_len": len(old_body)}, ensure_ascii=False),
                                           encoding="utf-8")
mat4.write_text(json.dumps({"title": "t", "body": "物料正文。改过一段。"}, ensure_ascii=False),
                encoding="utf-8")
res5 = sync_desc(run4)
check("③ 物料 intake 后被改 → 以新物料为准回填",
      res5["ok"] and res5["truth"] == "material.body"
      and json.loads((run4 / "manifest.json").read_text(encoding="utf-8"))["body"] == "物料正文。改过一段。",
      str(res5))
check("③ 物料被改这件事必须被记下来（不再静默）",
      any("被修改" in d for d in res5["divergences"]), str(res5["divergences"]))

print(f"\nPASS {len(PASS)} 项" + (f"｜FAIL {len(FAIL)}: {FAIL}" if FAIL else "｜0 项失败"))
sys.exit(1 if FAIL else 0)
