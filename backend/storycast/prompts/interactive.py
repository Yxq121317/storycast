"""Prompts for LLM-authored interactive pages (text -> self-contained HTML/CSS/JS).

The model is asked for four *fragments* (``html`` / ``css`` / ``js``) instead of a
whole document: the generator owns the document envelope (``<!DOCTYPE html>``,
charset, viewport) and the safety envelope, so an unsafe or malformed reply can be
replaced by an offline template without the caller noticing the difference.

The prompt is deliberately strict about the runtime because every interactive page
is rendered inside ``<iframe sandbox="allow-scripts">`` on the teacher's projector:

* inline CSS/JS only, no external files, fonts, images or network calls;
* vanilla browser APIs only (no framework, no build step);
* large touch targets, responsive layout that survives a 1024x768 projector and a
  teacher's tablet, Chinese UI copy sized for a kindergarten class;
* real success detection with visible feedback (the demo must be playable offline).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ..llm.base import Message
from .base import build_json_messages, clip


class InteractiveLLMPayload(BaseModel):
    """The JSON shape the LLM must return (fragments, not a full document)."""

    title: str = Field(
        default="",
        description="互动页标题，8 字以内，如《点一点小兔子》（生成器会截断到 80 字）",
    )
    description: str = Field(
        default="",
        description="一句话玩法说明，给老师看，如「点一点角色，听听他们的台词」（最长 300 字）",
    )
    html: str = Field(
        default="",
        description="仅 body 内部的 HTML 片段，不要 html/head/body 外壳（生成器会截断超长内容）",
    )
    css: str = Field(
        default="",
        description="只作用于本页的 CSS，不要 <style> 标签，不要外链字体/背景图",
    )
    js: str = Field(
        default="",
        description="原生浏览器 JS，不要 <script> 标签，禁止 fetch/XMLHttpRequest/WebSocket/eval/import",
    )


KIND_GUIDES: dict[str, str] = {
    "tap": (
        "互动类型 tap（点击）：把本页角色画成可点击的角色按钮（用 emoji 表示即可），"
        "点击后显示这个角色的台词或小问题，全部点过之后给出完成反馈。"
    ),
    "drag": (
        "互动类型 drag（拖拽）：让幼儿把页面里的落叶/物品拖进篮子（pointer 事件，鼠标与触屏都能用），"
        "全部收集后给出庆祝反馈；同时提供键盘回车即可收集的无障碍兜底。"
    ),
    "quiz": (
        "互动类型 quiz（三选一问答）：出 2-3 道与本页内容一致的选择题，每题 3 个选项，"
        "点选后立即判定对错并显示绿色/红色反馈，最后显示得分。"
    ),
    "sort": (
        "互动类型 sort（大小排序）：给出 4 个从大到小排列的图形，让幼儿依次点出「最大→最小」，"
        "点对锁定并编号，点错抖动提示，全部排好给出成功反馈。"
    ),
    "reveal": (
        "互动类型 reveal（翻牌）：给出 4 张背面朝上的卡片，点击翻转显示本页的角色/词语/画面提示，"
        "全部翻开后给出成功反馈。"
    ),
    "paint": (
        "互动类型 paint（涂色）：提供一个小画布与几种颜色，幼儿可以用手指或鼠标自由涂画，"
        "带颜色切换与清空按钮。"
    ),
}

_SYSTEM = (
    "你负责为幼儿园绘本制作「可投屏玩」的互动页。产出一个能直接在 iframe 里运行的单文件小游戏，"
    "内容必须来自老师提供的这一页绘本（角色、情节、互动点），幼儿 3-6 岁、教师投屏使用。\n"
    "硬性限制：\n"
    "1) 只输出 HTML 片段、CSS 片段、JS 片段，不要 <html>/<head>/<body> 外壳，不要 Markdown；\n"
    "2) 禁止任何外部资源与外链：不得出现 http:// 或 https://、<script src>、<link>、@import、"
    "外链图片/字体；图片用 emoji、CSS 形状或内联 SVG 表达；\n"
    "3) 禁止网络与动态执行：fetch、XMLHttpRequest、WebSocket、eval、动态 import 一律不允许；\n"
    "4) 原生 JS（含内联 <script> 会在沙箱里执行），不要依赖任何库；\n"
    "5) 交互必须真的可点/可拖/可判定：点击或拖拽要有成功判定和中文反馈文字（成功/再试一次），"
    "完成后显示鼓励语；\n"
    "6) 响应式与投屏友好：字号、按钮、间距用 clamp()/vmin 自适应，触控目标不小于 64px，"
    "深色文字浅色背景，每页只有一个小游戏；\n"
    "7) 全部文案用简体中文，句子短、有童趣，不得出现恐怖、暴力或消费引导内容。"
)

_USER_TEMPLATE = """请为下面这页绘本生成一个 {kind} 互动页。

【绘本】{book_title}
【页码】第 {page_index} 页
【本页标题】{page_title}
【本页正文】{text}
【本页角色】{characters}
【互动点提示】{hint}
【老师补充要求】{requirement}

{kind_guide}

请让互动内容紧扣本页正文与角色（角色名、动作、颜色、情节至少要出现其一），
反馈文字要具体（例如「你找到小兔子啦！」而不是「正确」）。
"""


def build_interactive_messages(
    *,
    kind: str,
    book_title: str = "",
    page_title: str = "",
    text: str = "",
    character_names: list[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
    page_index: int = 0,
) -> list[Message]:
    """Build the two-message conversation for the ``interactive_page`` task."""
    characters = "、".join(name for name in (character_names or []) if name) or "（本页未标注角色，可按正文推断）"
    user = _USER_TEMPLATE.format(
        kind=kind,
        book_title=book_title or "未命名绘本",
        page_index=page_index,
        page_title=page_title or "未命名页",
        text=clip(text, 600) or "（无正文）",
        characters=characters,
        hint=clip(interaction_hint, 200) or "（无）",
        requirement=clip(requirement, 300) or "（无）",
        kind_guide=KIND_GUIDES.get(kind, KIND_GUIDES["tap"]),
    )
    return build_json_messages(
        task="interactive_page",
        system=_SYSTEM,
        user=user,
        schema=InteractiveLLMPayload,
        context_hint="输出用于 iframe 沙箱运行的单个小游戏，无外链、无网络请求。",
    )


__all__ = ["KIND_GUIDES", "InteractiveLLMPayload", "build_interactive_messages"]
