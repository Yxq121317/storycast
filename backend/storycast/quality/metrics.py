"""Quality-dashboard aggregation over the persisted data loop.

Every dashboard number is derived from the same SQLite tables the product already
writes (``generation_runs`` / ``pages`` / ``page_versions`` / ``edits`` /
``dialogue_messages`` / ``assets`` / ``interactive_pages``) plus the append-only
``metric_events`` / ``traces`` produced by :mod:`storycast.quality.tracer` — the
dashboard never invents its own bookkeeping.

Design rules
------------
* **An empty database is a valid state**: every count is ``0`` and every ratio is
  ``0.0``.  A ratio whose denominator is zero is defined as ``0`` (never ``NaN``),
  which keeps the JSON contract stable for a fresh install and for tests.
* **One metric, one primary source of truth** (see :data:`METRIC_SOURCES`).
  ``metric_events`` are used only where a row table cannot express the fact (a
  failed image generation never creates an ``assets`` row) or as a latency
  fallback when no business row carries a duration.
* **Ratios are rounded to 4 decimals** so API snapshots are deterministic.
* ``degraded`` is derived from the most recent traces: if the demo fell back to the
  offline Mock provider the dashboard must say so instead of hiding it.
"""

from __future__ import annotations

import json
import logging
import statistics
from datetime import datetime
from typing import Any

from ..config import Settings, get_settings
from ..schemas.common import utc_now
from ..schemas.metrics import (
    AssetMetrics,
    DialogueMetrics,
    InteractiveMetrics,
    MetricsOverview,
    StoryMetrics,
)
from ..storage.db import Storage, get_storage

logger = logging.getLogger("storycast.quality.metrics")

#: ``generation_runs.status`` values that mean "the story finished".
STORY_COMPLETED_STATUSES: frozenset[str] = frozenset({"succeeded", "completed", "done", "ready"})

#: Number of recent traces inspected when deciding whether the demo is degraded.
DEGRADED_TRACE_WINDOW = 50

#: Metric-event names understood by this module (aliases keep the dashboard
#: tolerant of the slightly different names feature teammates may choose).
STORY_LATENCY_EVENTS: tuple[str, ...] = ("story.latency_ms",)
DIALOGUE_LATENCY_EVENTS: tuple[str, ...] = ("dialogue.latency_ms",)
DIALOGUE_FAITHFULNESS_EVENTS: tuple[str, ...] = ("dialogue.faithfulness",)
IMAGE_GENERATED_EVENTS: tuple[str, ...] = ("image.generated", "asset.image_generated")
IMAGE_FAILED_EVENTS: tuple[str, ...] = ("image.error", "image.failed", "asset.image_failed")
IMAGE_LATENCY_EVENTS: tuple[str, ...] = ("image.latency_ms", "asset.image_latency_ms", "image.ms")
CUTOUT_OK_EVENTS: tuple[str, ...] = ("cutout.ok", "cutout.generated", "asset.cutout_ok")
CUTOUT_FAILED_EVENTS: tuple[str, ...] = ("cutout.error", "cutout.failed", "asset.cutout_failed")
INTERACTIVE_FAILED_EVENTS: tuple[str, ...] = ("interactive.error",)
INTERACTIVE_GENERATED_EVENTS: tuple[str, ...] = ("interactive.generated",)

