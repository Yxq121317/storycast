"""Story pipeline operations: page editing, review, rewrite, continue, versions, runs.

The SSE generator lives in :mod:`storycast.story.orchestrator`; everything that a
teacher triggers after generation — manual edit, approve, rewrite, continue, rollback
and run history — lives here.  Both layers share the helpers below so persistence
rules (``pages.version`` CAS, ``page_versions`` rows, ``edits`` before/after values,
``books.memory_json``) are implemented exactly once.

Two invariants matter to the product:

* **Every content change is versioned and auditable** — a write always bumps
  ``pages.version`` through the storage optimistic lock and appends a
  ``page_versions`` row plus one ``edits`` row per changed field.  That dataset is
  what the training/eval pipeline consumes.
* **Every LLM call is traced and run-recorded** — rewrite/continue create a
  ``generation_runs`` row and a ``tracer.span(kind="story")`` and report
  ``provider`` / ``degraded`` honestly.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from ..llm.registry import AutoProvider
from ..mapping import book_out
from ..prompts.story import TASK_PAGE, TASK_REWRITE, page_messages, rewrite_messages
from ..quality.tracer import Tracer
from ..schemas.common import utc_now
from ..schemas.course import BookOut
from ..schemas.story import (
    PageContinueRequest,
    PageRewriteRequest,
    PageScript,
    StoryMemory,
    StoryOutline,
    StoryReviewOut,
    StoryRunOut,
)
from ..storage.db import Storage
from . import memory as memory_engine


class NotFoundError(LookupError):
    """Raised when a page/book/version id does not exist (routes map it to HTTP 404)."""


# --- provider / degradation --------------------------------------------------


def provider_name(llm: AutoProvider) -> str:
    """Provider label reported to the UI (``mock`` in offline mode)."""
    described = llm.describe() if hasattr(llm, "describe") else {}
    return str(described.get("name") or getattr(llm, "model", "") or "mock")


def degraded_flag(llm: AutoProvider, response: Any = None, *, current: bool = False) -> bool:
    """True when the real provider failed and the offline Mock answered instead."""
    described = llm.describe() if hasattr(llm, "describe") else {}
    if current or described.get("degraded"):
        return True
    mode = str(described.get("mode", ""))
    response_provider = str(getattr(response, "provider", "") or "")
    return bool(mode not in {"", "mock"} and response_provider == "mock")


# --- lookups -----------------------------------------------------------------


def book_or_404(storage: Storage, book_id: str) -> dict[str, Any]:
    """Fetch a book row or raise :class:`NotFoundError`."""
    row = storage.get("books", book_id)
    if row is None:
        raise NotFoundError("绘本不存在")
    return row


def page_or_404(storage: Storage, page_id: str) -> dict[str, Any]:
    """Fetch a page row or raise :class:`NotFoundError`."""
    row = storage.get("pages", page_id)
    if row is None:
        raise NotFoundError("页面不存在")
    return row


def load_pages(storage: Storage, book_id: str) -> list[dict[str, Any]]:
    """All pages of a book ordered by ``index_no``."""
    return storage.find("pages", {"book_id": book_id}, order_by="index_no ASC", limit=100)


def stored_outline(book: Mapping[str, Any]) -> StoryOutline | None:
    """Parse ``books.outline_json`` into a :class:`StoryOutline` (tolerant)."""
    raw = book.get("outline_json")
    if not isinstance(raw, Mapping) or not raw:
        return None
    try:
        return StoryOutline.model_validate(dict(raw))
    except ValidationError:  # pragma: no cover - legacy / partial outline rows
        return None


def plan_map(outline: StoryOutline | None) -> dict[int, dict[str, Any]]:
    """Outline page plans keyed by page index."""
    if outline is None:
        return {}
    return {int(page.index): page.model_dump(mode="json") for page in outline.pages}


def main_character_name(outline: StoryOutline | None, pages: Sequence[Mapping[str, Any]] = ()) -> str:
    """Protagonist name from the outline, falling back to the first page's first character."""
    name = memory_engine.main_character(outline)
    if name:
        return name
    for page in pages:
        names = page.get("character_names") or []
        if names:
            return str(names[0])
    return ""


