"""Prompt templates for the story pipeline (outline / page / rewrite).

The story pipeline never free-form-generates prose: every LLM call is a *typed* JSON
task built with :func:`storycast.prompts.base.build_json_messages`, so the schema
contract and the tolerant JSON guard apply uniformly.  This module owns the wording
(prompt engineering) while :mod:`storycast.story.orchestrator` owns the ordering.

Three tasks are exposed — keep the task names in sync with
:mod:`storycast.story.mock`, which registers one deterministic fixture per task:

* ``story_outline``      — the whole book plan (pages, goals, beats, foreshadow markers),
* ``story_page``         — one page written against the rendered cross-page memory,
* ``story_page_rewrite`` — rewrite one existing page with a teacher instruction.

The outline template is where cross-page coherence starts: page 1 is asked to plant a
secret (``埋下伏笔：…``) and the last page to pay it off (``回收伏笔：…``);
:mod:`storycast.story.memory` parses those markers into structured foreshadow items.
"""

from __future__ import annotations

from typing import Any

from ..llm.base import Message
from ..prompts.base import build_json_messages, clip
from ..schemas.story import PageScript, StoryOutline

TASK_OUTLINE = "story_outline"
TASK_PAGE = "story_page"
TASK_REWRITE = "story_page_rewrite"

_OUTLINE_SYSTEM = (
    "你在为幼儿园老师设计一本完整绘本的**大纲**。"
    "给出书名、一句话梗概、寓意、统一画风与角色表，并逐页写清这一页承担的剧情功能（goal）"
    "与画面节拍（beats）。"
    "结构要求：第 1 页交代主角与愿望，并在 beats 里写“埋下伏笔：……”埋下一个能在结尾回收的小秘密；"
    "最后一页完成心愿并写“回收伏笔：……”回收它；中间每页只推进一个清晰、能画出来的小事件。"
)

_PAGE_SYSTEM = (
    "你在写绘本的**单独一页**。"
    "必须严格接续【跨页记忆】里已经发生的事：主角、称呼、道具、已经收集到的东西都不能前后矛盾。"
    "本页只写一个画面动作，结尾留一个小钩子，让老师想翻到下一页。"
    "正文 2-4 句，短句为主，多用拟声词与重复句式，总字数 40-120 字。"
    "除非本页就是最后一页，否则不要提前写到大结局。"
)

_REWRITE_SYSTEM = (
    "你在按老师的意见**重写已经存在的一页**。"
    "保留原页的主要画面动作与出场角色，只调整语气、用词和结尾。"
    "仍然要求短句、拟声词、适合 3-6 岁幼儿朗读；不得出现恐怖、暴力或说教内容。"
)


def _course_hint(course: dict[str, Any]) -> str:
    """Compact course context shared by every story task."""
    parts = [
        part
        for part in (
            f"课程《{course.get('title', '')}》" if course.get("title") else "",
            f"年龄段 {course.get('grade', '')}" if course.get("grade") else "",
            f"主题 {course.get('theme', '')}" if course.get("theme") else "",
            f"简介 {course.get('summary', '')}" if course.get("summary") else "",
            f"原始素材 {course.get('story_idea', '')}" if course.get("story_idea") else "",
        )
        if part
    ]
    return clip("；".join(parts), 700)


def _plan_lines(plan: dict[str, Any] | None) -> str:
    """Render the outline entry for the page currently being written."""
    if not plan:
        return "（本页没有预置大纲，请自然承接前文并推进一个小事件）"
    lines = [
        f"页码：第 {plan.get('index', '?')} 页",
        f"本页小标题：{plan.get('title', '')}",
        f"本页剧情功能：{plan.get('goal', '')}",
        f"画面节拍：{plan.get('beats', '')}",
    ]
    characters = [str(name) for name in (plan.get("characters") or []) if str(name).strip()]
    if characters:
        lines.append("本页角色：" + "、".join(characters))
    return "\n".join(lines)


