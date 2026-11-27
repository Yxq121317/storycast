"""Langfuse adapter: safe status probe + local-span → Langfuse mapping helpers.

Why this module exists
----------------------
The product requirement names **Langfuse** as the monitoring backbone for story
generation and character dialogue (completion rate + faithfulness).  A demo /
CI machine usually has no Langfuse server, so :mod:`storycast.quality.tracer`
always records every span into the local ``traces`` table (and a JSONL mirror)
and only forwards to Langfuse when it is enabled *and* both API keys are present.
This module provides the supporting pieces around that switch:

* :func:`langfuse_status` — configuration/availability snapshot for health checks
  and the quality dashboard.  It never performs network I/O unless ``probe=True``
  and the sink is fully configured, so the offline default costs nothing.
* :func:`span_to_langfuse_trace`, :func:`span_to_langfuse_generation` and
  :func:`build_ingestion_batch` — map one local trace row (see
  :meth:`storycast.quality.tracer.Tracer.recent`) to Langfuse ingestion API
  objects (``trace-create`` / ``generation-create``).  Keeping the mapping here
  makes the local dashboard and a real Langfuse project read the same semantics.

The functions are intentionally pure and dependency-light: mapping works offline
and is unit-tested without any Langfuse SDK.  When a real project is available,
set ``LANGFUSE_ENABLED=true``, ``LANGFUSE_PUBLIC_KEY``, ``LANGFUSE_SECRET_KEY``
(and optionally ``LANGFUSE_HOST``) and the tracer starts forwarding the same
rows this module maps.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from ..config import Settings, get_settings

logger = logging.getLogger("storycast.quality.langfuse")

#: Local span kind → Langfuse tag used for filtering on the Langfuse dashboard.
KIND_TAGS: dict[str, str] = {
    "story": "storycast.story",
    "character": "storycast.character",
    "dialogue": "storycast.dialogue",
    "interactive": "storycast.interactive",
    "eval": "storycast.eval",
}

#: Trace status → Langfuse observation level.
STATUS_LEVEL: dict[str, str] = {"ok": "DEFAULT", "error": "ERROR", "running": "DEFAULT"}


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


def is_langfuse_configured(settings: Settings | None = None) -> bool:
    """``True`` when host + public key + secret key are all configured."""
    settings = settings or get_settings()
    return bool(settings.langfuse_host and settings.langfuse_public_key and settings.langfuse_secret_key)


def langfuse_enabled(settings: Settings | None = None) -> bool:
    """``True`` when the sink is switched on *and* fully configured."""
    settings = settings or get_settings()
    return bool(settings.langfuse_enabled and is_langfuse_configured(settings))


def langfuse_status(settings: Settings | None = None, *, probe: bool = False) -> dict[str, Any]:
    """Return a JSON-safe Langfuse status snapshot.

    Args:
        settings: runtime settings (defaults to the process settings).
        probe: when ``True`` *and* the sink is enabled/configured, perform one
            short ``GET {host}/api/public/health`` request.  Defaults to ``False``
            so that merely showing the dashboard never touches the network.

    Returns:
        A dict with ``enabled``, ``configured``, ``host``, ``mode``
        (``langfuse``/``local``), ``checked`` (whether a network probe ran),
        ``reachable`` (``True``/``False``/``None``) and a human-readable
        ``reason``.  Missing configuration is a normal, silent fallback.
    """
    settings = settings or get_settings()
    configured = is_langfuse_configured(settings)
    enabled = langfuse_enabled(settings)

    status: dict[str, Any] = {
        "enabled": enabled,
        "configured": configured,
        "host": settings.langfuse_host if enabled else "",
        "mode": "langfuse" if enabled else "local",
        "checked": False,
        "reachable": None,
        "reason": "",
    }
    if not enabled:
        if not settings.langfuse_enabled:
            status["reason"] = "LANGFUSE_ENABLED=false：本地 traces 表 + traces.jsonl 已足够"
        else:
            status["reason"] = "Langfuse 已启用但缺少 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY，继续使用本地追踪"
        return status

    if not probe:
        status["reason"] = "Langfuse 已配置；使用 probe=True 可检查连通性"
        return status

    status["checked"] = True
    try:
        with httpx.Client(timeout=settings.langfuse_timeout_s) as client:
            response = client.get(f"{settings.langfuse_host.rstrip('/')}/api/public/health")
            response.raise_for_status()
        status["reachable"] = True
        status["reason"] = "Langfuse ingestion/health endpoint reachable"
    except httpx.HTTPError as exc:  # pragma: no cover - optional network path
        status["reachable"] = False
        status["reason"] = f"Langfuse 不可达，已降级为本地追踪：{type(exc).__name__}: {exc}"[:300]
        logger.warning("langfuse health probe failed: %s", exc)
    return status


# --------------------------------------------------------------------------- #
# span → Langfuse mapping
# --------------------------------------------------------------------------- #


def _iso_plus_ms(timestamp: str, latency_ms: int) -> str:
    """Add ``latency_ms`` to an ISO-8601 timestamp (``Z``/offset aware)."""
    base = timestamp
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return base
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (parsed + timedelta(milliseconds=max(0, int(latency_ms)))).isoformat()


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    payload = row.get("payload_json")
    return payload if isinstance(payload, dict) else {}


def _common_body(row: dict[str, Any], kind: str) -> dict[str, Any]:
    payload = _payload(row)
    return {
        "traceId": str(row.get("trace_id", "")),
        "name": str(row.get("name", "")),
        "startTime": str(row.get("created_at", "")),
        "endTime": _iso_plus_ms(str(row.get("created_at", "")), int(row.get("latency_ms") or 0)),
        "input": {"book_id": row.get("book_id", ""), "kind": kind},
        "output": payload,
        "metadata": {
            "provider": row.get("provider", ""),
            "degraded": bool(row.get("degraded")),
            "latency_ms": int(row.get("latency_ms") or 0),
            "status": row.get("status", "ok"),
        },
        "tags": [KIND_TAGS.get(kind, "storycast"), "storycast"],
    }


def span_to_langfuse_trace(row: dict[str, Any]) -> dict[str, Any]:
    """Map one local trace row to a Langfuse ``trace-create`` ingestion object.

    The local span model is richer than a Langfuse trace (it owns the payload), so
    the span payload becomes the trace output and the kind becomes a tag.
    """
    kind = str(row.get("kind", "story"))
    payload = _payload(row)
    body = {
        "id": str(row.get("trace_id", "")),
        "name": str(row.get("name", "")),
        "timestamp": str(row.get("created_at", "")),
        "input": {"book_id": row.get("book_id", ""), "kind": kind},
        "output": payload,
        "metadata": {
            "provider": row.get("provider", ""),
            "degraded": bool(row.get("degraded")),
            "latency_ms": int(row.get("latency_ms") or 0),
            "status": row.get("status", "ok"),
        },
        "tags": [KIND_TAGS.get(kind, "storycast"), "storycast"],
    }
    return {
        "id": f"{row.get('trace_id', '')}-trace",
        "type": "trace-create",
        "timestamp": str(row.get("created_at", "")),
        "body": body,
    }


def span_to_langfuse_generation(row: dict[str, Any]) -> dict[str, Any]:
    """Map one local trace row to a Langfuse ``generation-create`` object.

    Story/dialogue spans carry the model/provider and latency, which is exactly
    what Langfuse needs to chart completion rate, latency and faithfulness; the
    span payload (``pages``, ``faithfulness`` ...) is preserved as metadata/output.
    """
    kind = str(row.get("kind", "story"))
    status = str(row.get("status", "ok"))
    body = {
        "id": f"{row.get('trace_id', '')}-generation",
        **_common_body(row, kind),
        "model": row.get("provider", ""),
        "modelParameters": {},
        "level": STATUS_LEVEL.get(status, "DEFAULT"),
        "statusMessage": str(_payload(row).get("error", "")),
    }
    return {
        "id": f"{row.get('trace_id', '')}-generation",
        "type": "generation-create",
        "timestamp": str(row.get("created_at", "")),
        "body": body,
    }


def build_ingestion_batch(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Build the ``{"batch": [...]}`` payload of the Langfuse ingestion API."""
    batch: list[dict[str, Any]] = []
    for row in rows:
        batch.append(span_to_langfuse_trace(row))
        batch.append(span_to_langfuse_generation(row))
    return {"batch": batch}


__all__ = [
    "KIND_TAGS",
    "STATUS_LEVEL",
    "build_ingestion_batch",
    "is_langfuse_configured",
    "langfuse_enabled",
    "langfuse_status",
    "span_to_langfuse_generation",
    "span_to_langfuse_trace",
]
