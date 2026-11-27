"""Character stage routes: stage payload + per-character speech."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...config import Settings
from ...narration.service import NarrationError, build_voice_map, load_voice_overrides, save_voice_overrides
from ...narration.voices import DEFAULT_NARRATOR, NARRATOR_VOICES, VOICE_CATALOG, VOICE_BY_ID
from ...schemas.narration import VoiceOptionOut
from ...schemas.stage import (
    BookVoiceSettings,
    CharacterVoiceSetting,
    CharacterVoiceUpdate,
    SpeakRequest,
    SpeakResult,
    StageBook,
)
from ...stage import build_stage, speak_line
from ...storage.db import Storage
from ...storage.files import FileStore
from ..deps import get_app_settings, get_files_dep, get_storage_dep, get_tracer_dep

router = APIRouter(tags=["stage"])


@router.get("/books/{book_id}/stage", response_model=StageBook, summary="角色舞台数据")
def get_stage(book_id: str, narrator_voice: str = "", storage: Storage = Depends(get_storage_dep)) -> StageBook:
    try:
        return StageBook(**build_stage(storage, book_id, narrator_voice))
    except NarrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.post("/characters/{character_id}/speak", response_model=SpeakResult, summary="角色说一句台词")
async def character_speak(
    character_id: str,
    payload: SpeakRequest,
    storage: Storage = Depends(get_storage_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
    tracer=Depends(get_tracer_dep),
) -> SpeakResult:
    try:
        with tracer.span("character.speak", kind="dialogue", provider="qwen3-tts-flash") as span:
            span.set("character_id", character_id)
            result = await speak_line(
                storage=storage,
                files=files,
                settings=settings,
                character_id=character_id,
                text=payload.text,
            )
            span.set("voice", result["voice"])
            span.set("duration", result["duration"])
    except NarrationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return SpeakResult(**result)


def _voice_settings(storage: Storage, book_id: str) -> BookVoiceSettings:
    book = storage.get("books", book_id)
    if book is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    characters = storage.find("characters", {"book_id": book_id})
    default_map = build_voice_map(characters, DEFAULT_NARRATOR)
    persisted_narrator, persisted = load_voice_overrides(storage, book_id)
    items: list[CharacterVoiceSetting] = []
    ordered = sorted(characters, key=lambda row: 0 if "主角" in str(row.get("role")) else 1)
    for character in ordered:
        character_id = str(character["id"])
        name = str(character.get("name") or "")
        default_voice = default_map.get(name, "")
        items.append(
            CharacterVoiceSetting(
                character_id=character_id,
                name=name,
                role=str(character.get("role") or ""),
                voice=persisted.get(character_id) or default_voice,
                default_voice=default_voice,
            )
        )
    return BookVoiceSettings(
        book_id=book_id,
        narrator_voice=persisted_narrator or DEFAULT_NARRATOR,
        characters=items,
        narrator_options=[VoiceOptionOut(**voice.as_dict()) for voice in NARRATOR_VOICES],
        character_options=[VoiceOptionOut(**voice.as_dict()) for voice in VOICE_CATALOG],
    )


@router.get("/books/{book_id}/voices", response_model=BookVoiceSettings, summary="角色与旁白音色设置")
def get_voice_settings(book_id: str, storage: Storage = Depends(get_storage_dep)) -> BookVoiceSettings:
    return _voice_settings(storage, book_id)


@router.put("/books/{book_id}/character-voices", response_model=BookVoiceSettings, summary="保存角色音色")
def update_character_voices(
    book_id: str,
    payload: CharacterVoiceUpdate,
    storage: Storage = Depends(get_storage_dep),
) -> BookVoiceSettings:
    if storage.get("books", book_id) is None:
        raise HTTPException(status_code=404, detail="绘本不存在")
    character_ids = {str(row["id"]) for row in storage.find("characters", {"book_id": book_id})}
    unknown = [character_id for character_id in payload.voices if character_id not in character_ids]
    if unknown:
        raise HTTPException(status_code=400, detail=f"角色不属于该绘本：{unknown}")
    invalid = [voice for voice in payload.voices.values() if voice not in VOICE_BY_ID]
    if invalid:
        raise HTTPException(status_code=400, detail=f"未知音色：{invalid}")
    save_voice_overrides(storage, book_id, payload.voices, payload.narrator_voice)
    return _voice_settings(storage, book_id)
