"""Narration routes: voice catalog + per-book / per-page TTS generation.

``POST /api/books/{id}/narration`` regenerates page narration with a teacher-selected
narrator voice; the per-character voices are derived deterministically (see
``storycast.narration.service``).  Results are published as ``assets.kind="narration"``
so the browser player and the exported video share the same audio.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ...config import Settings
from ...narration import (
    DEFAULT_NARRATOR,
    NARRATOR_VOICES,
    VOICE_CATALOG,
    NarrationError,
    generate_book_narration,
)
from ...schemas.narration import (
    NarrationPageOut,
    NarrationRequest,
    NarrationResult,
    NarrationVoiceCatalog,
    VoiceOptionOut,
)
from ...storage.db import Storage
from ...storage.files import FileStore
from ..deps import get_app_settings, get_files_dep, get_storage_dep, get_tracer_dep

router = APIRouter(tags=["narration"])


@router.get("/narration/voices", response_model=NarrationVoiceCatalog, summary="可选配音音色")
def list_voices() -> NarrationVoiceCatalog:
    return NarrationVoiceCatalog(
        narrator_voices=[VoiceOptionOut(**voice.as_dict()) for voice in NARRATOR_VOICES],
        character_voices=[VoiceOptionOut(**voice.as_dict()) for voice in VOICE_CATALOG],
        default_narrator=DEFAULT_NARRATOR,
    )


def _summarize(storage: Storage, book_id: str) -> NarrationResult:
    existing = storage.find("assets", {"book_id": book_id, "kind": "narration"})
    pages: list[NarrationPageOut] = []
    voice_map: dict[str, str] = {}
    narrator_voice = ""
    for row in existing:
        meta = row.get("meta_json") or {}
        path = Path(row.get("path", ""))
        if not path.exists():
            continue
        voice_map = meta.get("voice_map") or voice_map
        narrator_voice = meta.get("narrator_voice") or narrator_voice
        speakers = meta.get("speakers") or []
        pages.append(
            NarrationPageOut(
                page_id=row["owner_id"],
                page_index=int(meta.get("page_index") or 0),
                url=row.get("url", ""),
                duration=float(meta.get("duration") or 0),
                speakers=speakers,
                cached=True,
            )
        )
    pages.sort(key=lambda item: item.page_index)
    return NarrationResult(
        book_id=book_id,
        narrator_voice=narrator_voice,
        voice_map=voice_map,
        pages=pages,
        cached=len(pages),
    )


@router.get("/books/{book_id}/narration", response_model=NarrationResult, summary="绘本现有配音")
def get_narration(book_id: str, storage: Storage = Depends(get_storage_dep)) -> NarrationResult:
    if storage.get("books", book_id) is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    return _summarize(storage, book_id)


@router.post("/books/{book_id}/narration", response_model=NarrationResult, summary="按选定音色生成/重配整本")
async def generate_narration(
    book_id: str,
    payload: NarrationRequest,
    storage: Storage = Depends(get_storage_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
    tracer=Depends(get_tracer_dep),
) -> NarrationResult:
    try:
        with tracer.span("narration.generate", kind="character", book_id=book_id, provider="qwen3-tts-flash") as span:
            span.set("narrator_voice", payload.narrator_voice or DEFAULT_NARRATOR)
            span.set("pages", len(payload.page_ids) or 0)
            result: dict[str, Any] = await generate_book_narration(
                storage=storage,
                files=files,
                settings=settings,
                book_id=book_id,
                narrator_voice=payload.narrator_voice,
                character_voices=payload.character_voices,
                page_ids=payload.page_ids or None,
                force=payload.force,
            )
            span.set("generated", result["generated"])
            span.set("cached", result["cached"])
            if result["degraded"]:
                span.mark_degraded(result["reason"])
    except NarrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return NarrationResult(**result)
