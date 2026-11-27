"""LLM provider contract.

All generation code depends on this interface only, which keeps the product
testable offline: ``MockProvider`` returns deterministic, schema-valid content and
``OpenAICompatProvider`` speaks the OpenAI ``/chat/completions`` protocol (DeepSeek,
DashScope/Qwen, vLLM, Ollama, OpenAI ...).

Task-typed JSON generation is the default; :class:`BaseLLMProvider` implements the
three-line defence against malformed output:

1. prompt-level JSON contract (see :mod:`storycast.prompts.base`),
2. tolerant extraction/repair of the JSON document,
3. Pydantic validation with one corrective retry before raising.

Anything that cannot be validated raises :class:`JSONGuardError`; a provider that
failed on the network raises :class:`LLMError`.  The ``auto`` registry uses that
distinction to fall back to the offline Mock provider.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from .json_guard import JSONGuardError, extract_json

Message = dict[str, str]


class LLMError(RuntimeError):
    """Raised when the provider cannot produce a usable response at all."""


class JSONSchemaError(JSONGuardError):
    """Validation failed and the corrective retry did not fix it."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    model: str = ""
    provider: str = ""
    latency_ms: int = 0
    finish_reason: str = "stop"


def validate_payload(data: Any, schema: type[BaseModel] | dict[str, Any] | None) -> dict[str, Any]:
    """Validate raw JSON against a Pydantic model (or return it unchanged)."""
    if schema is None:
        if not isinstance(data, dict):
            raise JSONGuardError(f"expected a JSON object, got {type(data).__name__}")
        return data
    if isinstance(schema, dict):  # pragma: no cover - JSON-schema path kept for tools
        return data if isinstance(data, dict) else {"value": data}
    if not (isinstance(schema, type) and issubclass(schema, BaseModel)):
        raise JSONGuardError(f"unsupported schema type: {schema!r}")
    if not isinstance(data, dict):
        raise JSONGuardError(f"{schema.__name__} expects a JSON object, got {type(data).__name__}")
    try:
        return schema.model_validate(data).model_dump(mode="json")
    except ValidationError as exc:
        raise JSONGuardError(f"{schema.__name__} validation failed: {exc.errors(include_url=False)}") from exc


class BaseLLMProvider(ABC):
    """Shared JSON-generation pipeline on top of a provider's ``complete``."""

    name: str = "base"
    model: str = ""
    mode: str = "auto"

    @abstractmethod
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
        ...

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        *,
        task: str = "",
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> AsyncIterator[str]:
        ...

    async def complete_json(
        self,
        messages: list[Message],
        *,
        task: str = "",
        schema: type[BaseModel] | dict[str, Any] | None = None,
        retries: int = 2,
        temperature: float | None = None,
        max_tokens: int | None = None,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], LLMResponse]:
        """Generate a schema-valid JSON object, retrying with a repair hint."""
        conversation = list(messages)
        last_error: Exception | None = None
        last_response: LLMResponse | None = None
        for attempt in range(max(1, retries + 1)):
            response = await self.complete(
                conversation,
                task=task,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
                context=context,
            )
            last_response = response
            try:
                data = extract_json(response.text)
                return validate_payload(data, schema), response
            except JSONGuardError as exc:
                last_error = exc
                conversation = list(messages) + [
                    {"role": "assistant", "content": (response.text or "")[:2000]},
                    {
                        "role": "user",
                        "content": (
                            "上一条输出不符合要求：" + str(exc)[:500] + "。"
                            "请只输出一个合法 JSON 对象，不要 Markdown 代码块、不要解释文字，字段必须完整。"
                        ),
                    },
                ]
        raise JSONSchemaError(f"task={task or '?'} JSON failed after retries: {last_error}") from last_error

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _maybe_await(value: Any) -> Any:
        if inspect.isawaitable(value):
            return value
        return value

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "model": self.model, "mode": self.mode, "degraded": False, "reason": ""}


__all__ = [
    "BaseLLMProvider",
    "JSONGuardError",
    "JSONSchemaError",
    "LLMError",
    "LLMResponse",
    "LLMUsage",
    "Message",
    "ToolCall",
    "validate_payload",
]
