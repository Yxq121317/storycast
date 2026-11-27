"""Course / book lifecycle routes.

A **course** is the shared dataset unit (theme + grade + source material); a **book**
is one picture book generated for that course.  Pages, characters, props, assets and
interactive pages all hang off the book, which is how the product promise "一份课程
数据、故事/角色/互动页共用" is enforced at the data-model level.

Reading a book detail assembles every child collection in one round-trip so the
teacher workspace can render without N+1 calls.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...mapping import (
    asset_out,
    book_out,
    character_out,
    course_out,
    interactive_out,
    memory_out,
    page_out,
    prop_out,
)
from ...schemas.character import AssetOut, CharacterOut, PropOut
from ...schemas.course import (
    BookCreate,
    BookDetailOut,
    BookOut,
    BookUpdate,
    CourseCreate,
    CourseOut,
    CourseUpdate,
    PageOut,
)
from ...schemas.interactive import InteractivePageOut
from ...storage.db import Storage
from ..deps import get_storage_dep

router = APIRouter(tags=["courses"])


def _asset_url(storage: Storage, asset_id: str) -> str:
    if not asset_id:
        return ""
    row = storage.get("assets", asset_id)
    return row.get("url", "") if row else ""


def _book_counts(storage: Storage, book_id: str) -> tuple[int, int]:
    pages = storage.count("pages", {"book_id": book_id})
    characters = storage.count("characters", {"book_id": book_id})
    return pages, characters


def _avatar_urls(storage: Storage, book_id: str) -> dict[str, str]:
    """Latest character showcase / cutout asset per character (cutout wins)."""
    urls: dict[str, str] = {}
    rows = storage.find("assets", {"book_id": book_id}, order_by="created_at ASC")
    for row in rows:
        if row.get("owner_type") != "character":
            continue
        if row.get("kind") not in {"character_image", "cutout"}:
            continue
        urls[str(row["owner_id"])] = row.get("url", "")
    return urls


# -- courses ------------------------------------------------------------------


@router.get("/courses", response_model=list[CourseOut], summary="课程列表")
def list_courses(storage: Storage = Depends(get_storage_dep)) -> list[CourseOut]:
    rows = storage.find("courses", order_by="created_at ASC")
    return [
        course_out(
            row,
            book_count=storage.count("books", {"course_id": row["id"]}),
            cover_url=_asset_url(storage, row.get("cover_asset_id", "")),
        )
        for row in rows
    ]


@router.post("/courses", response_model=CourseOut, status_code=201, summary="新建课程")
def create_course(payload: CourseCreate, storage: Storage = Depends(get_storage_dep)) -> CourseOut:
    row = storage.insert("courses", payload.model_dump())
    return course_out(row)


@router.get("/courses/{course_id}", response_model=CourseOut, summary="课程详情")
def get_course(course_id: str, storage: Storage = Depends(get_storage_dep)) -> CourseOut:
    row = storage.get("courses", course_id)
    if row is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course_out(
        row,
        book_count=storage.count("books", {"course_id": course_id}),
        cover_url=_asset_url(storage, row.get("cover_asset_id", "")),
    )


@router.put("/courses/{course_id}", response_model=CourseOut, summary="更新课程")
def update_course(course_id: str, payload: CourseUpdate, storage: Storage = Depends(get_storage_dep)) -> CourseOut:
    patch = {key: value for key, value in payload.model_dump().items() if value is not None}
    row = storage.update("courses", course_id, patch)
    if row is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return course_out(
        row,
        book_count=storage.count("books", {"course_id": course_id}),
        cover_url=_asset_url(storage, row.get("cover_asset_id", "")),
    )


@router.delete("/courses/{course_id}", status_code=204, summary="删除课程及其绘本")
def delete_course(course_id: str, storage: Storage = Depends(get_storage_dep)) -> None:
    if storage.get("courses", course_id) is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    for book in storage.find("books", {"course_id": course_id}):
        _delete_book_children(storage, book["id"])
        storage.delete("books", book["id"])
    storage.delete("courses", course_id)


# -- books --------------------------------------------------------------------


@router.get("/courses/{course_id}/books", response_model=list[BookOut], summary="课程下的绘本")
def list_books(course_id: str, storage: Storage = Depends(get_storage_dep)) -> list[BookOut]:
    if storage.get("courses", course_id) is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    books: list[BookOut] = []
    for row in storage.find("books", {"course_id": course_id}, order_by="created_at ASC"):
        pages, characters = _book_counts(storage, row["id"])
        books.append(
            book_out(
                row,
                page_ready_count=pages,
                character_count=characters,
                cover_url=_asset_url(storage, row.get("cover_asset_id", "")),
            )
        )
    return books


@router.post("/courses/{course_id}/books", response_model=BookOut, status_code=201, summary="为课程新建绘本")
def create_book(course_id: str, payload: BookCreate, storage: Storage = Depends(get_storage_dep)) -> BookOut:
    course = storage.get("courses", course_id)
    if course is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    title = payload.title.strip() or f"{course['title']}·绘本"
    row = storage.insert(
        "books",
        {
            "course_id": course_id,
            "title": title,
            "style": payload.style,
            "page_count": payload.page_count,
            "status": "draft",
            "synopsis": payload.synopsis_hint,
            "outline_json": {},
            "memory_json": {},
        },
    )
    return book_out(row)


@router.get("/books/{book_id}", response_model=BookDetailOut, summary="绘本书详情（含全部子资源）")
def get_book(book_id: str, storage: Storage = Depends(get_storage_dep)) -> BookDetailOut:
    row = storage.get("books", book_id)
    if row is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    pages: list[PageOut] = [
        page_out(item) for item in storage.find("pages", {"book_id": book_id}, order_by="index_no ASC")
    ]
    avatars = _avatar_urls(storage, book_id)
    characters: list[CharacterOut] = [
        character_out(item, avatar_url=avatars.get(item["id"], "") or _asset_url(storage, item.get("avatar_asset_id", "")))
        for item in storage.find("characters", {"book_id": book_id}, order_by="created_at ASC")
    ]
    props: list[PropOut] = [
        prop_out(item) for item in storage.find("props", {"book_id": book_id}, order_by="created_at ASC")
    ]
    assets: list[AssetOut] = [
        asset_out(item) for item in storage.find("assets", {"book_id": book_id}, order_by="created_at ASC")
    ]
    page_indexes = {page["id"]: int(page.get("index_no") or 0) for page in storage.find("pages", {"book_id": book_id})}
    interactive: list[InteractivePageOut] = [
        interactive_out(item, page_index=page_indexes.get(item.get("page_id", ""), 0))
        for item in storage.find("interactive_pages", {"book_id": book_id}, order_by="created_at ASC")
    ]
    ready_count, character_count = _book_counts(storage, book_id)
    summary = book_out(
        row,
        page_ready_count=ready_count,
        character_count=character_count,
        cover_url=_asset_url(storage, row.get("cover_asset_id", "")),
    )
    return BookDetailOut(
        **summary.model_dump(),
        pages=pages,
        characters=characters,
        props=props,
        assets=assets,
        interactive_pages=interactive,
        memory=memory_out(row.get("memory_json")),
    )


@router.put("/books/{book_id}", response_model=BookOut, summary="更新绘本元信息")
def update_book(book_id: str, payload: BookUpdate, storage: Storage = Depends(get_storage_dep)) -> BookOut:
    patch = {key: value for key, value in payload.model_dump().items() if value is not None}
    row = storage.update("books", book_id, patch)
    if row is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    pages, characters = _book_counts(storage, book_id)
    return book_out(row, page_ready_count=pages, character_count=characters)


@router.delete("/books/{book_id}", status_code=204, summary="删除绘本")
def delete_book(book_id: str, storage: Storage = Depends(get_storage_dep)) -> None:
    if storage.get("books", book_id) is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    _delete_book_children(storage, book_id)
    storage.delete("books", book_id)


def _delete_book_children(storage: Storage, book_id: str) -> None:
    for table in (
        "page_versions",
        "pages",
        "characters",
        "props",
        "assets",
        "interactive_pages",
        "dialogue_messages",
        "dialogue_sessions",
        "edits",
        "generation_runs",
        "traces",
        "chunks",
    ):
        storage.delete_where(table, {"book_id": book_id})
