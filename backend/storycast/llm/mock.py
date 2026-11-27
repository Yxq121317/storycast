"""Offline deterministic Mock provider — the demo/CI safety net.

Feature modules register their task fixtures at import time::

    from ..llm.mock import mock_json

    @mock_json("story_outline")
    def _outline(context: dict) -> dict:
        return {...}   # must satisfy the schema the caller passes

Registration keeps the mock data next to the feature it imitates (no giant central
fixture file to merge-conflict on) while :class:`MockProvider` stays a generic
dispatcher.  ``context`` is exactly the dict passed to ``llm.complete_json(...,
context=...)``, so a handler can vary content by theme / book / page.

Determinism matters: the same context always yields the same content, which is what
makes the pytest suite and the recorded demo reproducible.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from ..config import Settings
from .base import (
    BaseLLMProvider,
    JSONGuardError,
    LLMError,
    LLMResponse,
    LLMUsage,
    Message,
    validate_payload,
)

JsonHandler = Callable[[dict[str, Any]], Any]
TextHandler = Callable[[dict[str, Any]], str]

JSON_HANDLERS: dict[str, JsonHandler] = {}
TEXT_HANDLERS: dict[str, TextHandler] = {}


def mock_json(task: str) -> Callable[[JsonHandler], JsonHandler]:
    """Register a deterministic JSON fixture for ``task``."""

    def decorator(handler: JsonHandler) -> JsonHandler:
        JSON_HANDLERS[task] = handler
        return handler

    return decorator


def mock_text(task: str) -> Callable[[TextHandler], TextHandler]:
    """Register a deterministic plain-text fixture for ``task``."""

    def decorator(handler: TextHandler) -> TextHandler:
        TEXT_HANDLERS[task] = handler
        return handler

    return decorator


def has_json_handler(task: str) -> bool:
    return task in JSON_HANDLERS


def registered_tasks() -> dict[str, list[str]]:
    return {"json": sorted(JSON_HANDLERS), "text": sorted(TEXT_HANDLERS)}


def _generic_text(task: str, context: dict[str, Any]) -> str:
    """Last-resort text for unknown tasks: deterministic and obviously mock data."""
    label = task or "text"
    return f"【离线示例·{label}】这是 StoryCast 的确定性 Mock 输出，用于无网络演示与测试。"


class MockProvider(BaseLLMProvider):
    """Deterministic provider: no network, always schema-valid, always fast."""

    name = "mock"
    mode = "mock"

    def __init__(self, settings: Settings | None = None):
        self.settings = settings
        self.model = "storycast-mock-v1"

    async def complete(
        self,
        messages: list[Message],
        *,
        task: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        context: dict[str, Any] | None = None,
    ) -> LLMResponse:
        ctx = dict(context or {})
        handler = TEXT_HANDLERS.get(task)
        text = handler(ctx) if handler else _generic_text(task, ctx)
        return LLMResponse(
            text=text,
            model=self.model,
            provider=self.name,
            usage=LLMUsage(prompt_tokens=0, completion_tokens=len(text) // 2),
            latency_ms=0,
        )

    async def stream(
        self,
        messages: list[Message],
        *,
        task: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        ctx = dict(context or {})
        handler = TEXT_HANDLERS.get(task)
        text = handler(ctx) if handler else _generic_text(task, ctx)
        # Stream in small chunks so the frontend typing animation is exercised
        # even when the offline mock is used.
        step = 18
        for start in range(0, len(text), step):
            yield text[start : start + step]
            await asyncio.sleep(0)

    async def complete_json(
        self,
        messages: list[Message],
        *,
        task: str = "",
        schema: type | dict[str, Any] | None = None,
        retries: int = 2,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], LLMResponse]:
        ctx = dict(context or {})
        handler = JSON_HANDLERS.get(task)
        if handler is None:
            raise JSONGuardError(
                f"no mock JSON handler registered for task={task!r} "
                f"(registered: {sorted(JSON_HANDLERS)}) — feature module missing an import?"
            )
        try:
            data = handler(ctx)
        except Exception as exc:  # pragma: no cover - fixture bug should be loud
            raise JSONGuardError(f"mock handler for {task!r} failed: {exc}") from exc
        validated = validate_payload(data, schema)
        raw = json.dumps(validated, ensure_ascii=False)
        return validated, LLMResponse(text=raw, provider=self.name, model=self.model, usage=LLMUsage())

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "detail": f"offline mock ({len(JSON_HANDLERS)} json / {len(TEXT_HANDLERS)} text tasks)"}


def require_handler(task: str, provider: BaseLLMProvider) -> None:
    """Fail loudly if the offline mock has no fixture for a task (test helper)."""
    if provider.name == "mock" and task not in JSON_HANDLERS:
        raise LLMError(f"task {task!r} has no mock fixture")


__all__ = [
    "JSON_HANDLERS",
    "MockProvider",
    "TEXT_HANDLERS",
    "has_json_handler",
    "mock_json",
    "mock_text",
    "registered_tasks",
    "require_handler",
]
