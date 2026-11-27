"""Prompt templates for role-play dialogue and the faithfulness judge.

Two tasks live here, matching the Mock-dispatch keys registered by
``storycast/dialogue/mock.py``:

* ``dialogue_reply`` — free-form in-character reply, grounded in retrieved chunks;
* ``dialogue_faithfulness`` — optional LLM judge that scores a reply against the
  retrieved evidence and the character bible.

The templates are deliberately explicit about grounding: the character may only use
the provided evidence, must keep the persona (identity/catchphrase/relations) and in
strict mode must ask a clarifying question instead of inventing an answer.
"""

from __future__ import annotations

import hashlib
from typing import Any

from pydantic import BaseModel, Field

from ..llm.base import Message
from .base import build_json_messages, build_text_messages, clip

DIALOGUE_TASK = "dialogue_reply"
FAITHFULNESS_TASK = "dialogue_faithfulness"

EVIDENCE_LABELS = {
    "profile": "角色设定",
    "personality": "性格",
    "motivation": "动机与口头禅",
    "relations": "人物关系",
    "plot": "故事情节",
    "lines": "过往台词",
}
EVIDENCE_TEXT_LIMIT = 220
HISTORY_TURNS = 6


class FaithfulnessJudgeOutput(BaseModel):
    """Structured output of the optional LLM faithfulness judge."""

    score: float = Field(ge=0.0, le=1.0, description="0-1 忠实度分数")
    supported: bool = Field(default=True, description="回复是否都能被检索依据/角色设定支撑")
    unsupported_claims: list[str] = Field(default_factory=list, description="无法被支撑的具体说法")
    notes: str = Field(default="", description="一句话判定说明")


# ---------------------------------------------------------------------------
# role-play reply
# ---------------------------------------------------------------------------


def _character_facts(character: dict[str, Any]) -> list[str]:
    facts: list[str] = []
    for key, label in (
        ("role", "身份"),
        ("species", "物种"),
        ("gender", "性别"),
        ("age", "年龄"),
        ("appearance", "外貌"),
        ("personality", "性格"),
        ("catchphrase", "口头禅"),
        ("motivation", "心愿/动机"),
    ):
        value = str(character.get(key) or "").strip()
        if value:
            facts.append(f"{label}：{value}")
    relations = character.get("relations") or []
    if isinstance(relations, list):
        relation_text = "、".join(
            f"{item.get('name', '')}（{item.get('relation', '')}）"
            for item in relations
            if isinstance(item, dict) and item.get("name")
        )
        if relation_text:
            facts.append(f"关系：{relation_text}")
    return facts


def character_system_prompt(
    character: dict[str, Any],
    book: dict[str, Any],
    *,
    strict: bool = True,
) -> str:
    """Persona + grounding rules for the ``dialogue_reply`` text task."""
    name = str(character.get("name") or "角色")
    book_title = str(book.get("title") or "这本绘本")
    facts = _character_facts(character)
    fact_block = "\n".join(f"- {fact}" for fact in facts) if facts else "- （没有更多设定）"
    synopsis = clip(str(book.get("synopsis") or ""), 160)
    book_block = f"你生活在绘本《{book_title}》里。"
    if synopsis:
        book_block += f"故事大意：{synopsis}"
    strict_rule = (
        "如果【已知情节】里没有能支撑回答的内容，绝对不要编造：只能用一句简短、可爱的追问，"
        "请对方说明问的是哪一页、哪一段。"
        if strict
        else "如果【已知情节】没有直接答案，可以顺着已有设定温和地补充，但不能出现新角色、新地点或新魔法。"
    )
    return (
        f"现在你在扮演绘本角色「{name}」，和幼儿园里的孩子/老师聊天。\n"
        f"{book_block}\n"
        "【角色设定】\n"
        f"{fact_block}\n"
        "【表演规则】\n"
        "1. 全程用第一人称，保持这个角色的身份、性格与说话口吻，可以自然地带入口头禅。\n"
        "2. 回答必须建立在【已知情节】之上；提到故事内容时要与依据一致。\n"
        "3. 不使用故事设定之外的新角色名字、新地点、新道具，不替其他角色编造台词。\n"
        "4. 面向 3-6 岁幼儿：句子短、口语化、温暖正向，每次回复 1-3 句（约 20-80 字），可用拟声词。\n"
        "5. 不要输出 JSON、Markdown、括号里的舞台说明或旁白。\n"
        f"6. {strict_rule}"
    )


def _kind_label(chunk: Any) -> str:
    meta = getattr(chunk, "meta", None) or {}
    kind = str(meta.get("kind") or getattr(chunk, "ref_type", "") or "")
    return EVIDENCE_LABELS.get(kind, "故事依据")


def evidence_block(retrieved: list[Any]) -> str:
    """Render retrieved chunks as the ``【已知情节】`` prompt block."""
    if not retrieved:
        return "【已知情节】\n（本轮没有检索到可用的故事依据）"
    lines = ["【已知情节】（只能使用这里出现的信息）"]
    for index, chunk in enumerate(retrieved, start=1):
        text = clip(str(getattr(chunk, "text", "") or ""), EVIDENCE_TEXT_LIMIT)
        if not text:
            continue
        lines.append(f"{index}. [{_kind_label(chunk)}] {text}")
    return "\n".join(lines)


