"""Deterministic offline fixture for the ``interactive_page`` LLM task.

The mock provider is the demo/CI safety net: it must return a *schema-valid* reply
that is also a genuinely playable page, not a placeholder.  Instead of duplicating
markup here, the fixture renders the same offline template library the generator
falls back to (:mod:`storycast.interactive.templates`), parameterised by the page
context the real prompt would have received.  That keeps template behaviour, mock
behaviour and degraded behaviour identical — one thing to test, one thing to fix.

Registration happens as an import side effect; ``storycast/mocks.py`` imports this
module at application startup and the pytest suite imports it through the app.
"""

from __future__ import annotations

from typing import Any

from ..llm.mock import mock_json
from . import templates

_KIND_LABELS = {
    "tap": "点击角色",
    "drag": "拖拽落叶",
    "quiz": "三选一问答",
    "sort": "大小排序",
    "reveal": "翻牌发现",
    "paint": "自由涂色",
}


@mock_json("interactive_page")
def interactive_page_fixture(context: dict[str, Any]) -> dict[str, Any]:
    """Return a playable page for the requested ``kind`` from the page context."""
    kind = str(context.get("kind") or "tap").strip()
    if kind not in templates.TEMPLATE_KINDS:
        kind = "tap"
    page_title = str(context.get("page_title") or "").strip()
    book_title = str(context.get("book_title") or "").strip()
    title = page_title or book_title
    text = str(context.get("text") or "")
    names = [str(name) for name in (context.get("character_names") or []) if str(name).strip()]
    hint = str(context.get("interaction_hint") or "")
    requirement = str(context.get("requirement") or "")
    parts = templates.render(
        kind,
        title=title,
        text=text,
        character_names=names,
        interaction_hint=hint,
        requirement=requirement,
    )
    payload = parts.as_payload()
    payload["description"] = f"{_KIND_LABELS.get(kind, '互动页')}：{payload['description']}"[:300]
    return payload


__all__ = ["interactive_page_fixture"]
