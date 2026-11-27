"""Prompts for the golden-set evaluation harness and the fine-tuning data pipeline.

Kept separate from the product prompts (``prompts/story.py`` …) on purpose: the
evaluation harness must drive generation through the *same* provider contract as
the product without importing another teammate's pipeline module, so the quality
team owns a small, stable prompt surface:

* :data:`EVAL_STORY_TASK` / :func:`story_page_messages` — one picture-book page,
  used by the golden story evaluation (JSON contract follows ``PageScript``).
* :data:`EVAL_DIALOGUE_TASK` / :func:`dialogue_reply_messages` — one role-play
  reply grounded in a character card + retrieved background snippet, used by the
  golden dialogue faithfulness evaluation.
* :func:`character_recognition_messages` — the instruction template written into
  the LoRA dataset (character recognition from story text).
"""

from __future__ import annotations

from typing import Any

from ..llm.base import Message
from ..schemas.story import PageScript
from .base import build_json_messages, build_text_messages, clip

#: Mock-provider dispatch keys registered by :mod:`storycast.quality.evaluator`.
EVAL_STORY_TASK = "quality_story_page"
EVAL_DIALOGUE_TASK = "quality_dialogue_reply"

CHARACTER_RECOGNITION_SYSTEM = (
    "你是幼儿绘本的教研助理，擅长从故事正文中识别出场角色，并区分主角/配角、道具与人物关系。"
    "只依据给定文本判断，文本没有出场的角色不要编造。"
)

_STORY_EVAL_SYSTEM = (
    "你在为 StoryCast 的 golden-set 自动评测生成单页绘本内容。"
    "依据主题与页码写一页 3-6 岁幼儿能听懂的短句，画面感强、正向温暖；"
    "character_names 只填本页真实出场的角色名；illustration_prompt 用中文描述构图与画风。"
)

_DIALOGUE_EVAL_SYSTEM = (
    "你在为 StoryCast 的角色扮演评测生成一条角色回复。"
    "必须严格保持角色人设（性格、口头禅），回答要优先使用给定的【已知情节依据】，"
    "不编造依据之外的设定；回复 1-3 句，适合幼儿园投屏朗读。"
)


def story_page_messages(
    *,
    theme: str,
    page_index: int,
    page_count: int,
    grade: str = "中班",
    style: str = "温暖水彩",
    synopsis_hint: str = "",
) -> list[Message]:
    """Build the messages for one evaluated story page.

    Args:
        theme: story theme from the golden case (e.g. ``秋天的颜色``).
        page_index: 1-based page number being generated.
        page_count: total pages the golden case expects.
        grade: target age group, used to tune vocabulary.
        style: illustration style.
        synopsis_hint: optional one-line premise; never the golden keywords.
    """
    user = (
        f"【主题】{theme}\n"
        f"【年龄】{grade}（3-6 岁）\n"
        f"【画风】{style}\n"
        f"【总页数】{page_count}\n"
        f"【当前页】第 {page_index} 页 / 共 {page_count} 页\n"
    )
    if synopsis_hint:
        user += f"【故事梗概】{clip(synopsis_hint, 300)}\n"
    user += (
        "请输出这一页：title 为小标题；text 为 2-4 句正文；"
        "illustration_prompt 为插画提示词；character_names 为本页出场角色名；"
        "interaction_hint 可留空或给一个点击互动点；dialogue_lines 给 1-2 句角色台词。"
    )
    return build_json_messages(task=EVAL_STORY_TASK, system=_STORY_EVAL_SYSTEM, user=user, schema=PageScript)


def dialogue_reply_messages(
    *,
    character: dict[str, Any],
    question: str,
    background: str = "",
    history: list[dict[str, str]] | None = None,
) -> list[Message]:
    """Build the messages for one evaluated role-play reply.

    Args:
        character: character card subset (``name``/``personality``/``catchphrase`` …).
        question: the child/teacher question.
        background: retrieved context (the same role the RAG layer plays in the
            product); the reply is expected to be grounded in it.
        history: optional previous turns as ``{"role", "content"}`` dicts.
    """
    card_lines = [f"- 名字：{character.get('name') or '未知角色'}"]
    for key, label in (
        ("species", "物种"),
        ("personality", "性格"),
        ("catchphrase", "口头禅"),
        ("motivation", "心愿"),
        ("appearance", "外貌"),
    ):
        value = str(character.get(key) or "").strip()
        if value:
            card_lines.append(f"- {label}：{value}")
    system = _DIALOGUE_EVAL_SYSTEM + "\n【角色卡】\n" + "\n".join(card_lines)
    if background:
        system += "\n【已知情节依据】\n" + clip(background, 500)
    messages: list[Message] = [{"role": "system", "content": system}]
    for turn in history or []:
        role = "assistant" if str(turn.get("role")) == "character" else str(turn.get("role") or "user")
        if role not in {"user", "assistant", "system"}:
            role = "user"
        messages.append({"role": role, "content": str(turn.get("content") or "")})
    messages.append({"role": "user", "content": question})
    return messages


def character_recognition_messages(*, story_text: str, extra_instruction: str = "") -> list[Message]:
    """Build the instruction prompt stored in the LoRA dataset (messages format).

    The expected assistant output is a JSON object::

        {"characters": [{"name": "小兔子", "role": "主角", "aliases": [], "relation": ""}],
         "long_tail": null}
    """
    user = "从下面的故事文本中识别所有真实出场的角色，输出 JSON（characters 数组）。\n"
    if extra_instruction:
        user += f"【额外要求】{extra_instruction}\n"
    user += f"【故事文本】\n{clip(story_text, 1600)}"
    return build_text_messages(task="quality_character_dataset", system=CHARACTER_RECOGNITION_SYSTEM, user=user)


__all__ = [
    "CHARACTER_RECOGNITION_SYSTEM",
    "EVAL_DIALOGUE_TASK",
    "EVAL_STORY_TASK",
    "character_recognition_messages",
    "dialogue_reply_messages",
    "story_page_messages",
]
