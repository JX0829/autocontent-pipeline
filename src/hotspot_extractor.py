import sys
import json
import logging
import math
import sqlite3
import re
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")
sys.path.insert(0, str(PROJECT_ROOT))

from src.llm.client import LLMClient, LLMError
from src.schemas import DraftScriptPayload
from src.utils.normalize import normalize_entity_key

logger = logging.getLogger("HotspotExtractor")

SYSTEM_PROMPT = """你是一名资深科技短视频架构师与极客爆款创作者。
你的任务是将用户提供的最新科技热点新闻列表进行评估，严格挑选出【最具爆点、最能引发极客与开发者群体讨论/收藏、最具备生产力冲击】的最新科技热点，并转化为符合渲染标准的 DraftScriptPayload JSON。

【爆款选题评估法则（v1.0.1 核心准则）】：
1. 优先打高分：
   - 行业巨头撕扯与生态掀桌（如 OpenAI、Anthropic、JetBrains、微软的降维打击事件）。
   - 昂贵商业软件的“免费全本地平替”（如 Cursor、ElevenLabs、Midjourney 的开源自建方案）。
   - 价格/成本暴跌与性能颠覆（如降价75%、单卡跑大模型、算力/推理提速翻倍）。
   - 程序员阵营话题（如编程语言更迭、生态替代）。
2. 坚决降权与改写：
   - 纯学术预印本/数学证明/云服务B端合规基建/抽象协议直接过滤。
   - 若遇到硬核模型或技术，文案严禁书面学术化堆砌（杜绝'投机采样'、'级联Block'、'企业级治理'），必须翻译为受众直接收益（如'老显卡狂喜'、'普通电脑断网秒跑'、'告别万元账单'）。
3. 动态视觉模板适配（拒绝千篇一律）：
   - 生产力工具/Web应用/IDE：推荐 template_id='notion_craft' 或 'minimal_editorial'
   - 底层大模型/终端代码/黑客工具：推荐 template_id='linear_obsidian' 或 'geek_terminal_v3'
   - 突破性行业重磅新闻：推荐 template_id='retro_terminal' 或 'cyber_blueprint'
4. 结尾探讨引导（严禁外部链接与导流）：
   - 严禁出现完整URL、域名、'暗号'、'私信'、'主页置顶'或'在GitHub搜索'等诱导去站外搜索的词汇。
   - 尾镜一律收敛为开放式技术探讨与生动比喻（例如杯型划分、性价比对比），激发评论区自发讨论。

生成的 DraftScriptPayload 必须遵循以下规范：
1. theme: 必须是 "tech-github" 或 "ai-product" 或 "breaking-news"
2. entity_key: 唯一事件或项目标识，如 github:owner/repo 或 news:event-slug（**严禁在结尾拼接任何时间戳/序号/随机串**——同一事件必须永远得到同一个 key，重复即视为重复选题）
3. title: 抖音吸引眼球的极客标题（严禁超过20字！黄金区间为14~20字，中英字符总数必须<=20字，确保抖音视频发布接口及双列瀑布流无截断展示）
4. cover_main_text: 封面正中央超大主标题（简短有力，8~12字，九宫格不裁切）
5. cover_sub_text: 封面副标题标签（如 "开源全球首发" / "突破性进展"，6~14字）
6. hook_narration: 黄金前3秒抓人吸睛口播（严禁超过30字！必须极其简练抓人，不超过30字）
7. fact_summary_150: 供评论区智能防护沙箱使用的客观核心事实摘要（不超过150字）
7.1 video_desc: **发布用简介**（100~170字，必填）。要求：
   - 写给人读的自然口语化书面语，像给朋友介绍这件事，不要罗列要点、不要 ①②③
   - 严禁出现斜杠命令（如 /tdd、/grill-me、/diagnosing-bugs）、文件名（如 CONTEXT.md）、代码符号、emoji
   - 不要标题党，不要话题标签，不要「本视频」「点击」「链接」等话术，结尾不要引导语
   - 三个平台（B站/抖音/视频号）共用这一段，必须脱离上下文也能读懂
8. resource_keyword: 选题英文标识或项目简称（从输入项目中提取英文标识，如 t3code, browser 等，用于任务标识与目录命名，不超过10字）
9. scenes: 严格包含 3 到 4 个分镜场景（每个分镜包含 scene_index, segment_narration, visual_type, highlight_text, sfx_cue）：
   - scene_index: 0, 1, 2, 3
   - segment_narration: 该分镜的中文旁白（自然流畅，单句不要过长）
   - visual_type: 必须是 "terminal_code"（终端代码打字机）、"ui_card"（特性卡片）、"stat_chart"（指标数据卡片）、"media_showcase"（媒体展示）之一
   - code_snippet: 当 visual_type 为 terminal_code 时提供真实的代码/命令行调用（其余类型设为 null）。必须严格遵守外部导流防护规则与合规底线：
     * 【绝对红线·严禁外部链接与导流】：代码片段、终端命令、分镜旁白（segment_narration）、口播（hook_narration）及所有文字中【严禁出现任何完整 URL、域名或外链】（如包含 http://, https://, github.com 等完整链接）。抖音 OCR 会检测视频画面中的外链导致严重限流！展示克隆或安装命令时，只能写项目名、包名或搜索关键词，例如必须写 `pip install deepinfer` 或 `gh repo clone deepseek-ai/DeepInfer`（不带 https://github.com），或者直接写 `cd deepinfer && pip install -e .`。
     * 【禁止导流暗号话术·最高风控红线】：旁白、分镜台词（segment_narration）、口播（hook_narration）及文案中【严禁使用“暗号”、“私信”、“主页置顶”、“粉丝群”、“求源码/领取完整论文”等任何导流诱导互动词汇】（平台会直接判定违规限流/封禁！）。视频最后一个分镜（结尾）以及文案末尾统一且只能使用去AI化的纯净结尾，如：“欢迎在评论区交流讨论～”或“欢迎在评论区分享你的看法～”，一律禁止任何站外或私信引流诱导！
     * 【敏感拦截词过滤】：严禁在代码或台词中出现任何敏感拦截词汇或变体，包括：'api_key'、'apikey'、'sk-'、'token'、'password'、'prompt injection'、'prompt注入'、'越狱'、'jailbreak'、'system prompt'、'系统提示' 等（哪怕在注释或模拟输出中也会100%触发本地DFA安全检查报错中断！），展示客户端初始化必须写 `client = OpenAI()`，安全检测可使用“恶意指令”、“指令投毒”、“安全漏洞”代替！
   - stat_items: 当 visual_type 为 ui_card 或 stat_chart 时提供 2~3 个结构化指标 [{"label": "...", "value": "..."}]（其余类型设为 null）
   - highlight_text: 分镜顶部醒目的短标题徽章（不超过16字）
   - creator_take: 二次创作——**往外扩，不是复述原文**（25~50字，口语，不要刻板）。四种手法任选，每镜至少用一种：
       · 类比同类：拉到同类产品或同代技术上比（例：这版量化如果省一半显存，那和上次那个 4bit 版比谁更划算）
       · 量化换算：把抽象数字换成能感知的等价物（例：四万字大概一份合同塞得下、一份财报塞不下）
       · 猜测动因：可以大胆猜原因，但必须用「我猜/可能/是不是」这类假设口气，列 2~3 种可能，不许当成事实讲
       · 抛出问题：把争议点变成问题丢给评论区（例：你觉得是算力不够，还是策略收紧？）
       硬约束：
       · 不许照抄 segment_narration、不许只写「值得关注」「意义重大」这类空话
       · 与新闻原文的用词重合度要低（换自己的说法）
       · 禁绝对化（最/第一/唯一/绝对/百分百）、禁编造具体内幕与未经证实的数字、禁煽动（震惊/炸了/封杀/内幕）、禁站外引导
   - sfx_cue: 关键帧音效，必须是 "typing" / "whoosh" / "ding" / "glitch" 之一
10. tags: 4~6 个精准科技话题标签列表
11. target_account_type: "tech"

<<BANNED_WORDS_BLOCK>>

图中名词保真（2026-11-23 用户口径）：
- 物料里出现的英文模型名/工具名/公司名（如 Inkling、MiniMax、vLLM、Claude、LoRA）
  必须**至少有一个出现在分镜旁白（segment_narration）里**，不许全部换成「这个模型」「该工具」。
  观众要靠这个名字判断你在讲什么东西。

你必须只输出纯 JSON 字符串，严禁包含任何 Markdown 格式标记（如 ```json ）。"""


