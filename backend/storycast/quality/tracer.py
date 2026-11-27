"""Observability: local trace store (always on) + optional Langfuse sink.

The requirement named Langfuse as the monitoring backbone for story generation and
character dialogue (completion rate + faithfulness).  A demo machine may not run a
Langfuse server, so this module keeps the same span model locally — every span is
written to the ``traces`` table and an append-only JSONL file — and *also* ships to
Langfuse through its ingestion API when ``LANGFUSE_ENABLED`` and keys are present.
The dashboard therefore works either way, and switching to a real Langfuse project
is configuration-only.

Usage::

    with tracer.span("story.generate", kind="story", book_id=book_id) as span:
        span.set("pages", 8)
        ...
        span.mark_degraded()

The context manager records status/latency and never raises from the tracing path.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings, get_settings
from ..schemas.common import new_id, utc_now
from ..storage.db import Storage, get_storage

logger = logging.getLogger("storycast.quality.tracer")


@dataclass
class Span:
    """Mutable span payload populated by the caller inside the context manager."""

    trace_id: str
    name: str
    kind: str
    book_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    provider: str = ""

    def set(self, key: str, value: Any) -> "Span":
        self.payload[key] = value
        return self

    def update(self, **values: Any) -> "Span":
        self.payload.update(values)
        return self

    def mark_degraded(self, reason: str = "") -> "Span":
        self.degraded = True
        if reason:
            self.payload["degraded_reason"] = reason[:300]
        return self

    def count(self, key: str, amount: int = 1) -> "Span":
        self.payload[key] = int(self.payload.get(key, 0)) + amount
        return self


class Tracer:
    """Local span recorder with an optional Langfuse forwarding sink."""

    def __init__(self, settings: Settings | None = None, storage: Storage | None = None):
        self.settings = settings or get_settings()
        self.storage = storage or get_storage(self.settings)
        self.langfuse_enabled = bool(
            self.settings.langfuse_enabled
            and self.settings.langfuse_public_key
            and self.settings.langfuse_secret_key
        )
        self._lock = threading.Lock()
        self._langfuse_failures = 0

    # -- public API ----------------------------------------------------------

    @contextmanager
    def span(
        self,
        name: str,
        *,
        kind: str = "story",
        book_id: str = "",
        provider: str = "",
        payload: dict[str, Any] | None = None,
    ) -> Iterator[Span]:
        span = Span(trace_id=new_id("tr"), name=name, kind=kind, book_id=book_id, provider=provider)
        if payload:
            span.payload.update(payload)
        started = time.perf_counter()
        status = "ok"
        error = ""
        try:
            yield span
        except Exception as exc:
            status = "error"
            error = f"{type(exc).__name__}: {exc}"[:500]
            raise
        finally:
            latency_ms = int((time.perf_counter() - started) * 1000)
            try:
                self._persist(span, status, latency_ms, error)
            except Exception:  # pragma: no cover - tracing must never break the request
                logger.warning("trace persist failed", exc_info=True)

    def record(
        self,
        name: str,
        *,
        kind: str = "story",
        book_id: str = "",
        provider: str = "",
        latency_ms: int = 0,
        status: str = "ok",
        degraded: bool = False,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a span that was measured elsewhere (e.g. an image API call)."""
        span = Span(
            trace_id=new_id("tr"),
            name=name,
            kind=kind,
            book_id=book_id,
            provider=provider,
            degraded=degraded,
            payload=dict(payload or {}),
        )
        self._persist(span, status, latency_ms, "")
        return {"trace_id": span.trace_id, "name": name}

    def recent(self, limit: int = 50, kind: str = "") -> list[dict[str, Any]]:
        where = {"kind": kind} if kind else None
        return self.storage.find("traces", where, order_by="created_at DESC", limit=limit)

    # -- persistence ---------------------------------------------------------

    def _persist(self, span: Span, status: str, latency_ms: int, error: str) -> None:
        row = {
            "trace_id": span.trace_id,
            "name": span.name,
            "kind": span.kind,
            "status": status,
            "book_id": span.book_id,
            "latency_ms": latency_ms,
            "provider": span.provider,
            "degraded": span.degraded,
            "payload_json": {**span.payload, **({"error": error} if error else {})},
            "created_at": utc_now(),
        }
        with self._lock:
            self.storage.insert("traces", row)
            self._append_jsonl(row)
            if self.langfuse_enabled:
                self._forward_langfuse(row, status, latency_ms)
        self._record_metric_events(span, status, latency_ms)

    def _append_jsonl(self, row: dict[str, Any]) -> None:
        try:
            self.settings.trace_dir.mkdir(parents=True, exist_ok=True)
            path = self.settings.trace_dir / "traces.jsonl"
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:  # pragma: no cover - disk full / permissions
            logger.debug("trace jsonl append failed", exc_info=True)

    def _record_metric_events(self, span: Span, status: str, latency_ms: int) -> None:
        """Emit low-level counters the dashboard aggregates (cheap, one insert each)."""
        events: list[tuple[str, float]] = [(f"{span.kind}.span", 1.0)]
        if status == "error":
            events.append((f"{span.kind}.error", 1.0))
        if span.degraded:
            events.append((f"{span.kind}.degraded", 1.0))
        if span.kind == "story":
            pages = span.payload.get("pages")
            if isinstance(pages, int) and pages > 0:
                events.append(("story.pages", float(pages)))
        if span.kind == "dialogue" and "faithfulness" in span.payload:
            try:
                events.append(("dialogue.faithfulness", float(span.payload["faithfulness"])))
            except (TypeError, ValueError):
                pass
        events.append((f"{span.kind}.latency_ms", float(latency_ms)))
        try:
            for name, value in events:
                self.storage.insert(
                    "metric_events",
                    {
                        "name": name,
                        "value": value,
                        "book_id": span.book_id,
                        "labels_json": {"provider": span.provider, "status": status},
                        "created_at": utc_now(),
                    },
                )
        except Exception:  # pragma: no cover
            logger.debug("metric events insert failed", exc_info=True)

    # -- Langfuse ------------------------------------------------------------

    def _forward_langfuse(self, row: dict[str, Any], status: str, latency_ms: int) -> None:
        """Fire-and-forget ingestion (never blocks the request path)."""
        thread = threading.Thread(
            target=self._post_langfuse,
            args=(row, status, latency_ms),
            name="langfuse-forward",
            daemon=True,
        )
        thread.start()

    def _post_langfuse(self, row: dict[str, Any], status: str, latency_ms: int) -> None:
        host = (self.settings.langfuse_host or "").rstrip("/")
        if not host or not self.langfuse_enabled:
            return
        now = datetime.now(timezone.utc).isoformat()
        trace_id = row["trace_id"]
        batch = [
            {
                "id": f"{trace_id}-trace",
                "type": "trace-create",
                "timestamp": now,
                "body": {
                    "id": trace_id,
                    "name": row["name"],
                    "timestamp": now,
                    "input": {"book_id": row["book_id"], "kind": row["kind"]},
                    "output": row["payload_json"],
                    "metadata": {"provider": row["provider"], "degraded": row["degraded"]},
                    "tags": [row["kind"], "storycast"],
                },
            },
            {
                "id": f"{trace_id}-span",
                "type": "span-create",
                "timestamp": now,
                "body": {
                    "id": f"{trace_id}-span",
                    "traceId": trace_id,
                    "name": row["name"],
                    "startTime": now,
                    "endTime": now,
                    "level": "ERROR" if status == "error" else "DEFAULT",
                    "statusMessage": row["payload_json"].get("error", ""),
                    "metadata": {"latency_ms": latency_ms},
                },
            },
        ]
        try:
            with httpx.Client(timeout=self.settings.langfuse_timeout_s) as client:
                response = client.post(
                    f"{host}/api/public/ingestion",
                    json={"batch": batch},
                    auth=(self.settings.langfuse_public_key, self.settings.langfuse_secret_key),
                )
                response.raise_for_status()
                self._langfuse_failures = 0
        except httpx.HTTPError as exc:  # pragma: no cover - optional sink
            self._langfuse_failures += 1
            if self._langfuse_failures == 3:
                # Circuit breaker: a missing Langfuse server must not spawn a doomed
                # forwarding thread for every span during a demo.
                logger.warning(
                    "Langfuse unreachable 3 times (%s); disabling remote trace forwarding for this process",
                    exc,
                )
                self.langfuse_enabled = False
            else:
                logger.debug("langfuse forward failed: %s", exc)


_TRACER: Tracer | None = None


def get_tracer(settings: Settings | None = None) -> Tracer:
    global _TRACER
    settings = settings or get_settings()
    if _TRACER is None or _TRACER.settings.db_path != settings.db_path:
        _TRACER = Tracer(settings, get_storage(settings))
    return _TRACER


def reset_tracer() -> None:
    global _TRACER
    _TRACER = None


__all__ = ["Span", "Tracer", "get_tracer", "reset_tracer"]
