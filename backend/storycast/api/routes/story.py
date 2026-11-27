"""Story generation routes (owner: story pipeline).

Endpoints (contract in ``docs/api.md`` §3):

* ``POST /books/{book_id}/generate``  SSE: outline -> pages -> memory -> book_ready
* ``GET  /pages/{page_id}``           single page
* ``PUT  /pages/{page_id}``           manual edit (version + edits + optimistic lock)
* ``POST /pages/{page_id}/approve``   approve/reject one page (pre-review loop)
* ``POST /pages/{page_id}/rewrite``   LLM rewrite with a teacher instruction
* ``POST /pages/{page_id}/continue``  LLM continuation (new pages after this one)
* ``GET  /pages/{page_id}/versions``  version history
* ``POST /pages/{page_id}/rollback``  roll back to a version (creates a new version)
* ``GET  /books/{book_id}/runs``      generation run history

The optimistic lock on ``PUT /pages/{id}`` accepts the expected version either as the
``version``/``expected_version`` query parameter, as ``If-Match``, or as an extra JSON
field; stale writes raise the storage ``ConcurrencyError`` which ``api.app`` maps to
HTTP 409 ``version_conflict``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ...config import Settings
from ...llm.registry import AutoProvider
from ...mapping import page_out, page_version_out
from ...quality.tracer import Tracer
from ...schemas.course import BookOut, PageOut, PageUpdate, PageVersionOut
from ...schemas.story import (
    GenerateStoryRequest,
    PageContinueRequest,
    PageReviewRequest,
    PageRewriteRequest,
    StoryReviewOut,
    StoryRunOut,
)
from ...storage.db import Storage
from ...story import orchestrator, service
from ..deps import get_app_settings, get_llm_dep, get_storage_dep, get_tracer_dep
from ..sse import sse_response

router = APIRouter(tags=["story"])


# --- request / response models local to the story routes ---------------------
# (the shared schemas own the resource contracts; these wrappers only exist because
#  the version-lock field and the rewrite/continue envelopes are endpoint-specific)


class PageUpdateRequest(PageUpdate):
    """Page edit payload + optional inline optimistic-lock version."""

    version: int | None = Field(default=None, ge=1, description="期望版本（乐观锁）")
    expected_version: int | None = Field(default=None, ge=1, description="期望版本（乐观锁，别名）")


class PageRollbackRequest(BaseModel):
    version: int = Field(ge=1, description="要回滚到的历史版本号")


class PageRewriteOut(BaseModel):
    page: PageOut
    version: int = Field(description="改写产生的新版本号")
    provider: str = ""
    degraded: bool = False


class PageContinueOut(BaseModel):
    pages: list[PageOut] = Field(default_factory=list, description="本次续写新生成的页")
    book: BookOut
    provider: str = ""
    degraded: bool = False


def _not_found(exc: service.NotFoundError) -> HTTPException:
    return HTTPException(status_code=404, detail=str(exc) or "资源不存在")


def _expected_version(
    request: Request,
    payload: PageUpdateRequest,
    version: int | None,
    expected_version: int | None,
) -> int | None:
    """Resolve the optimistic-lock version from query / body / ``If-Match``."""
    for candidate in (expected_version, version, payload.expected_version, payload.version):
        if candidate is not None:
            return int(candidate)
    header = (request.headers.get("if-match") or "").strip()
    if header.startswith("W/"):
        header = header[2:].strip()
    header = header.strip('"')
    if header.isdigit():
        return int(header)
    return None


# --- generation (SSE) --------------------------------------------------------


@router.post(
    "/books/{book_id}/generate",
    summary="生成绘本（SSE：大纲→逐页→跨页记忆→可选逐页预审）",
    response_class=StreamingResponse,
)
async def generate_story(
    book_id: str,
    payload: GenerateStoryRequest,
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
    tracer: Tracer = Depends(get_tracer_dep),
    settings: Settings = Depends(get_app_settings),
) -> StreamingResponse:
    """Start (or resume) story generation and stream progress frames."""
    book = storage.get("books", book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    course = storage.get("courses", str(book.get("course_id") or "")) or {}
    # Invalid status/page count raises ValueError -> 400 validation_error (api.app).
    page_count = orchestrator.validate_generation_request(
        book, payload, max_page_count=settings.max_page_count
    )
    events = orchestrator.generate_story_events(
        storage=storage,
        llm=llm,
        tracer=tracer,
        book=book,
        course=dict(course),
        payload=payload,
        page_count=page_count,
    )
    return sse_response(events)


# --- page operations ---------------------------------------------------------


@router.get("/pages/{page_id}", response_model=PageOut, summary="单页详情")
def get_page(page_id: str, storage: Storage = Depends(get_storage_dep)) -> PageOut:
    try:
        return page_out(service.get_page(storage, page_id))
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc


@router.put("/pages/{page_id}", response_model=PageOut, summary="教师修改单页（版本 +1、写 edits、乐观锁）")
def update_page(
    page_id: str,
    payload: PageUpdateRequest,
    request: Request,
    version: int | None = Query(default=None, ge=1, description="期望版本（乐观锁）"),
    expected_version: int | None = Query(default=None, ge=1, description="期望版本（乐观锁，别名）"),
    storage: Storage = Depends(get_storage_dep),
) -> PageOut:
    """Patch a page; every change creates a new version and ``edits`` rows."""
    patch = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if key not in {"version", "expected_version"} and value is not None
    }
    try:
        row = service.update_page(
            storage, page_id, patch, _expected_version(request, payload, version, expected_version)
        )
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc
    return page_out(row)


@router.post("/pages/{page_id}/approve", response_model=StoryReviewOut, summary="单页预审通过/退回")
def approve_page(
    page_id: str,
    payload: PageReviewRequest,
    storage: Storage = Depends(get_storage_dep),
) -> StoryReviewOut:
    """Approve or reject one page; all-approved flips the book to ``ready``."""
    try:
        return service.approve_page(storage, page_id, payload.approved, payload.note)
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc


@router.post("/pages/{page_id}/rewrite", response_model=PageRewriteOut, summary="按老师要求改写本页")
async def rewrite_page(
    page_id: str,
    payload: PageRewriteRequest,
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
    tracer: Tracer = Depends(get_tracer_dep),
) -> PageRewriteOut:
    """LLM rewrite of one page (new version, ``source=rewrite``, provider/degraded)."""
    try:
        result = await service.rewrite_page(storage, llm, tracer, page_id, payload)
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc
    return PageRewriteOut(
        page=page_out(result["page"]),
        version=int(result["version"]),
        provider=str(result["provider"]),
        degraded=bool(result["degraded"]),
    )


@router.post("/pages/{page_id}/continue", response_model=PageContinueOut, summary="在本页后续写 N 页")
async def continue_pages(
    page_id: str,
    payload: PageContinueRequest,
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
    tracer: Tracer = Depends(get_tracer_dep),
    settings: Settings = Depends(get_app_settings),
) -> PageContinueOut:
    """Append ``count`` pages after this one, re-indexing later pages."""
    try:
        result = await service.continue_pages(
            storage,
            llm,
            tracer,
            page_id,
            payload,
            max_page_count=settings.max_page_count,
        )
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc
    return PageContinueOut(
        pages=[page_out(row) for row in result["pages"]],
        book=service.book_summary(storage, result["book"]),
        provider=str(result["provider"]),
        degraded=bool(result["degraded"]),
    )


@router.get("/pages/{page_id}/versions", response_model=list[PageVersionOut], summary="版本历史")
def list_page_versions(
    page_id: str,
    storage: Storage = Depends(get_storage_dep),
) -> list[PageVersionOut]:
    """Version history of one page, oldest first."""
    try:
        rows = service.page_versions(storage, page_id)
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc
    return [page_version_out(row) for row in rows]


@router.post("/pages/{page_id}/rollback", response_model=PageOut, summary="回滚到指定版本")
def rollback_page(
    page_id: str,
    payload: PageRollbackRequest,
    storage: Storage = Depends(get_storage_dep),
) -> PageOut:
    """Restore content from a historical version as a brand-new version."""
    try:
        row = service.rollback_page(storage, page_id, payload.version)
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc
    return page_out(row)


# --- run history -------------------------------------------------------------


@router.get("/books/{book_id}/runs", response_model=list[StoryRunOut], summary="绘本最近生成运行")
def list_book_runs(
    book_id: str,
    limit: int = Query(default=50, ge=1, le=200, description="返回条数"),
    storage: Storage = Depends(get_storage_dep),
) -> list[StoryRunOut]:
    """Recent generation runs (generate / rewrite / continue) for a book."""
    try:
        return service.list_runs(storage, book_id, limit=limit)
    except service.NotFoundError as exc:
        raise _not_found(exc) from exc


__all__: list[str] = ["router"]
