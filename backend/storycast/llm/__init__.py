"""LLM layer: provider contract, OpenAI-compatible adapter, deterministic mock, auto registry."""

from .base import (
    BaseLLMProvider,
    JSONGuardError,
    JSONSchemaError,
    LLMError,
    LLMResponse,
    LLMUsage,
    Message,
    ToolCall,
    validate_payload,
)
from .mock import MockProvider, has_json_handler, mock_json, mock_text, registered_tasks
from .registry import AutoProvider, get_provider, provider_status

__all__ = [
    "AutoProvider",
    "BaseLLMProvider",
    "JSONGuardError",
    "JSONSchemaError",
    "LLMError",
    "LLMResponse",
    "LLMUsage",
    "Message",
    "MockProvider",
    "ToolCall",
    "get_provider",
    "has_json_handler",
    "mock_json",
    "mock_text",
    "provider_status",
    "registered_tasks",
    "validate_payload",
]
