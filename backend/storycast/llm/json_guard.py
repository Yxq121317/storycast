"""Tolerant JSON extraction and repair for LLM replies.

Real models wrap JSON in Markdown fences, prepend "好的，以下是..." and occasionally
emit smart quotes / trailing commas.  This module turns almost-JSON into JSON and
raises :class:`JSONGuardError` when it genuinely cannot.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


class JSONGuardError(ValueError):
    """The reply cannot be coerced into the requested JSON schema."""


def _candidates(text: str) -> list[str]:
    stripped = text.strip()
    candidates = [stripped]
    fence = _FENCE.search(stripped)
    if fence:
        candidates.append(fence.group(1).strip())
    first_brace, last_brace = stripped.find("{"), stripped.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(stripped[first_brace : last_brace + 1])
    first_bracket, last_bracket = stripped.find("["), stripped.rfind("]")
    if first_bracket != -1 and last_bracket > first_bracket:
        candidates.append(stripped[first_bracket : last_bracket + 1])
    return candidates


def _repair(text: str) -> str:
    repaired = (
        text.replace("“", '"')
        .replace("”", '"')
        .replace("‘", "'")
        .replace("’", "'")
        .replace("，", ",")
        .replace("：", ":")
        .replace("：", ":")
    )
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    repaired = re.sub(r"//[^\n]*", "", repaired)
    return repaired


def extract_json(text: str) -> Any:
    """Return the first JSON value found in ``text`` (dict or list)."""
    if not text or not text.strip():
        raise JSONGuardError("empty LLM response")
    for candidate in _candidates(text):
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    for candidate in _candidates(text):
        try:
            return json.loads(_repair(candidate))
        except json.JSONDecodeError:
            continue
    raise JSONGuardError("cannot parse JSON from LLM response")


def compact_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


__all__ = ["JSONGuardError", "compact_json", "extract_json"]