#: Human-readable source map, also reused by ``docs/evaluation.md``.
METRIC_SOURCES: dict[str, str] = {
    "story.runs": "generation_runs WHERE kind='story'",
    "story.completed": "generation_runs.status ∈ {succeeded, completed, done, ready}",
    "story.avg_latency_ms": "metric_events[name=story.latency_ms] → fallback: finished_at - started_at",
    "story.pages_generated": "COUNT(pages)",
    "story.page_review_rate": "pages.status='approved' / COUNT(pages)",
    "story.edit_rate": "DISTINCT(edits.target_id WHERE target_type='page' ∪ page_versions.page_id WHERE source='manual') / COUNT(pages)",
    "story.rewrite_count": "COUNT(page_versions WHERE source='rewrite')",
    "story.continue_count": "COUNT(page_versions WHERE source='continue')",
    "dialogue.messages": "COUNT(dialogue_messages)",
    "dialogue.completion_rate": "sessions with ≥1 role='character' message / COUNT(dialogue_sessions)",
    "dialogue.faithfulness_avg": "AVG(dialogue_messages.faithfulness_json.score) → fallback: metric_events[dialogue.faithfulness]",
    "dialogue.off_character_rate": "role='character' messages with verdict='off_character' (or a failed 人设 check) / role='character' messages",
    "dialogue.avg_latency_ms": "AVG(dialogue_messages.latency_ms) → fallback: metric_events[dialogue.latency_ms]",
    "assets.image_generated": "max(COUNT(assets WHERE kind='character_image'), Σ metric_events[image.generated])",
    "assets.image_success_rate": "image_generated / (image_generated + failed image attempts)",
    "assets.cutout_count": "max(COUNT(assets WHERE kind='cutout'), Σ metric_events[cutout.ok])",
    "assets.cutout_success_rate": "cutout_count / (cutout_count + failed cutout attempts)",
    "assets.avg_generation_ms": "AVG(metric_events[image.latency_ms]) → fallback: AVG(traces.latency_ms of image spans)",
    "interactive.generated": "max(COUNT(interactive_pages), Σ metric_events[interactive.generated])",
    "interactive.approved": "interactive_pages.status='approved'",
    "interactive.inserted": "interactive_pages.page_id != ''",
    "overview.degraded": "any(traces.degraded) within the latest 50 traces",
}


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #


def _ratio(numerator: float, denominator: float) -> float:
    """Return ``numerator / denominator`` clamped to ``[0, 1]``; ``0`` when undefined."""
    if denominator <= 0:
        return 0.0
    return round(min(1.0, max(0.0, float(numerator) / float(denominator))), 4)