def outline_messages(
    *,
    course: dict[str, Any],
    book: dict[str, Any],
    page_count: int,
    style: str,
    extra_instruction: str = "",
) -> list[Message]:
    """Build the ``story_outline`` conversation for a whole picture book."""
    title = book.get("title") or course.get("title") or "绘本"
    user_parts = [
        f"请为绘本《{title}》设计 {page_count} 页的故事大纲。",
        f"统一画风：{style or '温暖水彩'}。",
        "读者是 3-6 岁幼儿；故事要有一个清楚的小目标、一次小小的困难和一个温暖的结尾。",
        "每一页都要有能直接画出来的具体画面，避免说教，角色名保持全篇一致。",
    ]
    if extra_instruction:
        user_parts.append(f"老师补充要求：{extra_instruction}")
    return build_json_messages(
        task="设计绘本大纲",
        system=_OUTLINE_SYSTEM,
        user="\n".join(user_parts),
        schema=StoryOutline,
        context_hint=_course_hint(course),
    )


def page_messages(
    *,
    course: dict[str, Any],
    book: dict[str, Any],
    page_index: int,
    page_count: int,
    plan: dict[str, Any] | None,
    memory_text: str,
    style: str,
    extra_instruction: str = "",
    enable_interaction: bool = True,
    continue_instruction: str = "",
    previous_text: str = "",
) -> list[Message]:
    """Build the ``story_page`` conversation, injecting the rendered memory block."""
    title = book.get("title") or course.get("title") or "绘本"
    parts = [
        f"绘本：《{title}》，共 {page_count} 页。",
        f"统一画风：{style or '温暖水彩'}。",
        f"【跨页记忆】（必须与之一致，不能矛盾）\n{memory_text}",
        f"【本页大纲】\n{_plan_lines(plan)}",
        f"现在写第 {page_index} 页（共 {page_count} 页）。",
    ]
    if previous_text:
        parts.append(f"【上一页原文（只用于衔接，不要照抄）】\n{clip(previous_text, 400)}")
    if continue_instruction:
        parts.append(f"【续写要求】{continue_instruction}")
    if extra_instruction:
        parts.append(f"【老师补充要求】{extra_instruction}")
    if not enable_interaction:
        parts.append("本页不需要互动点，interaction_hint 请留空。")
    return build_json_messages(
        task="撰写绘本单页",
        system=_PAGE_SYSTEM,
        user="\n\n".join(part for part in parts if part.strip()),
        schema=PageScript,
        context_hint=_course_hint(course),
    )


def rewrite_messages(
    *,
    page: dict[str, Any],
    book: dict[str, Any],
    course: dict[str, Any],
    memory_text: str,
    instruction: str,
    tone: str = "",
    keep_characters: bool = True,
) -> list[Message]:
    """Build the ``story_page_rewrite`` conversation for one existing page."""
    index = page.get("index_no") or page.get("index") or "?"
    parts = [
        f"绘本：《{book.get('title', '')}》，第 {index} 页。",
        f"【本页现有内容】\n标题：{page.get('title', '')}\n正文：{page.get('text', '')}",
        f"【跨页记忆（改写后仍须与前后页一致）】\n{memory_text}",
        f"【老师改写要求】{instruction}",
    ]
    if tone:
        parts.append(f"【期望语气】{tone}")
    if keep_characters and page.get("character_names"):
        parts.append("本页出场角色保持不变：" + "、".join(str(name) for name in page["character_names"]))
    elif not keep_characters:
        parts.append("可以适当调整本页出场角色，但仍需与前文世界一致。")
    return build_json_messages(
        task="改写绘本单页",
        system=_REWRITE_SYSTEM,
        user="\n\n".join(part for part in parts if part.strip()),
        schema=PageScript,
        context_hint=_course_hint(course),
    )


__all__ = [
    "TASK_OUTLINE",
    "TASK_PAGE",
    "TASK_REWRITE",
    "outline_messages",
    "page_messages",
    "rewrite_messages",
]
