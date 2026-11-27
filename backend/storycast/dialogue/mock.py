"""Deterministic Mock fixtures for the dialogue pipeline.

Registered at import time via :func:`storycast.llm.mock.mock_text` /
:func:`storycast.llm.mock.mock_json`:

* ``dialogue_reply`` — an in-character reply that varies with the character
  (species tone + persona + catchphrase), the retrieved evidence (quotes the top
  citation) and the user message.  Strict/no-evidence turns return the same
  clarifying question shape the real engine uses.
* ``dialogue_faithfulness`` — a deterministic judge result derived from the reply
  and citation count, so offline tests can assert the report shape.

Every fixture is a pure function of ``context`` — no randomness, no clock.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ..llm.mock import mock_json, mock_text
from ..prompts.base import clip
from ..prompts.dialogue import clarifying_question

_SPECIES_TONES: tuple[tuple[str, str], ...] = (
    ("兔", "呀"),
    ("猫", "喵"),
    ("熊", "嘿嘿"),
    ("鸟", "啾啾"),
    ("狐", "哟"),
    ("狗", "汪"),
    ("猪", "哼哼"),
    ("鼠", "吱吱"),
)

_OPENERS = (
    "呀，你问的这个我最喜欢啦！",
    "唔，让我想一想……",
    "嘻嘻，我知道这个！",
    "哇，这个问题真好玩！",
)

_CLOSERS = (
    "你还想知道故事里的什么呀？",
    "你要不要和我一起去看看？",
    "你觉得呢？",
    "我们下次再一起玩吧！",
)


def _stable_index(*parts: str, modulo: int) -> int:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % max(1, modulo)


def _tone_for(character: dict[str, Any]) -> str:
    species = str(character.get("species") or "")
    for key, tone in _SPECIES_TONES:
        if key in species:
            return tone
    return ""


def _clean_quote(quote: str) -> str:
    """Keep a citation readable inside a sentence (single line, capped)."""
    text = " ".join(str(quote or "").split())
    text = text.strip("。！？!?；; ")
    return clip(text, 60)


@mock_text("dialogue_reply")
def dialogue_reply(context: dict[str, Any]) -> str:
    """Deterministic, persona-specific role-play reply."""
    character = context.get("character") or {}
    message = str(context.get("message") or "")
    citations = context.get("citations") or []
    memory = context.get("memory") or {}
    turn = int(memory.get("turn_count") or context.get("turn") or 0)
    name = str(character.get("name") or "我")

    if context.get("strict") and not citations:
        return clarifying_question(character, message)

    tone = _tone_for(character)
    seed = f"{name}|{message}|{turn}"
    opener = _OPENERS[_stable_index(seed, "opener", modulo=len(_OPENERS))]
    closer = _CLOSERS[_stable_index(seed, "closer", modulo=len(_CLOSERS))]
    if tone:
        opener = f"{tone}，{opener}"

    parts: list[str] = [opener]
    quoted = ""
    if citations:
        first = citations[0] if isinstance(citations[0], dict) else {}
        quoted = _clean_quote(str(first.get("quote") or ""))
        if quoted:
            parts.append(f"我记得故事里是这样的——{quoted}。")

    catchphrase = str(character.get("catchphrase") or "").strip()
    if catchphrase and catchphrase not in quoted:
        parts.append(catchphrase)
    elif not catchphrase and character.get("personality"):
        personality = clip(str(character["personality"]), 20)
        parts.append(f"{name}就是这样的：{personality}。")

    parts.append(closer)
    return "".join(parts)


@mock_json("dialogue_faithfulness")
def dialogue_faithfulness(context: dict[str, Any]) -> dict[str, Any]:
    """Deterministic judge output: questions are safe, uncited claims are penalised."""
    reply = str(context.get("reply") or "").strip()
    citations = context.get("citations") or []
    if not reply:
        return {
            "score": 0.0,
            "supported": False,
            "unsupported_claims": ["回复为空"],
            "notes": "离线判定：没有可审计的回复内容。",
        }
    if reply.rstrip().endswith(("？", "?")):
        return {
            "score": 0.95,
            "supported": True,
            "unsupported_claims": [],
            "notes": "离线判定：追问式回复，不含新增事实断言。",
        }
    if citations:
        return {
            "score": 0.92,
            "supported": True,
            "unsupported_claims": [],
            "notes": "离线判定：回复内容可被检索到的故事依据支撑。",
        }
    return {
        "score": 0.55,
        "supported": False,
        "unsupported_claims": ["缺少可验证的故事依据"],
        "notes": "离线判定：回复没有引用检索依据，存在编造风险。",
    }


__all__ = ["dialogue_faithfulness", "dialogue_reply"]