def _load_json(value: Any) -> dict[str, Any]:
    """Decode a JSON column that may arrive as ``dict`` (storage) or ``str`` (raw SQL)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _event_sum(storage: Storage, names: tuple[str, ...]) -> float:
    """Sum ``metric_events.value`` for the given event names (``0`` when absent)."""
    placeholders = ", ".join("?" for _ in names)
    row = storage.query_one(
        f"SELECT COALESCE(SUM(value), 0) AS total FROM metric_events WHERE name IN ({placeholders})",
        names,
    )
    return float(row["total"]) if row and row["total"] is not None else 0.0


def _event_avg(storage: Storage, names: tuple[str, ...]) -> float | None:
    """Average ``metric_events.value`` for the given names (``None`` when absent)."""
    placeholders = ", ".join("?" for _ in names)
    row = storage.query_one(
        f"SELECT AVG(value) AS avg FROM metric_events WHERE name IN ({placeholders})",
        names,
    )
    if row is None or row.get("avg") is None:
        return None
    return float(row["avg"])


def _trace_count(storage: Storage, *, kind: str, status: str, name_like: str = "") -> int:
    """Count traces by kind/status, optionally filtered on the span name."""
    sql = "SELECT COUNT(*) AS n FROM traces WHERE kind = ? AND status = ?"
    params: list[Any] = [kind, status]
    if name_like:
        sql += " AND name LIKE ?"
        params.append(f"%{name_like}%")
    row = storage.query_one(sql, params)
    return int(row["n"]) if row else 0


def _iso_delta_ms(start: str, end: str) -> int | None:
    """Milliseconds between two ISO-8601 timestamps (``None`` when incomplete)."""
    if not start or not end:
        return None
    try:
        started = datetime.fromisoformat(start.replace("Z", "+00:00"))
        finished = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return None
    delta = int((finished - started).total_seconds() * 1000)
    return delta if delta >= 0 else None


# --------------------------------------------------------------------------- #
# story
# --------------------------------------------------------------------------- #


def _story_metrics(storage: Storage) -> StoryMetrics:
    runs = storage.query(
        "SELECT status, started_at, finished_at, degraded FROM generation_runs WHERE kind IN ('story', '')"
    )
    total_runs = len(runs)
    completed = sum(1 for run in runs if str(run.get("status", "")) in STORY_COMPLETED_STATUSES)

    latency = _event_avg(storage, STORY_LATENCY_EVENTS)
    if latency is not None:
        avg_latency = int(round(latency))
    else:
        deltas = [
            delta
            for run in runs
            if (delta := _iso_delta_ms(str(run.get("started_at") or ""), str(run.get("finished_at") or ""))) is not None
        ]
        avg_latency = int(round(statistics.fmean(deltas))) if deltas else 0

    pages_total = storage.count("pages")
    approved_pages = storage.count("pages", {"status": "approved"}) if pages_total else 0

    edited_pages: set[str] = set()
    for row in storage.query("SELECT DISTINCT target_id FROM edits WHERE target_type = 'page'"):
        if row.get("target_id"):
            edited_pages.add(str(row["target_id"]))
    for row in storage.query("SELECT DISTINCT page_id FROM page_versions WHERE source = 'manual'"):
        if row.get("page_id"):
            edited_pages.add(str(row["page_id"]))

    rewrite_count = storage.count("page_versions", {"source": "rewrite"})
    continue_count = storage.count("page_versions", {"source": "continue"})

    return StoryMetrics(
        runs=total_runs,
        completed=completed,
        completion_rate=_ratio(completed, total_runs),
        avg_latency_ms=avg_latency,
        pages_generated=pages_total,
        page_review_rate=_ratio(approved_pages, pages_total),
        edit_rate=_ratio(len(edited_pages), pages_total),
        rewrite_count=rewrite_count,
        continue_count=continue_count,
    )


# --------------------------------------------------------------------------- #
# dialogue
# --------------------------------------------------------------------------- #


def _is_off_character(report: dict[str, Any]) -> bool:
    """A message counts as off-character on the verdict or a failed persona check."""
    if not isinstance(report, dict) or not report:
        return False
    if str(report.get("verdict", "")).strip().lower() == "off_character":
        return True
    for check in report.get("checks") or []:
        if not isinstance(check, dict):
            continue
        if check.get("passed") is False and "人设" in str(check.get("name", "")):
            return True
    return False


def _dialogue_metrics(storage: Storage) -> DialogueMetrics:
    sessions = storage.count("dialogue_sessions")
    rows = storage.query("SELECT role, faithfulness_json, latency_ms FROM dialogue_messages")
    messages = len(rows)
    character_rows = [row for row in rows if str(row.get("role", "")) == "character"]

    completed_sessions_row = storage.query_one(
        "SELECT COUNT(DISTINCT session_id) AS n FROM dialogue_messages WHERE role = 'character'"
    )
    completed_sessions = int(completed_sessions_row["n"]) if completed_sessions_row else 0

    scores: list[float] = []
    off_character = 0
    for row in character_rows:
        report = _load_json(row.get("faithfulness_json"))
        if not report:
            continue
        try:
            scores.append(min(1.0, max(0.0, float(report.get("score", 0.0)))))
        except (TypeError, ValueError):
            continue
        if _is_off_character(report):
            off_character += 1

    if scores:
        faithfulness_avg = round(statistics.fmean(scores), 4)
    else:
        event_avg = _event_avg(storage, DIALOGUE_FAITHFULNESS_EVENTS)
        faithfulness_avg = round(min(1.0, max(0.0, event_avg)), 4) if event_avg is not None else 0.0

    if character_rows:
        latencies = [int(row.get("latency_ms") or 0) for row in character_rows if int(row.get("latency_ms") or 0) > 0]
        avg_latency = int(round(statistics.fmean(latencies))) if latencies else 0
    else:
        event_latency = _event_avg(storage, DIALOGUE_LATENCY_EVENTS)
        avg_latency = int(round(event_latency)) if event_latency is not None else 0

    return DialogueMetrics(
        sessions=sessions,
        messages=messages,
        completion_rate=_ratio(completed_sessions, sessions),
        faithfulness_avg=faithfulness_avg,
        off_character_rate=_ratio(off_character, len(character_rows)),
        avg_latency_ms=avg_latency,
    )


# --------------------------------------------------------------------------- #
# assets
# --------------------------------------------------------------------------- #


def _asset_failures(storage: Storage) -> tuple[int, int]:
    """Return ``(image_failures, cutout_failures)`` from traces *or* explicit events.

    Both signals may describe the same failed span, so we take the larger one
    instead of summing them (no double counting, no under-counting either).
    """
    image_failures = max(
        _trace_count(storage, kind="character", status="error", name_like="image"),
        int(round(_event_sum(storage, IMAGE_FAILED_EVENTS))),
    )
    cutout_failures = max(
        _trace_count(storage, kind="character", status="error", name_like="cutout"),
        int(round(_event_sum(storage, CUTOUT_FAILED_EVENTS))),
    )
    return image_failures, cutout_failures


def _asset_metrics(storage: Storage) -> AssetMetrics:
    characters = storage.count("characters")
    image_assets = storage.count("assets", {"kind": "character_image"})
    cutout_assets = storage.count("assets", {"kind": "cutout"})

    image_generated = max(image_assets, int(round(_event_sum(storage, IMAGE_GENERATED_EVENTS))))
    cutout_count = max(cutout_assets, int(round(_event_sum(storage, CUTOUT_OK_EVENTS))))

    image_failures, cutout_failures = _asset_failures(storage)

    latency = _event_avg(storage, IMAGE_LATENCY_EVENTS)
    if latency is not None:
        avg_generation_ms = int(round(latency))
    else:
        row = storage.query_one(
            "SELECT AVG(latency_ms) AS avg FROM traces WHERE kind = 'character' AND name LIKE '%image%'"
        )
        avg_generation_ms = int(round(float(row["avg"]))) if row and row["avg"] is not None else 0

    return AssetMetrics(
        characters=characters,
        image_generated=image_generated,
        image_success_rate=_ratio(image_generated, image_generated + image_failures),
        cutout_count=cutout_count,
        cutout_success_rate=_ratio(cutout_count, cutout_count + cutout_failures),
        avg_generation_ms=avg_generation_ms,
    )


# --------------------------------------------------------------------------- #
# interactive pages
# --------------------------------------------------------------------------- #


def _interactive_metrics(storage: Storage) -> InteractiveMetrics:
    generated = max(
        storage.count("interactive_pages"),
        int(round(_event_sum(storage, INTERACTIVE_GENERATED_EVENTS))),
    )
    approved = storage.count("interactive_pages", {"status": "approved"})
    inserted = len(
        [
            row
            for row in storage.query("SELECT page_id FROM interactive_pages")
            if str(row.get("page_id") or "").strip()
        ]
    )
    failures = _trace_count(storage, kind="interactive", status="error")
    return InteractiveMetrics(
        generated=generated,
        approved=approved,
        inserted=inserted,
        generation_success_rate=_ratio(generated, generated + failures),
    )


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #


def recent_degraded(storage: Storage, limit: int = DEGRADED_TRACE_WINDOW) -> bool:
    """``True`` when any of the most recent traces was recorded in degraded mode."""
    rows = storage.find("traces", order_by="created_at DESC", limit=limit)
    return any(bool(row.get("degraded")) for row in rows)


def compute_overview(
    storage: Storage | None = None,
    settings: Settings | None = None,
    *,
    provider: str = "",
    degraded: bool | None = None,
) -> MetricsOverview:
    """Aggregate :class:`MetricsOverview` from the local database.

    Args:
        storage: repository to read from (defaults to the process singleton).
        settings: settings used only to resolve the default storage.
        provider: provider label shown on the dashboard (e.g. ``deepseek-chat``).
        degraded: forced degrade flag (usually the live provider state).  When
            provided it is OR-ed with the trace-derived flag; when ``None`` only
            the traces decide.
    """
    storage = storage or get_storage(settings or get_settings())
    trace_degraded = recent_degraded(storage)
    is_degraded = trace_degraded if degraded is None else bool(degraded or trace_degraded)
    return MetricsOverview(
        story=_story_metrics(storage),
        dialogue=_dialogue_metrics(storage),
        assets=_asset_metrics(storage),
        interactive=_interactive_metrics(storage),
        provider=provider or "",
        degraded=is_degraded,
        generated_at=utc_now(),
    )


__all__ = [
    "DEGRADED_TRACE_WINDOW",
    "METRIC_SOURCES",
    "STORY_COMPLETED_STATUSES",
    "compute_overview",
    "recent_degraded",
]
