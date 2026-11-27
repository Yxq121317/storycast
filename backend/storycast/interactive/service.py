"""Persistence and orchestration for interactive pages.

The service layer is what the routes call: it validates book/page references,
runs the LLM generator (or its offline fallback), persists ``interactive_pages``
rows, records business metric events (``interactive.generated`` /
``interactive.approved`` / ``interactive.inserted``) and builds the sandboxed
preview document.  Tracing spans live in the route layer so every endpoint is
observable even when it fails with a 404.

Row <-> API mapping goes through :func:`storycast.mapping.interactive_out`, so the
frontend contract is only defined in ``schemas/interactive.py``.
"""

from __future__ import annotations

from typing import Any

from ..mapping import interactive_out
from ..schemas.common import new_id
from ..schemas.interactive import InteractivePageOut, InteractivePreviewOut
from ..storage.db import Storage
from . import generator

METRIC_GENERATED = "interactive.generated"
METRIC_APPROVED = "interactive.approved"
METRIC_INSERTED = "interactive.inserted"

_SNIPPET_LIMITS: dict[str, int] = {
    "html": generator.MAX_HTML,
    "css": generator.MAX_CSS,
    "js": generator.MAX_JS,
}


def record_metric(storage: Storage, name: str, *, book_id: str = "", value: float = 1.0, **labels: Any) -> None:
    """Append one business counter the quality dashboard aggregates."""
    storage.insert(
        "metric_events",
        {
            "name": name,
            "value": float(value),
            "book_id": book_id,
            "labels_json": {key: val for key, val in labels.items() if val is not None},
        },
    )


def page_index_map(storage: Storage, book_id: str) -> dict[str, int]:
    """Map ``page_id -> index_no`` for one book (interactive list/detail output)."""
    rows = storage.find("pages", {"book_id": book_id})
    return {str(row["id"]): int(row.get("index_no") or 0) for row in rows}


def interactive_page_out(
    storage: Storage,
    row: dict[str, Any],
    *,
    page_indexes: dict[str, int] | None = None,
) -> InteractivePageOut:
    """Map a persisted interactive row to the API contract, resolving page_index."""
    indexes = page_indexes if page_indexes is not None else page_index_map(storage, str(row.get("book_id") or ""))
    return interactive_out(row, page_index=indexes.get(str(row.get("page_id") or ""), 0))


async def generate_interactive(
    storage: Storage,
    llm: Any,
    *,
    book_id: str,
    kind: str,
    page_id: str = "",
    requirement: str = "",
    title: str = "",
) -> dict[str, Any]:
    """Generate and persist one interactive page bound (optionally) to a page."""
    book = storage.get("books", book_id)
    if book is None:
        raise LookupError("绘本不存在")
    page: dict[str, Any] | None = None
    if page_id:
        page = storage.get("pages", page_id)
        if page is None or page.get("book_id") != book_id:
            raise LookupError("绘本页不存在")

    result = await generator.generate(
        llm,
        kind=kind,
        title=title or (str(page.get("title") or "") if page else ""),
        text=str(page.get("text") or "") if page else "",
        character_names=list(page.get("character_names") or []) if page else [],
        interaction_hint=str(page.get("interaction_hint") or "") if page else "",
        book_title=str(book.get("title") or ""),
        requirement=requirement,
        page_index=int(page.get("index_no") or 0) if page else 0,
    )
    row = storage.insert(
        "interactive_pages",
        {
            # Storage derives ids from the table name ("in_..."); the API contract
            # documents the ``ip_`` prefix, so the generator supplies its own id.
            "id": new_id("ip"),
            "book_id": book_id,
            "page_id": str(page["id"]) if page else "",
            "title": result.title,
            "kind": kind,
            "description": result.description,
            "html": result.html,
            "css": result.css,
            "js": result.js,
            "status": "draft",
            "provider": result.provider,
            "degraded": bool(result.degraded),
        },
    )
    record_metric(
        storage,
        METRIC_GENERATED,
        book_id=book_id,
        kind=kind,
        provider=result.provider,
        degraded=bool(result.degraded),
    )
    return row


