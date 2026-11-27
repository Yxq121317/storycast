"""Faithfulness auditing for role-play replies.

A dialogue reply is checked on four axes, cheaply and deterministically:

* **人设一致** — the reply echoes at least one persona marker (name, personality,
  catchphrase, motivation, relations) or is a question;
* **上下文依据** — the reply shares retrieval terms with the evidence (a question
  or a strict-mode clarifying turn is exempt);
* **无编造实体** — no newly introduced named entity outside the character bible,
  retrieved plot and conversation history;
* **无状态矛盾** — no negation that contradicts an established state
  (``已经…``/``正在…``) from the evidence or history.

Rules alone already produce a usable report offline.  When an LLM provider is
available, an optional judge (task ``dialogue_faithfulness``) re-scores the reply
and its verdict is blended in (70% rules / 30% judge).  Verdict thresholds come
from ``settings.dialogue_faithfulness_threshold``.
"""

from __future__ import annotations

import re
from typing import Any

from ..config import Settings, get_settings
from ..llm.base import BaseLLMProvider
from ..prompts.dialogue import (
    FAITHFULNESS_TASK,
    FaithfulnessJudgeOutput,
    build_faithfulness_judge_messages,
)
from ..rag.embed import tokenize
from ..schemas.dialogue import FaithfulnessCheck, FaithfulnessReport

RULE_WEIGHT = 0.7
JUDGE_WEIGHT = 0.3
MINOR_DRIFT_MARGIN = 0.25

CHECK_WEIGHTS: dict[str, float] = {
    "人设一致": 0.25,
    "上下文依据": 0.30,
    "无编造实体": 0.25,
    "无状态矛盾": 0.20,
}

_QUESTION_RE = re.compile(r"[？?]\s*$")
_ENTITY_PATTERNS = (
    re.compile(r"我叫([\u4e00-\u9fa5]{2,4})"),
    re.compile(r"我的名字(?:是|叫)([\u4e00-\u9fa5]{2,4})"),
    re.compile(r"(?:来自|住在|出生于)([\u4e00-\u9fa5]{2,6}?)(?:的|星|国|城|村|森林|镇上)"),
    re.compile(r"(?:我的朋友|我妈妈|我爸爸|我哥哥|我姐姐|我弟弟|我妹妹)([\u4e00-\u9fa5]{2,3})"),
)
_ENGLISH_ENTITY_RE = re.compile(r"\b[A-Z][a-zA-Z]{2,}\b")
_NEGATIONS = ("没有", "还没", "没", "从未", "并不", "不是", "不")
_STATE_MARKERS = ("已经", "正在", "曾", "了。")
_STOP_TERMS = {
    "什么",
    "我们",
    "你们",
    "他们",
    "这个",
    "那个",
    "一个",
    "没有",
    "已经",
    "还是",
    "就是",
    "因为",
    "所以",
    "可以",
    "我的",
    "你的",
    "他的",
    "自己",
    "现在",
    "这里",
    "那里",
}


def _is_question(reply: str) -> bool:
    return bool(_QUESTION_RE.search(reply or ""))


