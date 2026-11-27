"""Shared primitives: id helpers, enums-as-literals, health/error payloads.

Every persisted row carries string ids (``pg_...``, ``ch_...`` ...) and ISO-8601
UTC timestamps so that the SQLite demo database stays human-readable during a
review/demo, and the frontend never has to format timestamps itself.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

# --- state machine -----------------------------------------------------------

PageStatus = Literal["pending", "reviewing", "approved"]
BookStatus = Literal["draft", "generating", "reviewing", "ready"]
PromptStatus = Literal["draft", "confirmed"]
GenerationStatus = Literal["running", "succeeded", "failed", "cancelled"]

# character_image: 角色展示图（AIGC 产出）
# cutout:          透明底抠图素材
# illustration:    绘本页插画
# narration:       按页/按角色合成的配音（动态绘本视频与放映厅使用）
# page_video:      页插画生成的 3-5 秒无声循环视频（图生视频 / 本地动效）
# prop_image:      道具展示图
AssetKind = Literal[
    "character_image", "cutout", "illustration", "narration", "page_video", "prop_image", "cover"
]
OwnerType = Literal["character", "prop", "page", "book"]
MessageRole = Literal["user", "character", "system"]
CharacterSource = Literal["llm_extract", "vision_extract", "manual", "seed"]


def new_id(prefix: str) -> str:
    """Return a short, readable, collision-safe identifier."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def utc_now() -> str:
    """ISO-8601 UTC timestamp with a ``Z`` suffix (lexicographically sortable)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# --- infrastructure payloads -------------------------------------------------


class ErrorOut(BaseModel):
    code: str = Field(default="error", description="机器可读错误码")
    detail: str = Field(description="面向用户的错误说明")
    request_id: str | None = Field(default=None, description="可选请求追踪 id")


class ProviderInfo(BaseModel):
    name: str = Field(description="llm provider: openai_compat / mock / auto")
    model: str = ""
    mode: str = Field(default="auto", description="auto / real / mock")
    degraded: bool = Field(default=False, description="真实调用失败后是否已降级到离线 Mock")
    reason: str = ""


class UploadOut(BaseModel):
    id: str
    url: str
    mime: str = "image/png"
    bytes: int = 0
    width: int = 0
    height: int = 0
    created_at: str = ""


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    app: str = "StoryCast"
    version: str = "0.1.0"
    llm: ProviderInfo
    image: ProviderInfo
    embedding: ProviderInfo
    db_path: str
    offline: bool
    checks: dict[str, str] = Field(default_factory=dict, description="各依赖自检结果")
