"""Metrics / trace / evaluation contracts for the quality dashboard."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class StoryMetrics(BaseModel):
    runs: int = 0
    completed: int = 0
    completion_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    avg_latency_ms: int = 0
    pages_generated: int = 0
    page_review_rate: float = Field(default=0.0, description="已预审页数 / 总页数")
    edit_rate: float = Field(default=0.0, description="教师手动修改页数 / 总页数")
    rewrite_count: int = 0
    continue_count: int = 0


class DialogueMetrics(BaseModel):
    sessions: int = 0
    messages: int = 0
    completion_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    faithfulness_avg: float = Field(default=0.0, ge=0.0, le=1.0)
    off_character_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    avg_latency_ms: int = 0


class AssetMetrics(BaseModel):
    characters: int = 0
    image_generated: int = 0
    image_success_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    cutout_count: int = 0
    cutout_success_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    avg_generation_ms: int = 0


class InteractiveMetrics(BaseModel):
    generated: int = 0
    approved: int = 0
    inserted: int = 0
    generation_success_rate: float = Field(default=0.0, ge=0.0, le=1.0)


class MetricsOverview(BaseModel):
    story: StoryMetrics = Field(default_factory=StoryMetrics)
    dialogue: DialogueMetrics = Field(default_factory=DialogueMetrics)
    assets: AssetMetrics = Field(default_factory=AssetMetrics)
    interactive: InteractiveMetrics = Field(default_factory=InteractiveMetrics)
    provider: str = "mock"
    degraded: bool = False
    generated_at: str = ""


class TraceOut(BaseModel):
    trace_id: str
    name: str
    kind: str = Field(description="story / dialogue / character / interactive / eval")
    status: Literal["ok", "error", "running"] = "ok"
    book_id: str = ""
    latency_ms: int = 0
    provider: str = ""
    degraded: bool = False
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class EvalMetric(BaseModel):
    name: str
    value: float
    detail: str = ""


class EvalReport(BaseModel):
    run_id: str
    dataset: str = ""
    provider: str = ""
    metrics: list[EvalMetric] = Field(default_factory=list)
    cases: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = ""


class TrainingDatasetReport(BaseModel):
    path: str
    cases: int = 0
    long_tail_cases: int = Field(default=0, description="漏角色/角色合并等长尾样本数")
    labels: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