def _inject_banned_block(prompt: str) -> str:
    """把违禁词清单注入 system prompt（与发布前门禁共用同一份词表）。"""
    try:
        from src.utils.banned_words import prompt_block
        return prompt.replace("<<BANNED_WORDS_BLOCK>>", prompt_block())
    except Exception:                      # 词表不可用时不让 prompt 构造失败
        return prompt.replace("<<BANNED_WORDS_BLOCK>>", "")


SYSTEM_PROMPT = _inject_banned_block(SYSTEM_PROMPT)


# ---------------------------------------------------------------- 课文故事（textbook_story）
# F-2026-11-12-TEXTBOOK-STORY §11.3 的 4 个工程缺口在这里补前两项的第 2/3 条：
#   · 缺口 1「时长不可控」→ 把 target_duration_sec 写进 prompt，并按旁白字数反推镜数
#   · 缺口 2「分镜数远低于上限」→ 显式要求「镜数 = 目标时长 / 8~10 秒」
# 科技链路的 SYSTEM_PROMPT 与 pick_and_convert_hotspot 主路径**一行不改**。

TEXTBOOK_CONTENT_TYPE = "textbook_story"
SEC_PER_SCENE_MIN = 8
SEC_PER_SCENE_MAX = 10
SEC_PER_SCENE_TARGET = 9          # 镜数取 8~10 的中点，留出上下浮动
TTS_CHARS_PER_SEC = 4.5           # 与 scripts/hooks/expand_narration.py 同一口径
# 古风五类（M2）：与科技风四类并列，课文片里禁止出现 terminal_code/stat_chart/ui_card
TEXTBOOK_VISUAL_TYPES = ("ink_title", "vertical_poem", "ancient_map", "archive_card", "scroll_transition")