def book_summary(storage: Storage, book_row: Mapping[str, Any]) -> BookOut:
    """API-shaped book row with page/character counters."""
    book_id = str(book_row.get("id", ""))
    return book_out(
        dict(book_row),
        page_ready_count=storage.count("pages", {"book_id": book_id}),
        character_count=storage.count("characters", {"book_id": book_id}),
    )


def _theme(book: Mapping[str, Any], course: Mapping[str, Any]) -> str:
    return str(course.get("theme") or course.get("title") or book.get("title") or "")


def page_memory(
    storage: Storage,
    book: Mapping[str, Any],
    course: Mapping[str, Any],
    outline: StoryOutline | None = None,
) -> StoryMemory:
    """Load + self-heal the cross-page memory before the next page is written."""
    outline = outline if outline is not None else stored_outline(book)
    memory = memory_engine.memory_from_row(book.get("memory_json"))
    if memory is None:
        memory = memory_engine.init_memory(
            theme=_theme(book, course),
            age_group=str(course.get("grade") or "中班"),
            style=str(book.get("style") or "温暖水彩"),
            moral=str(book.get("moral") or (outline.moral if outline else "")),
            tone="温暖明亮",
            outline=outline,
        )
    elif outline is not None and not memory.foreshadow:
        memory.foreshadow = memory_engine.extract_foreshadow(outline)
    pages = load_pages(storage, str(book.get("id", "")))
    return memory_engine.replay_memory(
        memory,
        pages,
        outline=outline,
        main_character_name=main_character_name(outline, pages),
    )


# --- LLM call contexts (mock fixtures read these) ----------------------------


def outline_context(
    *,
    book: Mapping[str, Any],
    course: Mapping[str, Any],
    page_count: int,
    style: str,
    extra_instruction: str = "",
) -> dict[str, Any]:
    """Context dict handed to ``story_outline`` (also the Mock dispatch payload)."""
    return {
        "task": "story_outline",
        "theme": _theme(book, course),
        "course_title": str(course.get("title") or ""),
        "book_title": str(book.get("title") or ""),
        "grade": str(course.get("grade") or "中班"),
        "age_group": str(course.get("grade") or "中班"),
        "style": style,
        "page_count": int(page_count),
        "extra_instruction": extra_instruction,
        "summary": str(course.get("summary") or ""),
        "story_idea": str(course.get("story_idea") or ""),
    }


def page_context(
    *,
    book: Mapping[str, Any],
    course: Mapping[str, Any],
    page_index: int,
    page_count: int,
    plan: Mapping[str, Any] | None,
    memory: StoryMemory,
    style: str,
    enable_interaction: bool = True,
    extra_instruction: str = "",
    continue_instruction: str = "",
    instruction: str = "",
    tone: str = "",
    keep_characters: bool = True,
    page: Mapping[str, Any] | None = None,
    mode: str = "generate",
) -> dict[str, Any]:
    """Context dict handed to ``story_page`` / ``story_page_rewrite``."""
    plan_dict = dict(plan) if plan else None
    characters = list((plan_dict or {}).get("characters") or [])
    if not characters:
        characters = list(memory.character_state)[:2] or [main_character_name(None, ())]
    return {
        "task": "story_page",
        "mode": mode,
        "theme": _theme(book, course),
        "course_title": str(course.get("title") or ""),
        "book_title": str(book.get("title") or ""),
        "grade": str(course.get("grade") or "中班"),
        "age_group": str(course.get("grade") or "中班"),
        "style": style,
        "page_index": int(page_index),
        "page_count": int(page_count),
        "outline_page": plan_dict,
        "page_title": str((plan_dict or {}).get("title") or ""),
        "character_names": [str(name) for name in characters if str(name).strip()],
        "memory": memory_engine.memory_to_row(memory),
        "rolling_summary": memory.rolling_summary,
        "enable_interaction": bool(enable_interaction),
        "extra_instruction": extra_instruction,
        "continue_instruction": continue_instruction,
        "instruction": instruction,
        "tone": tone,
        "keep_characters": bool(keep_characters),
        "page": dict(page) if page else None,
    }