def list_interactive(storage: Storage, book_id: str) -> list[dict[str, Any]]:
    """All interactive pages of a book, newest first."""
    if storage.get("books", book_id) is None:
        raise LookupError("绘本不存在")
    return storage.find(
        "interactive_pages",
        {"book_id": book_id},
        order_by="created_at DESC, id DESC",
    )


def get_interactive_row(storage: Storage, interactive_id: str) -> dict[str, Any]:
    """Fetch one interactive page or raise ``LookupError`` (route maps it to 404)."""
    row = storage.get("interactive_pages", interactive_id)
    if row is None:
        raise LookupError("互动页不存在")
    return row


def update_interactive(
    storage: Storage,
    interactive_id: str,
    patch: dict[str, Any],
) -> dict[str, Any]:
    """Apply teacher edits (title/html/css/js/status) after sanitising fragments."""
    row = get_interactive_row(storage, interactive_id)
    clean: dict[str, Any] = {key: value for key, value in patch.items() if value is not None}
    if not clean:
        return row
    if "title" in clean:
        title, _ = generator.sanitize_snippet(str(clean["title"]), label="title")
        clean["title"] = str(title).strip()[: generator.MAX_TITLE]
    for field, limit in _SNIPPET_LIMITS.items():
        if field in clean:
            cleaned, _warnings = generator.sanitize_snippet(str(clean[field]), label=field)
            clean[field] = str(cleaned)[:limit]
    updated = storage.update("interactive_pages", interactive_id, clean)
    if updated is None:  # pragma: no cover - deleted between read and write
        raise LookupError("互动页不存在")
    if clean.get("status") == "approved" and row.get("status") != "approved":
        record_metric(
            storage,
            METRIC_APPROVED,
            book_id=str(row.get("book_id") or ""),
            kind=str(row.get("kind") or ""),
        )
    return updated


def insert_interactive(storage: Storage, interactive_id: str, page_id: str) -> dict[str, Any]:
    """Bind an interactive page to a picture-book page (insert into the book)."""
    row = get_interactive_row(storage, interactive_id)
    page = storage.get("pages", page_id)
    if page is None or page.get("book_id") != row.get("book_id"):
        raise LookupError("绘本页不存在")
    updated = storage.update("interactive_pages", interactive_id, {"page_id": page_id})
    if updated is None:  # pragma: no cover - deleted between read and write
        raise LookupError("互动页不存在")
    record_metric(
        storage,
        METRIC_INSERTED,
        book_id=str(row.get("book_id") or ""),
        kind=str(row.get("kind") or ""),
        page_id=page_id,
        page_index=int(page.get("index_no") or 0),
    )
    return updated


def build_preview(storage: Storage, interactive_id: str) -> InteractivePreviewOut:
    """Rebuild the complete sandboxed HTML document for the preview iframe."""
    row = get_interactive_row(storage, interactive_id)
    sanitized = generator.sanitize_parts(
        html=str(row.get("html") or ""),
        css=str(row.get("css") or ""),
        js=str(row.get("js") or ""),
    )
    document = generator.build_document(
        sanitized.html,
        sanitized.css,
        sanitized.js,
        title=str(row.get("title") or ""),
    )
    return InteractivePreviewOut(
        id=str(row["id"]),
        document=document,
        sandbox="allow-scripts",
        bytes=len(document.encode("utf-8")),
    )


__all__ = [
    "METRIC_APPROVED",
    "METRIC_GENERATED",
    "METRIC_INSERTED",
    "build_preview",
    "generate_interactive",
    "get_interactive_row",
    "insert_interactive",
    "interactive_page_out",
    "list_interactive",
    "page_index_map",
    "record_metric",
    "update_interactive",
]