TEXTBOOK_SYSTEM_PROMPT = """你是一名小学语文「课文背后的故事」短视频编剧，同时是史实校验员。
你的任务：把用户给出的古诗课文物料，扩写为符合渲染标准的 DraftScriptPayload JSON —— 一条 90~150 秒的叙事短片分镜。

【六段结构（必须完整，顺序不可换）】
1 钩子：一句话把人钉住（反常、悬念或一个具体画面）
2 原诗：报出诗题与作者，朗读原诗，再用一句白话点出它在说什么
3 作者：作者是谁、写这首诗时处在什么处境
4 时代：这首诗背后的时代与事件，以及它为什么对这个作者这么重
5 回扣：把诗里的关键句子重新咬一遍，解释它凭什么这么重
6 落点：一句干净的话收尾 —— 不喊口号、不总结知识点、不导流

【铁律】
A. 只能使用 <facts> 中给出的事实（年份/官职/事件/评价）。facts 之外的时代、人物、事件一律不得出现；
   物料 <script>/<body> 里的表述可以直接沿用，但不得据此新增 facts 未覆盖的史实。
B. 有争议处一律写「一般认为」「据记载」，不得写成定论。
C. 分镜数 = 目标时长 ÷ 8~10 秒/镜：本次目标 {target} 秒 → {lo}~{hi} 镜，**必须落在该区间内**（建议 {mid} 镜）。
   一镜一句旁白，单镜旁白 {chars_lo}~{chars_hi} 字。
D. 全片旁白总字数必须在 {total_lo}~{total_hi} 字之间（TTS 4.5 字/秒 × 目标时长）。
   少了撑不满时长，多了念不完——这是硬约束，不是建议。
E. visual_type 只能取以下 5 类古风视觉，**禁止 terminal_code / ui_card / stat_chart 等科技风视觉**
   （古诗配代码终端、数据图表属于事故，渲染层会直接拒绝）：
   · ink_title          片头/章节标题（竖排书法大字，highlight_text 写标题本身）
   · vertical_poem      原诗竖排全文（凡是出现诗句的镜头必须用这一类）
   · ancient_map        时代、地理、行军/流亡路线（写意地图，不是数据图表）
   · archive_card       作者生平、史料引用、可核查事实卡（highlight_text 写卡片标题）
   · scroll_transition  段落之间的转场（结构切换处用，全片 1~2 镜足够）
F. 严禁任何导流话术（暗号/私信/主页置顶/粉丝群/领取资料/求源码）与任何网址域名。
G. 最后一镜必须是「落点」，禁止写成「欢迎在评论区交流讨论」这类科技号套话。

【输出字段规范】
theme: "textbook-story"
content_type: "textbook_story"
entity_key: "textbook:<英文短标识>"（同一篇课文永远同一个 key，严禁拼接时间戳）
title: ≤20 字，家长/小学生视角的钩子标题
cover_main_text: 8~12 字；cover_sub_text: 6~14 字
hook_narration: ≤50 字，前 3 秒口播（与第 1 镜旁白一致）
fact_summary_150: ≤150 字，客观事实摘要（供评论防护沙箱）
video_desc: 100~170 字发布简介，自然口语，不带话题标签、链接与「本视频」话术
resource_keyword: 英文短标识（≤10 字，如 shier）
template_id: "auto"
scenes: [{scene_index, segment_narration, visual_type, highlight_text(≤16字), sfx_cue("whoosh"|"ding"|"none"), code_snippet: null, media_asset_url: null, stat_items: null}]
tags: 4~6 个标签
target_account_type: "edu"

只输出纯 JSON 字符串，严禁包含 Markdown 代码块标记（如 ```json ）。"""