# --- runs --------------------------------------------------------------------


def start_run(
    storage: Storage,
    book_id: str,
    provider: str,
    *,
    action: str = "generate",
    page_count: int = 0,
) -> dict[str, Any]:
    """Create a ``generation_runs`` row in ``running`` state."""
    return storage.insert(
        "generation_runs",
        {
            "book_id": book_id,
            "kind": "story",
            "status": "running",
            "provider": provider,
            "degraded": False,
            "started_at": utc_now(),
            "finished_at": "",
            "meta_json": {"action": action, "page_count": int(page_count)},
        },
    )


def finish_run(
    storage: Storage,
    run_id: str,
    status: str,
    *,
    page_count: int | None = None,
    degraded: bool = False,
    error: str = "",
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Finalise a run row (safe to call twice; the last call wins)."""
    row = storage.get("generation_runs", run_id)
    if row is None:
        return
    meta = dict(row.get("meta_json") or {})
    if page_count is not None:
        meta["page_count"] = int(page_count)
    if extra:
        meta.update(dict(extra))
    storage.update(
        "generation_runs",
        run_id,
        {
            "status": status,
            "finished_at": utc_now(),
            "degraded": bool(degraded),
            "error": str(error)[:500],
            "meta_json": meta,
        },
    )


def run_out(row: Mapping[str, Any]) -> StoryRunOut:
    """Row → API contract for one generation run."""
    meta = row.get("meta_json")
    meta = meta if isinstance(meta, Mapping) else {}
    return StoryRunOut(
        run_id=str(row.get("id", "")),
        book_id=str(row.get("book_id", "")),
        status=str(row.get("status", "running")),
        provider=str(row.get("provider", "")),
        degraded=bool(row.get("degraded")),
        started_at=str(row.get("started_at", "")),
        finished_at=str(row.get("finished_at", "")),
        page_count=int(meta.get("page_count") or 0),
        error=str(row.get("error", "")),
    )


def list_runs(storage: Storage, book_id: str, *, limit: int = 50) -> list[StoryRunOut]:
    """Recent generation runs for a book (newest first)."""
    book_or_404(storage, book_id)
    rows = storage.find("generation_runs", {"book_id": book_id}, order_by="started_at DESC", limit=limit)
    return [run_out(row) for row in rows]


# --- version / edit bookkeeping ---------------------------------------------


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, list) or isinstance(right, list):
        return list(left or []) == list(right or [])
    return left == right


def _edit_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def record_edits(
    storage: Storage,
    *,
    book_id: str,
    target_id: str,
    changed: Mapping[str, Any],
    before_row: Mapping[str, Any],
    target_type: str = "page",
    source: str = "teacher",
) -> None:
    """Persist one ``edits`` row per changed field (before/after, training data)."""
    for field, after in changed.items():
        storage.insert(
            "edits",
            {
                "book_id": book_id,
                "target_type": target_type,
                "target_id": target_id,
                "field": field,
                "before_text": _edit_text(before_row.get(field)),
                "after_text": _edit_text(after),
                "source": source,
            },
        )


def _version_row(
    storage: Storage,
    *,
    book_id: str,
    page_id: str,
    version: int,
    title: str,
    text: str,
    illustration_prompt: str,
    character_names: Sequence[str],
    source: str,
    note: str = "",
) -> None:
    storage.insert(
        "page_versions",
        {
            "book_id": book_id,
            "page_id": page_id,
            "version": int(version),
            "title": title,
            "text": text,
            "illustration_prompt": illustration_prompt,
            "character_names": [str(name) for name in character_names],
            "source": source,
            "note": note[:200],
        },
    )


def persist_generated_page(
    storage: Storage,
    book_id: str,
    index: int,
    script: PageScript,
    *,
    status: str = "pending",
    source: str = "generate",
    note: str = "",
) -> dict[str, Any]:
    """Insert a freshly generated page plus its initial version row."""
    row = storage.insert(
        "pages",
        {
            "book_id": book_id,
            "index_no": int(index),
            "title": script.title,
            "text": script.text,
            "illustration_prompt": script.illustration_prompt,
            "character_names": [str(name) for name in script.character_names],
            "interaction_hint": script.interaction_hint,
            "status": status,
            "version": 1,
        },
    )
    _version_row(
        storage,
        book_id=book_id,
        page_id=str(row["id"]),
        version=1,
        title=script.title,
        text=script.text,
        illustration_prompt=script.illustration_prompt,
        character_names=script.character_names,
        source=source,
        note=note,
    )
    return row


def apply_script(
    storage: Storage,
    page: Mapping[str, Any],
    script: PageScript,
    *,
    source: str,
    note: str = "",
    edits_source: str = "teacher",
    status: str = "pending",
) -> dict[str, Any]:
    """Apply a generated script to an existing page: version+1, version row, edits."""
    before = dict(page)
    book_id = str(before.get("book_id") or "")
    old_version = int(before.get("version") or 1)
    new_version = old_version + 1
    fields: dict[str, Any] = {
        "title": script.title,
        "text": script.text,
        "illustration_prompt": script.illustration_prompt,
        "character_names": [str(name) for name in script.character_names],
        "interaction_hint": script.interaction_hint,
    }
    changed = {key: value for key, value in fields.items() if not _same(before.get(key), value)}
    patch: dict[str, Any] = {**fields, "version": new_version}
    if status:
        patch["status"] = status
    updated = storage.update("pages", str(before["id"]), patch, expected_version=old_version)
    if updated is None:  # pragma: no cover - storage always returns the row
        raise NotFoundError("页面不存在")
    _version_row(
        storage,
        book_id=book_id,
        page_id=str(before["id"]),
        version=new_version,
        title=script.title,
        text=script.text,
        illustration_prompt=script.illustration_prompt,
        character_names=script.character_names,
        source=source,
        note=note,
    )
    if changed:
        record_edits(
            storage,
            book_id=book_id,
            target_id=str(before["id"]),
            changed=changed,
            before_row=before,
            source=edits_source,
        )
    return updated


# --- page edit / review ------------------------------------------------------


def get_page(storage: Storage, page_id: str) -> dict[str, Any]:
    """Fetch one page row."""
    return page_or_404(storage, page_id)


def update_page(
    storage: Storage,
    page_id: str,
    payload: Mapping[str, Any],
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Teacher manual edit: partial patch + version bump + version row + edits."""
    page = page_or_404(storage, page_id)
    patch = {key: value for key, value in payload.items() if value is not None}
    changed = {key: value for key, value in patch.items() if not _same(page.get(key), value)}
    if not changed:
        return page
    old_version = int(page.get("version") or 1)
    new_version = old_version + 1
    expected = int(expected_version) if expected_version is not None else old_version
    updated = storage.update("pages", page_id, {**changed, "version": new_version}, expected_version=expected)
    if updated is None:  # pragma: no cover
        raise NotFoundError("页面不存在")
    _version_row(
        storage,
        book_id=str(page.get("book_id") or ""),
        page_id=page_id,
        version=new_version,
        title=str(updated.get("title", "")),
        text=str(updated.get("text", "")),
        illustration_prompt=str(updated.get("illustration_prompt", "")),
        character_names=updated.get("character_names") or [],
        source="manual",
        note="教师修改",
    )
    record_edits(
        storage,
        book_id=str(page.get("book_id") or ""),
        target_id=page_id,
        changed=changed,
        before_row=page,
        source="teacher",
    )
    return updated


def approve_page(storage: Storage, page_id: str, approved: bool, note: str = "") -> StoryReviewOut:
    """Approve/reject one page; when every page is approved the book becomes ``ready``."""
    page = page_or_404(storage, page_id)
    book_id = str(page.get("book_id") or "")
    book = storage.get("books", book_id) or {}
    status = "approved" if approved else "pending"
    updated = storage.update("pages", page_id, {"status": status})
    if updated is None:  # pragma: no cover
        raise NotFoundError("页面不存在")

    pages = load_pages(storage, book_id)
    approved_count = sum(1 for row in pages if row.get("status") == "approved")
    page_count = max(int(book.get("page_count") or 0), len(pages))
    remaining = max(0, page_count - approved_count)
    if remaining == 0 and page_count > 0:
        storage.update("books", book_id, {"status": "ready"})
    elif not approved:
        # A rejected page pulls the book back into review.
        storage.update("books", book_id, {"status": "reviewing"})
    return StoryReviewOut(
        book_id=book_id,
        page_id=page_id,
        page_index=int(updated.get("index_no") or 0),
        status="approved" if approved else "pending",
        approved=bool(approved),
        remaining=remaining,
    )


def page_versions(storage: Storage, page_id: str) -> list[dict[str, Any]]:
    """Version history for one page (oldest first)."""
    page_or_404(storage, page_id)
    return storage.find("page_versions", {"page_id": page_id}, order_by="version ASC", limit=100)


def rollback_page(storage: Storage, page_id: str, version: int) -> dict[str, Any]:
    """Restore a page from a historical version, creating a new ``rollback`` version."""
    page = page_or_404(storage, page_id)
    target = storage.find_one("page_versions", {"page_id": page_id, "version": int(version)})
    if target is None:
        raise NotFoundError(f"页面版本 v{version} 不存在")
    old_version = int(page.get("version") or 1)
    new_version = old_version + 1
    fields: dict[str, Any] = {
        "title": str(target.get("title", "")),
        "text": str(target.get("text", "")),
        "illustration_prompt": str(target.get("illustration_prompt", "")),
        "character_names": [str(name) for name in (target.get("character_names") or [])],
    }
    changed = {key: value for key, value in fields.items() if not _same(page.get(key), value)}
    updated = storage.update(
        "pages",
        page_id,
        {**fields, "version": new_version, "status": "pending"},
        expected_version=old_version,
    )
    if updated is None:  # pragma: no cover
        raise NotFoundError("页面不存在")
    _version_row(
        storage,
        book_id=str(page.get("book_id") or ""),
        page_id=page_id,
        version=new_version,
        title=fields["title"],
        text=fields["text"],
        illustration_prompt=fields["illustration_prompt"],
        character_names=fields["character_names"],
        source="rollback",
        note=f"回滚到 v{int(version)}",
    )
    if changed:
        record_edits(
            storage,
            book_id=str(page.get("book_id") or ""),
            target_id=page_id,
            changed=changed,
            before_row=page,
            source="rollback",
        )
    return updated


# --- rewrite / continue (LLM) ------------------------------------------------


async def rewrite_page(
    storage: Storage,
    llm: AutoProvider,
    tracer: Tracer,
    page_id: str,
    payload: PageRewriteRequest,
) -> dict[str, Any]:
    """Rewrite one page with the teacher instruction; returns page + provider info."""
    page = page_or_404(storage, page_id)
    book_id = str(page.get("book_id") or "")
    book = book_or_404(storage, book_id)
    course = storage.get("courses", str(book.get("course_id") or "")) or {}
    outline = stored_outline(book)
    memory = page_memory(storage, book, course, outline)
    style = str(book.get("style") or "温暖水彩")
    provider = provider_name(llm)
    run = start_run(storage, book_id, provider, action="rewrite", page_count=1)
    degraded = False
    response: Any = None
    try:
        with tracer.span("story.rewrite", kind="story", book_id=book_id, provider=provider) as span:
            messages = rewrite_messages(
                page=page,
                book=book,
                course=dict(course),
                memory_text=memory.render(),
                instruction=payload.instruction,
                tone=payload.tone,
                keep_characters=payload.keep_characters,
            )
            context = page_context(
                book=book,
                course=course,
                page_index=int(page.get("index_no") or 0),
                page_count=int(book.get("page_count") or 0),
                plan=None,
                memory=memory,
                style=style,
                instruction=payload.instruction,
                tone=payload.tone,
                keep_characters=payload.keep_characters,
                page=page,
                mode="rewrite",
            )
            data, response = await llm.complete_json(
                messages, task=TASK_REWRITE, schema=PageScript, context=context
            )
            script = PageScript.model_validate(data)
            if payload.keep_characters and page.get("character_names"):
                script.character_names = [str(name) for name in page["character_names"]]
            if not script.text.strip():
                script.text = str(page.get("text") or "")
            degraded = degraded_flag(llm, response, current=degraded)
            updated = apply_script(
                storage,
                page,
                script,
                source="rewrite",
                note=payload.instruction[:200],
                edits_source="llm",
                status="pending",
            )
            span.set("version", int(updated.get("version") or 0))
            span.set("instruction", payload.instruction[:200])
            if degraded:
                span.mark_degraded()
            finish_run(storage, run["id"], "succeeded", page_count=1, degraded=degraded)
    except Exception as exc:
        finish_run(storage, run["id"], "failed", page_count=0, degraded=degraded, error=str(exc))
        raise
    return {
        "page": updated,
        "version": int(updated.get("version") or 0),
        "provider": str(getattr(response, "provider", "") or provider),
        "degraded": degraded,
    }


def _continue_plan(index: int, base_page: Mapping[str, Any], instruction: str) -> dict[str, Any]:
    return {
        "index": index,
        "title": f"续写·第{index}页",
        "goal": instruction or "顺着上一页继续推进故事",
        "beats": f"承接《{base_page.get('title', '')}》的画面，继续往前走",
        "characters": [str(name) for name in (base_page.get("character_names") or [])],
    }


async def continue_pages(
    storage: Storage,
    llm: AutoProvider,
    tracer: Tracer,
    page_id: str,
    payload: PageContinueRequest,
    *,
    max_page_count: int = 16,
) -> dict[str, Any]:
    """Write ``count`` new pages after this one, shifting later pages and page_count."""
    page = page_or_404(storage, page_id)
    book_id = str(page.get("book_id") or "")
    book = book_or_404(storage, book_id)
    course = storage.get("courses", str(book.get("course_id") or "")) or {}
    outline = stored_outline(book)
    pages = load_pages(storage, book_id)
    target_index = int(page.get("index_no") or 0)
    count = int(payload.count)
    highest_index = max((int(row.get("index_no") or 0) for row in pages), default=target_index)
    new_page_count = max(int(book.get("page_count") or 0), highest_index) + count
    if new_page_count > max_page_count:
        raise ValueError(f"续写后页数 {new_page_count} 超过上限 {max_page_count} 页")

    # Shift every later page down by ``count`` indexes (new pages take the freed slots).
    later = [row for row in pages if int(row.get("index_no") or 0) > target_index]
    for row in sorted(later, key=lambda item: int(item.get("index_no") or 0), reverse=True):
        storage.update("pages", str(row["id"]), {"index_no": int(row["index_no"]) + count})

    style = str(book.get("style") or "温暖水彩")
    # Only the prefix in front of the insertion point is "history" for the new pages.
    prefix_pages = [row for row in pages if int(row.get("index_no") or 0) <= target_index]
    memory = memory_engine.init_memory(
        theme=_theme(book, course),
        age_group=str(course.get("grade") or "中班"),
        style=style,
        moral=str(book.get("moral") or (outline.moral if outline else "")),
        outline=outline,
    )
    main_name = main_character_name(outline, pages)
    memory_engine.replay_memory(memory, prefix_pages, outline=outline, main_character_name=main_name)
    provider = provider_name(llm)
    run = start_run(storage, book_id, provider, action="continue", page_count=count)
    degraded = False
    created: list[dict[str, Any]] = []
    response: Any = None
    try:
        with tracer.span("story.continue", kind="story", book_id=book_id, provider=provider) as span:
            previous_text = str(page.get("text") or "")
            for offset in range(1, count + 1):
                index = target_index + offset
                previous_row = created[-1] if created else page
                plan = _continue_plan(index, previous_row, payload.instruction)
                messages = page_messages(
                    course=dict(course),
                    book=book,
                    page_index=index,
                    page_count=new_page_count,
                    plan=plan,
                    memory_text=memory.render(),
                    style=style,
                    continue_instruction=payload.instruction,
                    previous_text=previous_text,
                )
                context = page_context(
                    book=book,
                    course=course,
                    page_index=index,
                    page_count=new_page_count,
                    plan=plan,
                    memory=memory,
                    style=style,
                    continue_instruction=payload.instruction,
                    mode="continue",
                )
                data, response = await llm.complete_json(
                    messages, task=TASK_PAGE, schema=PageScript, context=context
                )
                script = PageScript.model_validate(data)
                row = persist_generated_page(
                    storage, book_id, index, script, status="pending", source="continue"
                )
                memory_engine.update_memory(
                    memory,
                    page_index=index,
                    title=script.title,
                    text=script.text,
                    goal=str(plan.get("goal", "")),
                    beats=str(plan.get("beats", "")),
                    character_names=script.character_names,
                    main_character_name=main_name,
                )
                previous_text = script.text
                created.append(row)
                degraded = degraded_flag(llm, response, current=degraded)

            outline_json = _extend_outline(
                outline,
                created,
                target_index=target_index,
                count=count,
                page_count=new_page_count,
            )
            patch: dict[str, Any] = {
                "page_count": new_page_count,
                "memory_json": memory_engine.memory_to_row(memory),
            }
            if outline_json is not None:
                patch["outline_json"] = outline_json
            storage.update("books", book_id, patch)
            span.set("pages", count)
            if degraded:
                span.mark_degraded()
            finish_run(storage, run["id"], "succeeded", page_count=count, degraded=degraded)
    except Exception as exc:
        # Compensate: drop half-written pages and restore the original page indexes.
        for row in created:
            storage.delete_where("page_versions", {"page_id": str(row["id"])})
            storage.delete("pages", str(row["id"]))
        for row in later:
            storage.update("pages", str(row["id"]), {"index_no": int(row["index_no"])})
        finish_run(storage, run["id"], "failed", page_count=0, degraded=degraded, error=str(exc))
        raise
    return {
        "pages": created,
        "book": storage.get("books", book_id) or dict(book),
        "provider": str(getattr(response, "provider", "") or provider),
        "degraded": degraded,
    }


def _extend_outline(
    outline: StoryOutline | None,
    created: Sequence[Mapping[str, Any]],
    *,
    target_index: int,
    count: int,
    page_count: int,
) -> dict[str, Any] | None:
    """Re-index the stored outline around a continuation and add the new page plans."""
    if outline is None:
        return None
    data = outline.model_dump(mode="json")
    shifted: dict[int, dict[str, Any]] = {}
    for page in data.get("pages") or []:
        index = int(page.get("index") or 0)
        new_index = index + count if index > target_index else index
        if 1 <= new_index <= page_count:
            shifted[new_index] = {**page, "index": new_index}
    for row in created:
        index = int(row.get("index_no") or 0)
        shifted[index] = {
            "index": index,
            "title": str(row.get("title", "")),
            "goal": "续写：承接前文继续推进",
            "beats": str(row.get("text", ""))[:120],
            "characters": [str(name) for name in (row.get("character_names") or [])],
        }
    for index in range(1, page_count + 1):
        shifted.setdefault(
            index,
            {"index": index, "title": f"第{index}页", "goal": "继续推进故事", "beats": "", "characters": []},
        )
    data["pages"] = [shifted[index] for index in range(1, page_count + 1)]
    return data


__all__ = [
    "NotFoundError",
    "apply_script",
    "approve_page",
    "book_or_404",
    "book_summary",
    "continue_pages",
    "degraded_flag",
    "finish_run",
    "get_page",
    "list_runs",
    "load_pages",
    "main_character_name",
    "outline_context",
    "page_context",
    "page_memory",
    "page_or_404",
    "page_versions",
    "persist_generated_page",
    "plan_map",
    "provider_name",
    "record_edits",
    "rewrite_page",
    "rollback_page",
    "run_out",
    "start_run",
    "stored_outline",
    "update_page",
]
