"""Provider registry + ``auto`` degrade wrapper.

Resolution rules (``LLM_MODE``):

* ``mock``  -> :class:`MockProvider` only (deterministic, offline);
* ``real``  -> the OpenAI-compatible provider only (errors surface);
* ``auto``  -> OpenAI-compatible provider when an API key is configured, wrapped so
  that any network/validation failure transparently retries on the Mock provider
  and marks the response as *degraded* (this is what keeps a live demo alive).

The wrapper is intentionally tiny: providers stay provider-specific, degradation is
one place, and every feature can ask :func:`provider_status` for the badge shown in
the UI ("真实模型 / 已降级离线示例").
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from ..config import Settings, get_settings
from .base import BaseLLMProvider, LLMError, LLMResponse, Message
from .mock import MockProvider

logger = logging.getLogger("storycast.llm.registry")


class AutoProvider(BaseLLMProvider):
    """Primary provider with a deterministic Mock fallback for ``auto`` mode."""

    name = "auto"
    mode = "auto"

    def __init__(self, primary: BaseLLMProvider | None, fallback: BaseLLMProvider, *, mode: str):
        self.primary = primary
        self.fallback = fallback
        self.mode = mode
        self.model = primary.model if primary else fallback.model
        self.degraded = False
        self.last_error = ""

    # -- internal ------------------------------------------------------------

    def _mark_degraded(self, exc: Exception) -> None:
        self.degraded = True
        self.last_error = f"{type(exc).__name__}: {exc}"[:300]
        logger.warning("LLM degraded to offline mock: %s", self.last_error)

    async def _call_primary(self, method: str, *args: Any, **kwargs: Any) -> Any:
        if self.primary is None:
            raise LLMError("no real provider configured")
        return await getattr(self.primary, method)(*args, **kwargs)

    # -- API -----------------------------------------------------------------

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
        if self.mode == "mock" or self.primary is None:
            return await self.fallback.complete(
                messages,
                task=task,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                context=context,
            )
        try:
            return await self.primary.complete(
                messages,
                task=task,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                context=context,
            )
        except Exception as exc:
            self._mark_degraded(exc)
            if self.mode == "real":
                raise
            return await self.fallback.complete(
                messages,
                task=task,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                context=context,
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
        if self.mode == "mock" or self.primary is None:
            async for chunk in self.fallback.stream(
                messages, task=task, temperature=temperature, max_tokens=max_tokens, context=context
            ):
                yield chunk
            return
        try:
            async for chunk in self.primary.stream(
                messages, task=task, temperature=temperature, max_tokens=max_tokens, context=context
            ):
                yield chunk
        except Exception as exc:
            self._mark_degraded(exc)
            if self.mode == "real":
                raise
            async for chunk in self.fallback.stream(
                messages, task=task, temperature=temperature, max_tokens=max_tokens, context=context
            ):
                yield chunk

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
        if self.mode == "mock" or self.primary is None:
            return await self.fallback.complete_json(
                messages,
                task=task,
                schema=schema,
                retries=retries,
                temperature=temperature,
                max_tokens=max_tokens,
                context=context,
            )
        try:
            return await self.primary.complete_json(
                messages,
                task=task,
                schema=schema,
                retries=retries,
                temperature=temperature,
                max_tokens=max_tokens,
                context=context,
            )
        except Exception as exc:
            self._mark_degraded(exc)
            if self.mode == "real":
                raise
            return await self.fallback.complete_json(
                messages,
                task=task,
                schema=schema,
                retries=retries,
                temperature=temperature,
                max_tokens=max_tokens,
                context=context,
            )

    # -- status --------------------------------------------------------------

    def describe(self) -> dict[str, Any]:
        primary_name = self.primary.name if self.primary else "mock"
        return {
            "name": primary_name,
            "model": self.model,
            "mode": self.mode,
            "degraded": self.degraded,
            "reason": self.last_error,
        }

    async def health(self) -> dict[str, Any]:
        if self.mode == "mock" or self.primary is None:
            return {"ok": True, "detail": "offline mock mode"}
        probe = getattr(self.primary, "health", None)
        if probe is None:
            return {"ok": None, "detail": "no health probe"}
        return await probe()


def get_provider(settings: Settings | None = None) -> AutoProvider:
    """Return the configured provider (never fails; degrades to mock)."""
    settings = settings or get_settings()
    mode = (settings.llm_mode or "auto").strip().lower()
    mock = MockProvider(settings)
    primary: BaseLLMProvider | None = None

    if mode != "mock":
        if not (settings.llm_api_key or "").strip():
            if mode == "real":
                logger.warning("LLM_MODE=real but API_KEY is empty; provider will report an error")
            primary = None
        else:
            try:
                from .openai_compat import OpenAICompatProvider

                primary = OpenAICompatProvider(settings)
            except Exception as exc:  # pragma: no cover - import/dep issue
                logger.warning("real provider unavailable (%s); using offline mock", exc)
                primary = None

    if mode == "real" and primary is None:
        raise LLMError("LLM_MODE=real requires a non-empty API_KEY")
    return AutoProvider(primary, mock, mode=mode)


def provider_status(provider: AutoProvider) -> dict[str, Any]:
    return provider.describe()


__all__ = ["AutoProvider", "get_provider", "provider_status"]