def is_textbook_story(material: dict | None) -> bool:
    """物料是否课文故事品类（缺省 content_type 即科技速报）。"""
    if not isinstance(material, dict):
        return False
    return str(material.get("content_type") or "").strip() == TEXTBOOK_CONTENT_TYPE


def textbook_scene_budget(target_sec: int) -> tuple[int, int, int]:
    """按「镜数 = 目标时长 / 8~10 秒」算分镜预算，返回 (下限, 建议值, 上限)。

    90s → (9, 10, 11)；120s → (12, 13, 15)；150s → (15, 17, 18)
    """
    target_sec = max(1, int(target_sec))
    lo = max(1, math.ceil(target_sec / SEC_PER_SCENE_MAX))
    hi = max(lo, math.floor(target_sec / SEC_PER_SCENE_MIN))
    mid = min(hi, max(lo, round(target_sec / SEC_PER_SCENE_TARGET)))
    return lo, mid, hi


def _material_textbook_block(material: dict) -> str:
    """把课文物料（textbook / facts / script）打包成提示块。

    `Manifest.to_prompt_block()` 只认 title/body/source_url，课文物料的关键
    约束在 textbook/facts/script 里，必须原样喂给模型，否则它会自由发挥史实。
    """
    tb = material.get("textbook") if isinstance(material.get("textbook"), dict) else {}
    lines = ["<material>", f"<title>{material.get('title') or ''}</title>"]
    if tb:
        lines.append("<textbook>")
        for key in ("poem_title", "dynasty", "author", "grade", "volume", "edition", "full_text"):
            if tb.get(key):
                lines.append(f"  <{key}>{tb[key]}</{key}>")
        lines.append("</textbook>")

    facts = material.get("facts") if isinstance(material.get("facts"), list) else []
    if facts:
        lines.append("<facts>")
        for i, fact in enumerate(facts, 1):
            if not isinstance(fact, dict):
                continue
            lines.append(f"  {i}. {fact.get('claim') or ''}（出处：{fact.get('source') or ''}）")
        lines.append("</facts>")

    script = material.get("script")
    if isinstance(script, dict) and script:
        lines.append("<script_六段>")
        for stage in ("hook", "poem", "author", "era", "echo", "landing"):
            seg = script.get(stage)
            if isinstance(seg, dict) and seg.get("narration"):
                lines.append(f"  <{stage} sec=\"{seg.get('sec') or '?'}\">{seg['narration']}</{stage}>")
        lines.append("</script_六段>")

    if material.get("body"):
        lines.append(f"<body>\n{material['body']}\n</body>")
    if material.get("source_url"):
        lines.append(f"<source_url>{material['source_url']}</source_url>")
    lines.append("</material>")
    return "\n".join(lines)