def _memory_block(memory: dict[str, Any] | None) -> str:
    memory = memory or {}
    lines: list[str] = []
    summary = str(memory.get("summary") or "").strip()
    if summary:
        lines.append(f"摘要：{clip(summary, 240)}")
    topics = memory.get("topics") or []
    if isinstance(topics, list) and topics:
        lines.append("聊过的话题：" + "、".join(str(topic) for topic in topics[-8:]))
    turns = memory.get("recent_turns") or []
    recent: list[str] = []
    if isinstance(turns, list):
        for turn in turns[-HISTORY_TURNS:]:
            if not isinstance(turn, dict):
                continue
            user_text = clip(str(turn.get("user") or ""), 60)
            reply_text = clip(str(turn.get("reply") or ""), 80)
            if user_text or reply_text:
                recent.append(f"- 对方：{user_text} / {'' if not reply_text else '你：' + reply_text}")
    if recent:
        lines.append("最近几轮对话：\n" + "\n".join(recent))
    return "\n".join(lines) if lines else "（这是第一次聊天）"


def build_dialogue_messages(
    *,
    character: dict[str, Any],
    book: dict[str, Any],
    message: str,
    retrieved: list[Any],
    memory: dict[str, Any] | None = None,
    strict: bool = True,
) -> list[Message]:
    """Assemble the role-play conversation for the ``dialogue_reply`` task."""
    system = character_system_prompt(character, book, strict=strict)
    user = (
        f"{evidence_block(retrieved)}\n\n"
        f"【对话记忆】\n{_memory_block(memory)}\n\n"
        f"【对方刚刚说】\n{message}\n\n"
        f"请用「{str(character.get('name') or '角色')}」的口吻直接回答。"
    )
    return build_text_messages(
        task=DIALOGUE_TASK,
        system=system,
        user=user,
        context_hint=f"绘本《{str(book.get('title') or '')}》角色扮演，严格模式={strict}",
    )


def clarifying_question(character: dict[str, Any], message: str) -> str:
    """Deterministic in-character clarifying question for strict/no-evidence turns."""
    name = str(character.get("name") or "角色")
    template = _CLARIFY_TEMPLATES[_stable_index(name, message, modulo=len(_CLARIFY_TEMPLATES))]
    text = template.format(name=name)
    # The templates close a quoted line; drop the closing quote so the utterance
    # ends with the question mark itself (question-mode detection downstream).
    text = text.rstrip(" 』」”\"'")
    catchphrase = str(character.get("catchphrase") or "").strip()
    if catchphrase and len(text) + len(catchphrase) <= 110:
        # Keep the question mark last: downstream checks treat "ends with ？" as
        # question-mode (no factual assertions), and teachers scan for the ask.
        text = f"{catchphrase}{text}"
    return text


_CLARIFY_TEMPLATES = (
    "唔……{name}歪着脑袋想了想：『你问的这个，故事里好像还没讲过呢，你能告诉我是哪一页看到的吗？』",
    "{name}眨眨眼睛：『我还没在故事里遇到过这件事哦，我们先说说你最喜欢的那一页，好不好？』",
    "{name}轻轻摇摇头：『这个我还不太明白呢。你愿意先告诉我，故事里哪一段让你想到这个吗？』",
)


def _stable_index(*parts: str, modulo: int) -> int:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, modulo)


# ---------------------------------------------------------------------------
# faithfulness judge
# ---------------------------------------------------------------------------


def build_faithfulness_judge_messages(
    *,
    character: dict[str, Any],
    reply: str,
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]] | None = None,
    threshold: float = 0.75,
) -> list[Message]:
    """Assemble the JSON judge conversation for ``dialogue_faithfulness``."""
    name = str(character.get("name") or "角色")
    facts = "\n".join(f"- {fact}" for fact in _character_facts(character)) or "- （无）"
    history_lines: list[str] = []
    for item in (prior_messages or [])[-HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        history_lines.append(f"[{item.get('role', '?')}] {clip(str(item.get('content') or ''), 120)}")
    history = "\n".join(history_lines) if history_lines else "（无）"
    system = (
        f"你是 StoryCast 的对话忠实度审计员，负责检查角色「{name}」的回复是否忠实于设定与故事依据。\n"
        "判定标准：\n"
        "1. 人设一致：身份、性格、口头禅、关系与角色设定不冲突；\n"
        "2. 有据可依：回复中的事实性内容都能在【故事依据】里找到支撑；\n"
        "3. 无编造实体：没有出现故事依据/角色设定之外的新角色名、新地点、新道具；\n"
        "4. 无状态矛盾：没有和【对话历史】里的既有状态互相矛盾。\n"
        "只做判定，不重写回复。严格输出 JSON。"
    )
    user = (
        f"【角色设定】\n{facts}\n\n"
        f"{evidence_block(retrieved)}\n\n"
        f"【对话历史】\n{history}\n\n"
        f"【待审计回复】\n{reply}\n\n"
        f"请给出 0-1 的忠实度分数（阈值参考 {threshold}）、是否被支撑、无法支撑的具体说法列表与一句说明。"
    )
    return build_json_messages(
        task=FAITHFULNESS_TASK,
        system=system,
        user=user,
        schema=FaithfulnessJudgeOutput,
        context_hint=f"阈值={threshold}",
    )


__all__ = [
    "DIALOGUE_TASK",
    "EVIDENCE_LABELS",
    "FAITHFULNESS_TASK",
    "FaithfulnessJudgeOutput",
    "build_dialogue_messages",
    "build_faithfulness_judge_messages",
    "character_system_prompt",
    "clarifying_question",
    "evidence_block",
]
