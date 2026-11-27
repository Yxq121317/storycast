"""Metrics / traces / evaluation routes (owner: quality & training).

Endpoints (contract in ``docs/api.md`` §7):

* ``GET  /metrics/overview``    quality dashboard numbers
* ``GET  /metrics/traces``      recent spans (local store, mirrors Langfuse)
* ``GET  /metrics/eval/latest`` latest golden-set evaluation report
* ``POST /metrics/eval/run``    run the evaluation on demand

Everything reads through the app-bound dependencies (``get_storage_dep`` /
``get_tracer_dep`` / ``get_llm_dep``) so the isolated test app and the real app
behave identically.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ...config import Settings
from ...llm.registry import AutoProvider, get_provider
from ...mapping import trace_out
from ...quality.evaluator import load_latest_report, run_evaluation
from ...quality.metrics import compute_overview
from ...quality.tracer import Tracer
from ...schemas.metrics import EvalReport, MetricsOverview, TraceOut
from ...storage.db import Storage
from ..deps import get_app_settings, get_llm_dep, get_storage_dep, get_tracer_dep

router = APIRouter(tags=["metrics"])

#: Trace ``kind`` values documented in ``docs/contracts.md`` §4.
VALID_TRACE_KINDS: frozenset[str] = frozenset({"story", "character", "dialogue", "interactive", "eval"})


class EvalRunRequest(BaseModel):
    """Body of ``POST /metrics/eval/run`` (both fields optional)."""

    dataset: str = Field(default="all", description="评测集：all / story / dialogue")
    provider: str = Field(default="", description="留空使用当前 provider；传 mock 强制离线确定性基线")


@router.get("/metrics/overview", response_model=MetricsOverview)
def get_metrics_overview(
    settings: Settings = Depends(get_app_settings),
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
) -> MetricsOverview:
    """Aggregate story/dialogue/assets/interactive metrics from the local data loop."""
    status = llm.describe()
    provider = str(status.get("model") or status.get("name") or "")
    return compute_overview(
        storage,
        settings,
        provider=provider,
        degraded=bool(status.get("degraded")),
    )


@router.get("/metrics/traces", response_model=list[TraceOut])
def get_metrics_traces(
    kind: str = Query(default="", description="过滤 kind：story/character/dialogue/interactive/eval"),
    limit: int = Query(default=50, ge=1, le=500, description="最近 N 条"),
    tracer: Tracer = Depends(get_tracer_dep),
) -> list[TraceOut]:
    """Recent spans from the local trace store (the same rows mirrored to Langfuse)."""
    requested = (kind or "").strip()
    if requested and requested not in VALID_TRACE_KINDS:
        raise ValueError(f"unknown trace kind {requested!r}; expected one of {sorted(VALID_TRACE_KINDS)}")
    return [trace_out(row) for row in tracer.recent(limit=limit, kind=requested)]


@router.get("/metrics/eval/latest", response_model=EvalReport)
def get_latest_eval(storage: Storage = Depends(get_storage_dep)) -> EvalReport:
    """Return the most recent evaluation report (404 before the first run)."""
    report = load_latest_report(storage)
    if report is None:
        raise HTTPException(404, detail="还没有评测报告，请先调用 POST /api/metrics/eval/run")
    return report


@router.post("/metrics/eval/run", response_model=EvalReport)
async def run_metrics_eval(
    payload: EvalRunRequest | None = None,
    settings: Settings = Depends(get_app_settings),
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
) -> EvalReport:
    """Run the golden-set evaluation (blocking work off-loaded to a worker thread)."""
    request = payload or EvalRunRequest()
    dataset = (request.dataset or "all").strip().lower()
    if dataset not in {"all", "story", "dialogue"}:
        raise ValueError(f"unknown eval dataset {dataset!r}; expected all / story / dialogue")

    requested_provider = (request.provider or "").strip().lower()
    if requested_provider and requested_provider not in {"mock", "current"}:
        raise ValueError(f"unknown eval provider {requested_provider!r}; expected mock / current")
    provider = (
        get_provider(settings.with_overrides(llm_mode="mock"))
        if requested_provider == "mock"
        else llm
    )

    return await asyncio.to_thread(
        run_evaluation,
        settings=settings,
        storage=storage,
        provider=provider,
        dataset=dataset,
    )


__all__ = ["EvalRunRequest", "router"]