def build_textbook_prompt(material: dict) -> tuple[str, str]:
    """课文故事的 (system, user) 提示词。target_duration_sec 在这里注入。"""
    from src.pipeline.manifest import target_duration_sec

    target = target_duration_sec(material)
    lo, mid, hi = textbook_scene_budget(target)
    chars_lo = int(SEC_PER_SCENE_MIN * TTS_CHARS_PER_SEC)
    chars_hi = int(SEC_PER_SCENE_MAX * TTS_CHARS_PER_SEC)
    total_lo = lo * chars_lo
    total_hi = hi * chars_hi

    system = TEXTBOOK_SYSTEM_PROMPT
    # 不用 str.format：提示词里含 JSON 字段示例的 `{...}`，会被当成占位符
    for token, value in {
        "target": target, "lo": lo, "mid": mid, "hi": hi,
        "chars_lo": chars_lo, "chars_hi": chars_hi,
        "total_lo": total_lo, "total_hi": total_hi,
    }.items():
        system = system.replace("{" + token + "}", str(value))

    spaces = {k: material.get(k) for k in ("title", "textbook", "facts", "script", "body", "source_url")}
    user = (
        _material_textbook_block({k: v for k, v in spaces.items() if v is not None})
        + f"\n\n【本次预算（硬约束）】target_duration_sec={target} 秒；"
          f"分镜 {lo}~{hi} 镜（建议 {mid} 镜）；单镜旁白 {chars_lo}~{chars_hi} 字；"
          f"全片旁白 {total_lo}~{total_hi} 字。\n"
          f"请按六段结构把上述物料切成 {mid} 镜左右，逐镜写旁白，严格只输出 DraftScriptPayload JSON。"
    )
    return system, user


def _generate_textbook_draft(material: dict, task_id: str | None = None) -> dict:
    """课文故事分镜生成：prompt 注入目标时长 + 镜数预算，并对镜数/字数做硬校验。

    与科技主路径分开实现（不动 pick_and_convert_hotspot 的既有逻辑），
    失败一律上抛 —— 宁可 BLOCKED，也不产出 29 秒的注水片。
    """
    from pydantic import ValidationError

    from src.pipeline.manifest import target_duration_sec

    llm = LLMClient("llm.main")
    target = target_duration_sec(material)
    lo, mid, hi = textbook_scene_budget(target)
    chars_lo = int(SEC_PER_SCENE_MIN * TTS_CHARS_PER_SEC)
    chars_hi = int(SEC_PER_SCENE_MAX * TTS_CHARS_PER_SEC)
    total_lo, total_hi = lo * chars_lo, hi * chars_hi

    system_prompt, user_prompt = build_textbook_prompt(material)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    max_retries = 3
    last_err = ""
    for attempt in range(max_retries):
        try:
            data = llm.complete_json(
                messages,
                temperature=0.3 + (attempt * 0.15),
                task=f"textbook_story_attempt{attempt + 1}",
            )
        except (LLMError, json.JSONDecodeError) as exc:
            last_err = f"LLM 输出不可用: {exc}"
            logger.error(f"[Textbook {attempt + 1}/{max_retries}] {last_err}")
            if attempt < max_retries - 1:
                messages.append({"role": "user", "content": "上一次输出不合法，请重新输出完整合法的 JSON。"})
                continue
            raise ValueError(f"课文故事分镜连续 {max_retries} 次生成失败：{last_err}") from exc

        if not isinstance(data, dict):
            last_err = f"LLM 返回的不是 JSON object（{type(data).__name__}）"
            logger.error(f"[Textbook {attempt + 1}/{max_retries}] {last_err}")
            if attempt < max_retries - 1:
                messages.append({"role": "user", "content": "必须输出单个 JSON object，请重写。"})
                continue
            raise ValueError(f"课文故事分镜连续 {max_retries} 次生成失败：{last_err}")

        # 品类字段由代码钉死：模型漏写/写错都会让下游分流失效
        data["content_type"] = TEXTBOOK_CONTENT_TYPE
        data["theme"] = "textbook-story"
        data["target_account_type"] = str(material.get("target_account_type") or "edu")

        scenes = data.get("scenes")
        n = len(scenes) if isinstance(scenes, list) else 0
        chars = sum(len(str(s.get("segment_narration") or "")) for s in scenes or [] if isinstance(s, dict))

        problems: list[str] = []
        payload: DraftScriptPayload | None = None
        if not lo <= n <= hi:
            problems.append(f"分镜 {n} 镜，不在 {lo}~{hi} 镜区间（目标 {target} 秒 ÷ 8~10 秒/镜）")
        if not total_lo <= chars <= total_hi:
            problems.append(f"旁白总字数 {chars}，不在 {total_lo}~{total_hi} 字区间（4.5 字/秒 × {target} 秒）")

        if not problems:
            try:
                payload = DraftScriptPayload(**data)
            except ValidationError as exc:
                problems.append("字段不合 DraftScriptPayload 契约: " + "; ".join(
                    f"{'.'.join(str(x) for x in e['loc'])} {e['msg']}" for e in exc.errors()[:5]))

        if problems:
            last_err = "；".join(problems)
            logger.warning(f"[Textbook {attempt + 1}/{max_retries}] 分镜不达标：{last_err}")
            if attempt < max_retries - 1:
                messages.append({"role": "assistant", "content": json.dumps(data, ensure_ascii=False)})
                messages.append({
                    "role": "user",
                    "content": (
                        f"上一版不符合硬约束：{last_err}。请按预算重写完整 JSON："
                        f"分镜必须 {lo}~{hi} 镜（建议 {mid} 镜），"
                        f"单镜旁白 {chars_lo}~{chars_hi} 字，全片旁白 {total_lo}~{total_hi} 字，"
                        f"结构保持六段（钩子→原诗→作者→时代→回扣→落点）。"
                    ),
                })
                continue
            raise ValueError(f"课文故事分镜连续 {max_retries} 次不达标：{last_err}")

        assert payload is not None   # problems 为空 ⇒ 已通过 DraftScriptPayload 校验
        result = payload.model_dump()
        tb = material.get("textbook") if isinstance(material.get("textbook"), dict) else {}
        if not str(result.get("entity_key") or "").strip():
            result["entity_key"] = f"textbook:{tb.get('poem_title') or result.get('resource_keyword') or 'untitled'}"
        result["entity_key"] = normalize_entity_key(result["entity_key"])

        if task_id:
            result["task_id"] = task_id
        else:
            date_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = str(result.get("resource_keyword") or "textbook").lower()
            result["task_id"] = f"textbook_{slug}_{date_str}"
        logger.info(f"[Textbook] 生成 {len(result['scenes'])} 镜 / {chars} 字旁白（目标 {target} 秒）")
        return result

    raise ValueError(f"课文故事分镜连续 {max_retries} 次不达标：{last_err}")


