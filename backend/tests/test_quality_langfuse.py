"""Tests for the Langfuse adapter: safe status checks and span mapping.

The offline default (``LANGFUSE_ENABLED=false``) must never touch the network;
the mapping helpers must produce valid Langfuse ingestion objects from a local
trace row so the local dashboard and a real Langfuse project stay equivalent.
"""

from __future__ import annotations

from storycast.config import Settings
from storycast.quality.langfuse import (
    build_ingestion_batch,
    is_langfuse_configured,
    langfuse_enabled,
    langfuse_status,
    span_to_langfuse_generation,
    span_to_langfuse_trace,
)


def _row(**overrides: object) -> dict:
    row = {
        "trace_id": "tr_abc123",
        "name": "story.generate",
        "kind": "story",
        "status": "ok",
        "book_id": "bk_1",
        "latency_ms": 1200,
        "provider": "deepseek-chat",
        "degraded": False,
        "payload_json": {"pages": 8},
        "created_at": "2026-11-25T06:00:00Z",
    }
    row.update(overrides)
    return row


def test_disabled_by_default_never_configured(settings: Settings) -> None:
    offline = settings.with_overrides(
        langfuse_enabled=False,
        langfuse_public_key="",
        langfuse_secret_key="",
    )
    assert offline.langfuse_enabled is False
    status = langfuse_status(offline)
    assert status["enabled"] is False
    assert status["configured"] is False
    assert status["mode"] == "local"
    assert status["checked"] is False
    assert status["reachable"] is None
    assert status["host"] == ""
    assert status["reason"]


def test_enabled_without_keys_stays_local(settings: Settings) -> None:
    overridden = settings.with_overrides(
        langfuse_enabled=True,
        langfuse_public_key="",
        langfuse_secret_key="",
    )
    assert langfuse_enabled(overridden) is False
    status = langfuse_status(overridden)
    assert status["enabled"] is False
    assert status["configured"] is False
    assert "缺少" in status["reason"]


def test_enabled_and_configured_reports_langfuse_mode(settings: Settings) -> None:
    overridden = settings.with_overrides(
        langfuse_enabled=True,
        langfuse_public_key="pk-test",
        langfuse_secret_key="sk-test",
        langfuse_host="http://127.0.0.1:1",
    )
    assert is_langfuse_configured(overridden) is True
    assert langfuse_enabled(overridden) is True
    status = langfuse_status(overridden)  # no probe -> no network I/O
    assert status["enabled"] is True
    assert status["configured"] is True
    assert status["mode"] == "langfuse"
    assert status["host"] == "http://127.0.0.1:1"
    assert status["checked"] is False
    assert status["reachable"] is None


def test_span_to_langfuse_trace_mapping() -> None:
    event = span_to_langfuse_trace(_row())
    assert event["type"] == "trace-create"
    assert event["id"] == "tr_abc123-trace"
    body = event["body"]
    assert body["id"] == "tr_abc123"
    assert body["name"] == "story.generate"
    assert body["output"] == {"pages": 8}
    assert "storycast.story" in body["tags"]
    assert body["metadata"]["provider"] == "deepseek-chat"
    assert body["timestamp"] == "2026-11-25T06:00:00Z"


def test_span_to_langfuse_generation_mapping() -> None:
    event = span_to_langfuse_generation(_row())
    assert event["type"] == "generation-create"
    body = event["body"]
    assert body["traceId"] == "tr_abc123"
    assert body["model"] == "deepseek-chat"
    assert body["level"] == "DEFAULT"
    assert body["metadata"]["latency_ms"] == 1200
    assert body["startTime"] == "2026-11-25T06:00:00Z"
    assert body["endTime"] > body["startTime"]

    failed = span_to_langfuse_generation(_row(status="error", payload_json={"error": "boom"}))
    assert failed["body"]["level"] == "ERROR"
    assert failed["body"]["statusMessage"] == "boom"


def test_build_ingestion_batch_contains_trace_and_generation() -> None:
    batch = build_ingestion_batch([_row(), _row(trace_id="tr_def456", kind="dialogue", name="dialogue.chat")])
    assert len(batch["batch"]) == 4
    assert {item["type"] for item in batch["batch"]} == {"trace-create", "generation-create"}
    assert batch["batch"][2]["body"]["tags"][0] == "storycast.dialogue"
