"""Interactive page routes (owner: interactive-page pipeline).

Endpoints (contract in ``docs/api.md`` §6):

* ``POST /books/{book_id}/interactive/generate``  LLM writes self-contained HTML/CSS/JS
* ``GET  /books/{book_id}/interactive``           list (newest first)
* ``GET  /interactive/{id}``                      detail
* ``PUT  /interactive/{id}``                      teacher edits / approve
* ``GET  /interactive/{id}/preview``              sandboxed HTML document
* ``POST /interactive/{id}/insert``               attach to a picture-book page

Every endpoint is wrapped in ``tracer.span(kind="interactive")``; the service layer
records the business counters (``interactive.generated`` / ``approved`` / ``inserted``)
the quality dashboard aggregates.  ``LookupError`` from the service is mapped to a
404 with a Chinese detail message.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...interactive import service
from ...llm.registry import AutoProvider
from ...quality.tracer import Tracer
from ...schemas.interactive import (
    GenerateInteractiveRequest,
    InsertInteractiveRequest,
    InteractivePageOut,
    InteractivePreviewOut,
    InteractiveUpdateRequest,
)
from ...storage.db import Storage
from ..deps import get_llm_dep, get_storage_dep, get_tracer_dep

router = APIRouter(tags=["interactive"])


@router.post(
    "/books/{book_id}/interactive/generate",
    response_model=InteractivePageOut,
    status_code=201,
    summary="LLM 生成互动页（沙箱单文件 HTML/JS）",
)
async def generate_interactive(
    book_id: str,
    payload: GenerateInteractiveRequest,
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> InteractivePageOut:
    """Generate one self-contained interactive page for a book/page."""
    try:
        with tracer.span(
            "interactive.generate",
            kind="interactive",
            book_id=book_id,
            provider=str(getattr(llm, "model", "") or ""),
        ) as span:
            span.set("kind", payload.kind).set("page_id", payload.page_id).set("requirement", payload.requirement[:120])
            row = await service.generate_interactive(
                storage,
                llm,
                book_id=book_id,
                kind=payload.kind,
                page_id=payload.page_id,
                requirement=payload.requirement,
                title=payload.title,
            )
            snippets = f"{row.get('html', '')}{row.get('css', '')}{row.get('js', '')}"
            span.set("interactive_id", row["id"]).set("provider", row.get("provider", ""))
            span.set("degraded", bool(row.get("degraded"))).set("chars", len(snippets))
            if row.get("degraded"):
                span.mark_degraded("interactive page rendered from offline template")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return service.interactive_page_out(storage, row)


@router.get(
    "/books/{book_id}/interactive",
    response_model=list[InteractivePageOut],
    summary="绘本的互动页列表",
)
def list_interactive(
    book_id: str,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> list[InteractivePageOut]:
    """List a book's interactive pages (newest first)."""
    try:
        with tracer.span("interactive.list", kind="interactive", book_id=book_id) as span:
            rows = service.list_interactive(storage, book_id)
            span.set("count", len(rows))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    indexes = service.page_index_map(storage, book_id)
    return [service.interactive_page_out(storage, row, page_indexes=indexes) for row in rows]


@router.get("/interactive/{interactive_id}", response_model=InteractivePageOut, summary="互动页详情")
def get_interactive(
    interactive_id: str,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> InteractivePageOut:
    """Return one interactive page by id."""
    try:
        with tracer.span("interactive.get", kind="interactive") as span:
            row = service.get_interactive_row(storage, interactive_id)
            span.set("interactive_id", row["id"]).set("book_id", row.get("book_id", ""))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return service.interactive_page_out(storage, row)


@router.put("/interactive/{interactive_id}", response_model=InteractivePageOut, summary="教师编辑互动页")
def update_interactive(
    interactive_id: str,
    payload: InteractiveUpdateRequest,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> InteractivePageOut:
    """Apply teacher edits or approval to an interactive page."""
    try:
        with tracer.span("interactive.update", kind="interactive") as span:
            span.set("interactive_id", interactive_id)
            row = service.update_interactive(storage, interactive_id, payload.model_dump(exclude_none=True))
            span.set("book_id", row.get("book_id", "")).set("status", row.get("status", ""))
            span.set("approved", row.get("status") == "approved")
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return service.interactive_page_out(storage, row)


@router.get(
    "/interactive/{interactive_id}/preview",
    response_model=InteractivePreviewOut,
    summary="沙箱预览：完整 HTML 文档",
)
def preview_interactive(
    interactive_id: str,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> InteractivePreviewOut:
    """Return the complete HTML document for the sandboxed preview iframe."""
    try:
        with tracer.span("interactive.preview", kind="interactive") as span:
            span.set("interactive_id", interactive_id)
            preview = service.build_preview(storage, interactive_id)
            span.set("bytes", preview.bytes).set("sandbox", preview.sandbox)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return preview


@router.post(
    "/interactive/{interactive_id}/insert",
    response_model=InteractivePageOut,
    summary="把互动页插入/绑定到绘本页",
)
def insert_interactive(
    interactive_id: str,
    payload: InsertInteractiveRequest,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> InteractivePageOut:
    """Bind an interactive page to a picture-book page."""
    try:
        with tracer.span("interactive.insert", kind="interactive") as span:
            span.set("interactive_id", interactive_id).set("page_id", payload.page_id)
            row = service.insert_interactive(storage, interactive_id, payload.page_id)
            span.set("book_id", row.get("book_id", ""))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return service.interactive_page_out(storage, row)


__all__ = ["router"]