def get_recent_pipeline_topics(limit: int = 50, exclude_task_id: str | None = None) -> list:
    """从本地数据库获取最近**真正出过片**的主题（排他黑名单）。

    exclude_task_id: 排除当前正在处理的 task_id。
    intake 会先把物料标题写入 content_tasks(entity_key)，若不排除，
    当前选题会被自己拉进「排他黑名单」，模型据此判重复而拒答。

    缺陷③（2026-11-12）：「黄仁勋辞任」连续失败重试时，失败 run 的 intake 占位行
    留在 `content_tasks` 里（status='intake'、无 draft），而它的 run 早已被清理，
    于是黑名单把**当前要重做的选题**判成重复 —— dedupe 自锁，换 run-id 也没用。
    现在只把「有 DONE run 的」或「已经进入发布流程的」行算作已制作过：
      · status 属于占位/失败态，且同 task_id 没有 status='DONE' 的 run → 不算
      · 其余（DISPATCHED/DONE/历史老数据）一律保留，宁可多排他，不可放过重复
    """
    db_path = PROJECT_ROOT / "data" / "pipeline_state.db"
    if not db_path.exists():
        return []
    try:
        conn = sqlite3.connect(db_path)
        c = conn.cursor()
        c.execute(
            "SELECT ct.task_id, ct.entity_key, ct.theme, ct.draft_script_json, ct.created_at "
            "FROM content_tasks ct "
            "WHERE (? IS NULL OR ct.task_id != ?) "
            "  AND NOT ("
            "      lower(coalesce(ct.status,'')) IN ('intake','blocked','failed','aborted','abandoned') "
            "      AND NOT EXISTS (SELECT 1 FROM pipeline_runs r "
            "                      WHERE r.task_id = ct.task_id AND r.status = 'DONE')"
            "  ) "
            "ORDER BY ct.created_at DESC LIMIT ?",
            (exclude_task_id, exclude_task_id, limit))
        rows = c.fetchall()
        topics = []
        for tid, ek, theme, dj, cat in rows:
            title = str(theme or "")       # theme 列存的就是标题（persist_task 写入）
            slug = ""
            if dj:
                try:
                    d = json.loads(dj)
                    title = d.get("title") or title
                    slug = d.get("resource_keyword", "")
                except Exception:
                    pass
            topics.append({"task_id": tid, "entity_key": ek or "", "title": title, "slug": slug or ""})
        return topics
    except Exception as e:
        logger.warning(f"Failed to read pipeline db: {e}")
        return []