def _context_text(character: dict[str, Any], retrieved: list[Any], prior_messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for value in character.values():
        if isinstance(value, str) and value.strip():
            parts.append(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    parts.extend(str(item.get(key) or "") for key in ("name", "relation"))
                elif isinstance(item, str):
                    parts.append(item)
    parts.extend(str(getattr(chunk, "text", "") or "") for chunk in retrieved)
    parts.extend(str(item.get("content") or "") for item in prior_messages if isinstance(item, dict))
    return "\n".join(part for part in parts if part)


def _persona_tokens(character: dict[str, Any]) -> set[str]:
    text = " ".join(
        str(character.get(key) or "")
        for key in ("name", "role", "species", "personality", "catchphrase", "motivation", "age")
    )
    relations = character.get("relations") or []
    if isinstance(relations, list):
        text += " " + " ".join(
            f"{item.get('name', '')} {item.get('relation', '')}" for item in relations if isinstance(item, dict)
        )
    return set(tokenize(text))


def _extract_entities(reply: str) -> list[str]:
    entities: list[str] = []
    for pattern in _ENTITY_PATTERNS:
        entities.extend(match.group(1) for match in pattern.finditer(reply or ""))
    entities.extend(match.group(0) for match in _ENGLISH_ENTITY_RE.finditer(reply or ""))
    return list(dict.fromkeys(entity.strip() for entity in entities if entity.strip()))


def _check_persona(reply: str, character: dict[str, Any]) -> FaithfulnessCheck:
    persona = _persona_tokens(character)
    if not persona:
        return FaithfulnessCheck(name="人设一致", passed=True, detail="角色卡没有足够的人设字段，跳过")
    if _is_question(reply):
        return FaithfulnessCheck(name="人设一致", passed=True, detail="追问式回复，不构成人设冲突")
    reply_tokens = set(tokenize(reply))
    hits = sorted(persona & reply_tokens)
    if hits:
        return FaithfulnessCheck(name="人设一致", passed=True, detail="命中人设关键词：" + "、".join(hits[:4]))
    return FaithfulnessCheck(
        name="人设一致",
        passed=False,
        detail="回复没有体现角色的人设关键词（身份/性格/口头禅/关系）",
    )


def _check_grounding(
    reply: str,
    retrieved: list[Any],
    *,
    strict_no_evidence: bool,
) -> FaithfulnessCheck:
    if strict_no_evidence:
        return FaithfulnessCheck(name="上下文依据", passed=True, detail="严格模式：无检索依据，已改为追问")
    if _is_question(reply):
        return FaithfulnessCheck(name="上下文依据", passed=True, detail="追问式回复，不声明新事实")
    reply_tokens = set(tokenize(reply))
    for chunk in retrieved:
        if reply_tokens & set(tokenize(str(getattr(chunk, "text", "") or ""))):
            return FaithfulnessCheck(name="上下文依据", passed=True, detail="回复与检索到的故事依据有重合")
    return FaithfulnessCheck(
        name="上下文依据",
        passed=False,
        detail="回复没有使用检索到的任何故事依据",
    )


def _check_entities(
    reply: str,
    character: dict[str, Any],
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]],
) -> FaithfulnessCheck:
    allowed = _context_text(character, retrieved, prior_messages)
    allowed_tokens = set(tokenize(allowed))
    unknown: list[str] = []
    for entity in _extract_entities(reply):
        if entity in allowed or entity.lower() in allowed.lower():
            continue
        if any(token in allowed_tokens for token in tokenize(entity)):
            continue
        unknown.append(entity)
    if unknown:
        return FaithfulnessCheck(
            name="无编造实体",
            passed=False,
            detail="出现上下文之外的新实体：" + "、".join(unknown[:4]),
        )
    return FaithfulnessCheck(name="无编造实体", passed=True, detail="没有出现设定之外的新实体")


def _state_sentences(
    character: dict[str, Any],
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]],
) -> list[str]:
    corpus = _context_text(character, retrieved, prior_messages)
    sentences: list[str] = []
    for sentence in re.split(r"[。！？!?\n]", corpus):
        if any(marker in sentence for marker in _STATE_MARKERS):
            sentences.append(sentence.strip())
    return sentences


def _content_terms(text: str) -> set[str]:
    return {
        token
        for token in tokenize(text)
        if token not in _STOP_TERMS and not token.isdigit() and len(token) >= 2
    }


def _check_state(
    reply: str,
    character: dict[str, Any],
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]],
) -> FaithfulnessCheck:
    if not any(negation in (reply or "") for negation in _NEGATIONS):
        return FaithfulnessCheck(name="无状态矛盾", passed=True, detail="回复没有否定性表述")
    reply_terms = _content_terms(reply)
    contradiction = ""
    for sentence in _state_sentences(character, retrieved, prior_messages):
        shared = reply_terms & _content_terms(sentence)
        if shared:
            contradiction = sentence
            break
    if contradiction:
        return FaithfulnessCheck(
            name="无状态矛盾",
            passed=False,
            detail=f"回复的否定表述与前文状态冲突：{contradiction[:60]}",
        )
    return FaithfulnessCheck(name="无状态矛盾", passed=True, detail="没有发现与前文状态矛盾的否定")


