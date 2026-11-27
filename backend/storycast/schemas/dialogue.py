"""Role-play dialogue contracts (RAG + faithfulness).

Every reply is grounded in retrieved context (character bible, personality profile,
plot history, previous lines) and returns the citations used plus a faithfulness
report, so a teacher can see *why* the character said something and where it
drifted from the setting.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .common import MessageRole


class Citation(BaseModel):
    ref_type: str = Field(description="character / plot / page / prop / line")
    ref_id: str = ""
    quote: str = ""
    score: float = 0.0


class FaithfulnessCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class FaithfulnessReport(BaseModel):
    score: float = Field(ge=0.0, le=1.0, description="0-1 忠实度分数")
    verdict: Literal["faithful", "minor_drift", "off_character"] = "faithful"
    unsupported_claims: list[str] = Field(default_factory=list)
    checks: list[FaithfulnessCheck] = Field(default_factory=list)
    judge: str = Field(default="rule+llm", description="判定来源")


class DialogueSessionCreate(BaseModel):
    character_id: str
    title: str = Field(default="", max_length=80)


class DialogueSessionOut(BaseModel):
    id: str
    book_id: str
    character_id: str
    character_name: str = ""
    avatar_url: str = ""
    title: str = ""
    turn_count: int = 0
    summary: str = ""
    created_at: str
    updated_at: str


class DialogueMessageOut(BaseModel):
    id: str
    session_id: str
    role: MessageRole
    content: str
    citations: list[Citation] = Field(default_factory=list)
    faithfulness: FaithfulnessReport | None = None
    latency_ms: int = 0
    provider: str = ""
    created_at: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=12)
    strict: bool = Field(default=True, description="严格模式：检索不到依据时先追问而不是编造")


class DialogueReply(BaseModel):
    session_id: str
    message: DialogueMessageOut
    citations: list[Citation] = Field(default_factory=list)
    faithfulness: FaithfulnessReport
    provider: str = ""
    degraded: bool = False
    latency_ms: int = 0


class DialogueEvent(BaseModel):
    type: Literal["started", "delta", "citations", "faithfulness", "message", "error", "done"]
    data: dict[str, Any] = Field(default_factory=dict)
    ts: str = ""


class DialogueMemoryOut(BaseModel):
    summary: str = ""
    topics: list[str] = Field(default_factory=list)
    turn_count: int = 0
    last_messages: list[dict[str, Any]] = Field(default_factory=list)