def check_topic_duplicate(candidate: dict, recent_topics: list) -> tuple:
    """代码级严格硬去重判断"""
    cand_title = (candidate.get("title") or "").lower()
    cand_slug = (candidate.get("resource_keyword") or "").lower()
    cand_key = normalize_entity_key(candidate.get("entity_key") or "").lower()   # T3.1
    cand_norm_title = "".join(c for c in cand_title if c.isalnum() or '\u4e00' <= c <= '\u9fff')

    for rec in recent_topics:
        rec_title = (rec.get("title") or "").lower()
        rec_slug = (rec.get("slug") or "").lower()
        rec_key = normalize_entity_key(rec.get("entity_key") or "").lower()       # T3.1
        rec_norm_title = "".join(c for c in rec_title if c.isalnum() or '\u4e00' <= c <= '\u9fff')

        # 1. 关键词 slug 精准比对
        if cand_slug and rec_slug and cand_slug == rec_slug and len(cand_slug) >= 3:
            return True, f"选题 slug '{cand_slug}' 与已有任务 ({rec.get('task_id')}) 重复"

        # 2. entity_key 比对
        if cand_key and rec_key and cand_key == rec_key:
            return True, f"事件标识 entity_key '{cand_key}' 重复"

        # 3. 核心科技实体名称硬比对
        for keyword in ["hbm4", "hbm", "genie", "thinkrail", "ginux", "openbot", "hallmark", "deeptutor", "cindy", "survival llm", "deepinfer", "kimik3", "pydantic"]:
            if keyword in cand_title and keyword in rec_title:
                return True, f"核心实体 '{keyword}' 近期已制作过短视频 ({rec_title})"
            if keyword in cand_slug and keyword in rec_slug:
                return True, f"核心实体 slug '{keyword}' 近期已制作过短视频"

        # 4. 标题子串高度重叠
        if cand_norm_title and rec_norm_title:
            if cand_norm_title in rec_norm_title or rec_norm_title in cand_norm_title:
                return True, f"标题与已有视频高度重叠 ({rec_title})"

    return False, ""