async def _run_judge(
    llm: BaseLLMProvider,
    *,
    character: dict[str, Any],
    reply: str,
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]],
    threshold: float,
) -> tuple[float, list[str], str] | None:
    """Call the optional LLM judge; returns ``(score, unsupported, notes)`` or None."""
    messages = build_faithfulness_judge_messages(
        character=character,
        reply=reply,
        retrieved=retrieved,
        prior_messages=prior_messages,
        threshold=threshold,
    )
    context = {
        "character": character,
        "reply": reply,
        "citations": [
            {"ref_type": getattr(chunk, "ref_type", ""), "quote": getattr(chunk, "text", "")}
            for chunk in retrieved
        ],
        "threshold": threshold,
    }
    try:
        data, _response = await llm.complete_json(
            messages,
            task=FAITHFULNESS_TASK,
            schema=FaithfulnessJudgeOutput,
            context=context,
        )
    except Exception:  # noqa: BLE001 - judge is optional, never fail the turn
        return None
    try:
        score = max(0.0, min(1.0, float(data.get("score", 0.0))))
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return None
    unsupported = [str(item) for item in (data.get("unsupported_claims") or [])][:5]
    notes = str(data.get("notes") or "")
    return score, unsupported, notes


async def audit_reply(
    *,
    reply: str,
    character: dict[str, Any],
    retrieved: list[Any],
    prior_messages: list[dict[str, Any]] | None = None,
    llm: BaseLLMProvider | None = None,
    settings: Settings | None = None,
    strict_no_evidence: bool = False,
) -> FaithfulnessReport:
    """Audit one character reply and synthesise a :class:`FaithfulnessReport`.

    Args:
        reply: The generated in-character reply.
        character: Character row (bible used for persona/entity/state checks).
        retrieved: Retrieved chunks used as generation context.
        prior_messages: Recent conversation messages (``role``/``content`` dicts).
        llm: Optional provider for the LLM judge (task ``dialogue_faithfulness``).
        settings: Optional settings (threshold, provider mode).
        strict_no_evidence: True when a strict turn had no evidence and asked a
            clarifying question instead of answering.

    Returns:
        A report with a 0-1 score, verdict, unsupported claims and per-check detail.
    """
    settings = settings or get_settings()
    prior = [item for item in (prior_messages or []) if isinstance(item, dict)]
    reply = str(reply or "").strip()
    threshold = float(settings.dialogue_faithfulness_threshold or 0.75)
    question = _is_question(reply)

    checks: list[FaithfulnessCheck] = [
        _check_persona(reply, character),
        _check_grounding(reply, retrieved, strict_no_evidence=strict_no_evidence),
        _check_entities(reply, character, retrieved, prior),
        _check_state(reply, character, retrieved, prior),
    ]
    if question and not strict_no_evidence:
        # A clarifying question never asserts facts; re-label rather than double count.
        checks[1] = FaithfulnessCheck(name="上下文依据", passed=True, detail="追问式回复，不声明新事实")

    rule_score = sum(CHECK_WEIGHTS[check.name] for check in checks if check.passed)
    unsupported_claims: list[str] = [
        check.detail for check in checks if not check.passed and check.name in {"无编造实体", "上下文依据", "无状态矛盾"}
    ]

    judge_used = False
    final_score = rule_score
    if llm is not None:
        judged = await _run_judge(
            llm,
            character=character,
            reply=reply,
            retrieved=retrieved,
            prior_messages=prior,
            threshold=threshold,
        )
        if judged is not None:
            judge_score, judge_claims, notes = judged
            judge_used = True
            final_score = RULE_WEIGHT * rule_score + JUDGE_WEIGHT * judge_score
            unsupported_claims.extend(judge_claims)
            if notes:
                checks.append(FaithfulnessCheck(name="LLM 判定", passed=judge_score >= threshold, detail=notes[:160]))

    final_score = round(max(0.0, min(1.0, final_score)), 3)
    unsupported_claims = list(dict.fromkeys(claim for claim in unsupported_claims if claim))[:6]
    if final_score >= threshold:
        verdict = "faithful"
    elif final_score >= max(0.0, threshold - MINOR_DRIFT_MARGIN):
        verdict = "minor_drift"
    else:
        verdict = "off_character"
    if unsupported_claims and verdict == "faithful":
        verdict = "minor_drift"

    return FaithfulnessReport(
        score=final_score,
        verdict=verdict,
        unsupported_claims=unsupported_claims,
        checks=checks,
        judge="rule+llm" if judge_used else "rule",
    )


__all__ = ["CHECK_WEIGHTS", "audit_reply"]
