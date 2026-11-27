"""OpenAI-compatible chat provider (DeepSeek / DashScope Qwen / vLLM / Ollama / OpenAI).

Only ``/chat/completions`` is used, so one implementation covers every endpoint the
team actually runs.  Supports SSE token streaming, JSON mode and one bounded retry
for transient failures.  Timeouts/HTTP errors are translated into :class:`LLMError`
so the ``auto`` registry can degrade to the Mock provider instead of hanging the
request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..config import Settings
from .base import BaseLLMProvider, LLMError, LLMResponse, LLMUsage, Message

logger = logging.getLogger("storycast.llm.openai_compat")


class OpenAICompatProvider(BaseLLMProvider):
    name = "openai_compat"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = (settings.llm_base_url or "").rstrip("/")
        self.model = settings.llm_model or "deepseek-chat"
        self.api_key = settings.llm_api_key
        self.mode = settings.llm_mode
        self.timeout_s = settings.llm_timeout_s
        self._client: httpx.AsyncClient | None = None

    # -- plumbing ------------------------------------------------------------

    def _endpoint(self) -> str:
        base = self.base_url
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_s, connect=15.0))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    def _payload(
        self,
        messages: list[Message],
        *,
        temperature: float | None,
        max_tokens: int | None,
        json_mode: bool,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.settings.llm_temperature if temperature is None else temperature,
            "max_tokens": self.settings.llm_max_tokens if max_tokens is None else max_tokens,
            "stream": stream,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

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
        started = time.perf_counter()
        payload = self._payload(
            messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode, stream=False
        )
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                response = await self.client().post(self._endpoint(), headers=self._headers(), json=payload)
                if response.status_code in {429, 500, 502, 503, 504} and attempt == 0:
                    await asyncio.sleep(0.8)
                    continue
                response.raise_for_status()
                body = response.json()
                choice = (body.get("choices") or [{}])[0]
                message = choice.get("message") or {}
                usage = body.get("usage") or {}
                return LLMResponse(
                    text=message.get("content") or "",
                    model=body.get("model") or self.model,
                    provider=self.name,
                    usage=LLMUsage(
                        prompt_tokens=int(usage.get("prompt_tokens") or 0),
                        completion_tokens=int(usage.get("completion_tokens") or 0),
                    ),
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    finish_reason=choice.get("finish_reason") or "stop",
                )
            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
        logger.warning("LLM call failed: task=%s endpoint=%s error=%s", task, self._endpoint(), last_error)
        raise LLMError(f"{self.name} request failed: {last_error}") from last_error

    async def stream(
        self,
        messages: list[Message],
        *,
        task: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        payload = self._payload(
            messages, temperature=temperature, max_tokens=max_tokens, json_mode=False, stream=True
        )
        try:
            async with self.client().stream(
                "POST", self._endpoint(), headers=self._headers(), json=payload
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        yield delta
        except httpx.HTTPError as exc:
            raise LLMError(f"{self.name} stream failed: {exc}") from exc

    async def health(self) -> dict[str, Any]:
        """Cheap liveness probe used by /api/health (1 token, no retry)."""
        try:
            response = await self.client().post(
                self._endpoint(),
                headers=self._headers(),
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": "ping"}],
                    "max_tokens": 1,
                    "stream": False,
                },
                timeout=8.0,
            )
            return {"ok": response.status_code < 400, "detail": f"HTTP {response.status_code}"}
        except httpx.HTTPError as exc:
            return {"ok": False, "detail": str(exc)[:200]}


__all__ = ["OpenAICompatProvider"]