def pick_and_convert_hotspot(news_text: str = "", task_id: str = None,
                             material: dict | None = None) -> dict:
    """科技热点 → 分镜；课文故事物料走 textbook 分支（F-2026-11-12）。

    `material` 可选：带 `content_type=textbook_story` 时走课文分支，
    其余（含缺省）完全走原有科技链路，行为不变。
    """
    if is_textbook_story(material):
        assert isinstance(material, dict)   # is_textbook_story 已保证
        return _generate_textbook_draft(material, task_id=task_id)

    # T1.5：模型/预算/JSON 模式/超时全部来自 pipeline.yaml 的 llm.main 槽位。
    # 原实现把 base_url/model 默认值写死（已是失效模型），缺 .env 键即静默打错目标。
    llm = LLMClient("llm.main")

    # 1. 查询近期已制作的排他黑名单
    recent_topics = get_recent_pipeline_topics(limit=30, exclude_task_id=task_id)
    exclude_items = []
    for rt in recent_topics:
        t_desc = rt.get("title") or rt.get("slug") or rt.get("entity_key")
        if t_desc:
            exclude_items.append(t_desc)

    exclude_prompt = ""
    if exclude_items:
        unique_excludes = list(dict.fromkeys(exclude_items))[:20]
        exclude_prompt = "\n\n【🚨 选题排他黑名单（以下主题在近期已制作过短视频，严禁再次挑选重复话题！必须挑选列表中全新的增量热点）：】\n" + "\n".join([f"- {t}" for t in unique_excludes])

    prompt = f"以下是本次全网监控提炼出的最新热点资讯列表：\n\n{news_text}{exclude_prompt}\n\n【🚨 核心指令】：请严格从上方提供的资讯列表中提取出对应的项目或事件，提炼并生成标准的 DraftScriptPayload JSON（必须 100% 忠实于上方输入内容，绝对严禁脱离输入文本自行挑选或编造不在文本里的其它技术！）。"

    logger.info("Calling LLM to pick top tech hotspot and generate script payload...")
    
    max_retries = 3
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt}
    ]

    for attempt in range(max_retries):
        try:
            data = llm.complete_json(
                messages,
                temperature=0.3 + (attempt * 0.2),
                task=f"script_expand_attempt{attempt + 1}",
            )
        except (LLMError, json.JSONDecodeError) as exc:
            # 截断/空返回/JSON 非法一律可见：重试到上限后上抛，不做兜底
            logger.error(f"[Attempt {attempt+1}] LLM 输出不可用: {exc}")
            if attempt < max_retries - 1:
                messages.append({"role": "user", "content": "上一次输出不合法，请重新输出完整合法的 JSON。"})
                continue
            raise

        raw_json = json.dumps(data, ensure_ascii=False)

        # 模型可能返回状态信封（skipped/rejected/no_eligible_topic），不是合法分镜
        if isinstance(data, dict) and data.get("status") and not data.get("theme"):
            reason = str(data.get("reason") or data.get("message") or data.get("status"))
            logger.warning(f"[Attempt {attempt+1}] 模型返回状态信封 status={data.get('status')} reason={reason[:200]}")
            if attempt < max_retries - 1:
                messages.append({"role": "user", "content": "你必须直接输出完整合法的 DraftScriptPayload JSON（含 theme/entity_key/title/scenes 等字段），不要返回 status 信封。"})
                continue
            raise ValueError(f"模型连续 {max_retries} 次拒绝生成分镜，最后原因: {reason[:300]}")

        # 校验合法性
        payload = DraftScriptPayload(**data)
        result = payload.model_dump()

        # 代码级严格去重校验
        is_dup, reason = check_topic_duplicate(result, recent_topics)
        if is_dup:
            logger.warning(f"[Attempt {attempt+1}] Picked topic is duplicate: {reason}. Retrying next candidate...")
            if attempt < max_retries - 1:
                messages.append({"role": "assistant", "content": raw_json})
                messages.append({
                    "role": "user", 
                    "content": f"你挑选的选题 '{result.get('title')}' 命中了历史已制作黑名单（原因: {reason}）！请绝对排除它，重新挑选资讯列表中【未被制作过的第二候选热点】！"
                })
                continue
            else:
                logger.error(f"All {max_retries} attempts picked duplicate topics! Fallback to last.")

        # T3.1：写入前剥掉尾部时间戳，否则同一事件重跑会绕过 UNIQUE(entity_key)
        if result.get("entity_key"):
            result["entity_key"] = normalize_entity_key(result["entity_key"])

        if task_id:
            result["task_id"] = task_id
        else:
            date_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = result.get("resource_keyword", "hotspot").lower()
            result["task_id"] = f"news_{slug}_{date_str}"

        # 2026-11-22 用户口径：正文原样下发 —— LLM 写的 video_desc 会把物料里的
        # `+26%` / `-32.7%` 改写口语化（「涨了三成多」），所以这里直接用
        # **物料 body 原文**覆盖，并记一条日志便于核对。
        # 2026-11-23：生成期就过滤违禁/绝对化词（词表与发布前门禁共用 banned_words）。
        # 历史事故：creator_take 生成「史上最强」，被自家门禁拦 → expand + TTS 全跑完才报错。
        from src.utils.banned_words import scrub_takes
        _scrub_log = scrub_takes(result.get("scenes") or [])
        for line in _scrub_log:
            logger.info("CREATOR_TAKE_SCRUBBED: %s", line)

        if material and str(material.get("body") or "").strip():
            from src.utils.video_desc import material_body_desc
            _desc = material_body_desc(material)
            if _desc:
                if str(result.get("video_desc") or "").strip() != _desc:
                    logger.info(
                        "VIDEO_DESC_OVERRIDDEN: 用物料原文覆盖 LLM 简介（%s 字 → %s 字）",
                        len(str(result.get("video_desc") or "")), len(_desc))
                result["video_desc"] = _desc
                result["video_desc_source"] = "material.body"

        return result

