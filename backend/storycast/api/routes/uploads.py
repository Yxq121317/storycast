"""Image uploads (teacher's multimodal material for character extraction).

Uploaded pictures are the "画面" half of the multimodal character-extraction input.
They are validated with Pillow (real image, size limit), stored under the asset root
and registered in the ``uploads`` table; the character extractor receives their ids.
"""

from __future__ import annotations

import io

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError

from ...schemas.common import UploadOut
from ...storage.db import Storage
from ...storage.files import FileStore
from ..deps import get_app_settings, get_files_dep, get_storage_dep

router = APIRouter(tags=["uploads"])

_ALLOWED = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}


@router.post("/uploads", response_model=UploadOut, status_code=201, summary="上传画面素材")
async def upload_image(
    file: UploadFile = File(...),
    book_id: str = Form(default=""),
    storage: Storage = Depends(get_storage_dep),
    files: FileStore = Depends(get_files_dep),
    settings=Depends(get_app_settings),
) -> UploadOut:
    data = await file.read()
    limit = settings.max_upload_mb * 1024 * 1024
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"图片过大（上限 {settings.max_upload_mb}MB）")
    if not data:
        raise HTTPException(status_code=400, detail="空文件")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = image.size
            fmt = (image.format or "PNG").upper()
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=400, detail=f"不是可识别的图片：{exc}") from exc

    mime = file.content_type or f"image/{fmt.lower()}"
    suffix = _ALLOWED.get(mime, ".png")
    book = storage.get("books", book_id) if book_id else None
    subdir = f"uploads/{book['id']}" if book else "uploads/shared"
    stored = files.save_bytes(data, name=f"{file.filename or 'upload'}{suffix}", subdir=subdir, mime=mime)
    row = storage.insert(
        "uploads",
        {
            "book_id": book_id,
            "kind": "image",
            "path": str(stored.path),
            "url": stored.url,
            "mime": stored.mime,
            "bytes": len(data),
            "width": width,
            "height": height,
        },
    )
    return UploadOut(
        id=row["id"],
        url=row["url"],
        mime=row["mime"],
        bytes=int(row["bytes"]),
        width=int(row["width"]),
        height=int(row["height"]),
        created_at=row["created_at"],
    )


@router.get("/uploads", response_model=list[UploadOut], summary="素材列表")
def list_uploads(book_id: str = "", storage: Storage = Depends(get_storage_dep)) -> list[UploadOut]:
    where = {"book_id": book_id} if book_id else {}
    rows = storage.find("uploads", where, order_by="created_at DESC", limit=100)
    return [
        UploadOut(
            id=row["id"],
            url=row["url"],
            mime=row["mime"],
            bytes=int(row["bytes"]),
            width=int(row["width"]),
            height=int(row["height"]),
            created_at=row["created_at"],
        )
        for row in rows
    ]
