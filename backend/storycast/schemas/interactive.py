"""Interactive page contracts: LLM writes a self-contained HTML/CSS/JS snippet.

Pages are rendered in a sandboxed iframe (``sandbox="allow-scripts"``) so teacher
preview never touches the app origin.  The generator is constrained to a tiny,
dependency-free runtime (no external URLs, no network) which is also what the
offline template library produces.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

InteractiveKind = Literal["tap", "drag", "quiz", "sort", "reveal", "paint"]


class GenerateInteractiveRequest(BaseModel):
    page_id: str = Field(default="", description="关联的绘本页（可留空则为整本书生成）")
    kind: InteractiveKind = Field(default="tap", description="互动类型")
    requirement: str = Field(default="", max_length=600, description="教师补充要求")
    title: str = Field(default="", max_length=80)


class InteractivePageOut(BaseModel):
    id: str
    book_id: str
    page_id: str = ""
    page_index: int = 0
    title: str
    kind: InteractiveKind = "tap"
    description: str = ""
    html: str = ""
    css: str = ""
    js: str = ""
    status: Literal["draft", "approved"] = "draft"
    provider: str = ""
    degraded: bool = False
    created_at: str
    updated_at: str


class InteractiveUpdateRequest(BaseModel):
    title: str | None = None
    html: str | None = None
    css: str | None = None
    js: str | None = None
    status: Literal["draft", "approved"] | None = None


class InsertInteractiveRequest(BaseModel):
    page_id: str


class InteractivePreviewOut(BaseModel):
    id: str
    document: str = Field(description="完整可嵌入 iframe 的 HTML 文档")
    sandbox: str = "allow-scripts"
    bytes: int = 0
