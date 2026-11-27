"""Character stage: cutout sprites + per-character lines + per-character speech.

The React player renders the page illustration (or its page_video loop) as a stage,
then overlays each on-page character as a transparent cutout sprite animated with
Motion.  This is the "characters can act and speak" layer:

* **acting** — the browser animates entrances, idle bobbing and tap reactions from the
  cutout PNG; no per-page manual layering (Lottie/Rive) is needed, so it stays cheap
  for a batch picture-book workbench;
* **speaking** — every character has a deterministic voice from the narration voice
  map; ``POST /api/characters/{id}/speak`` synthesises that character's line with its
  own voice (content-addressed cache) and the player shows a speech bubble + audio.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

from ..config import Settings
from ..narration.service import (
    DEFAULT_NARRATOR,
    NarrationError,
    build_voice_map,
    load_voice_overrides,
    split_narration,
    synthesize_segment,
)
from ..narration.voices import NARRATOR_SPEAKER, VOICE_BY_ID
from ..schemas.common import utc_now
from ..storage.db import Storage
from ..storage.files import FileStore

logger = logging.getLogger("storycast.stage")

MAX_LINE_CHARS = 120


def _asset_urls(storage: Storage, book_id: str) -> dict[tuple[str, str], str]:
    """(kind, owner_id) -> url for the assets the stage needs."""
    urls: dict[tuple[str, str], str] = {}
    for row in storage.find("assets", {"book_id": book_id}):
        kind = str(row.get("kind") or "")
        if kind not in {"illustration", "page_video", "cutout", "character_image", "avatar"}:
            continue
        key = (kind, str(row.get("owner_id") or ""))
        if key not in urls:
            urls[key] = str(row.get("url") or "")
    return urls


def build_stage(storage: Storage, book_id: str, narrator_voice: str = "") -> dict[str, Any]:
    """Assemble the per-page character stage payload for the player."""
    book = storage.get("books", book_id)
    if book is None:
        raise NarrationError("绘本不存在", status_code=404)
    characters = storage.find("characters", {"book_id": book_id})
    persisted_narrator, persisted_voices = load_voice_overrides(storage, book_id)
    narrator = narrator_voice or persisted_narrator or DEFAULT_NARRATOR
    voice_map = build_voice_map(characters, narrator)
    name_by_id = {str(row.get("id")): str(row.get("name") or "") for row in characters}
    for character_id, voice in persisted_voices.items():
        name = name_by_id.get(character_id)
        if name:
            voice_map[name] = voice
    urls = _asset_urls(storage, book_id)

    pages = storage.find("pages", {"book_id": book_id}, order_by="index_no ASC")
    stage_pages: list[dict[str, Any]] = []
    for page in pages:
        raw_names = page.get("character_names") or []
        names = [str(name) for name in raw_names] if isinstance(raw_names, list) else []
        # split_narration gives us speaker-attributed dialogue lines for this page
        segments = split_narration(page.get("text") or "", [n for n in names if n in voice_map], list(voice_map))
        lines: dict[str, list[str]] = {}
        for speaker, text in segments:
            if speaker == NARRATOR_SPEAKER:
                continue
            lines.setdefault(speaker, []).append(text)

        stage_characters: list[dict[str, Any]] = []
        for character in characters:
            name = str(character.get("name") or "")
            if name not in names:
                continue
            cid = str(character["id"])
            cutout = urls.get(("cutout", cid), "")
            if not cutout:
                continue
            stage_characters.append(
                {
                    "character_id": cid,
                    "name": name,
                    "role": str(character.get("role") or ""),
                    "cutout_url": cutout,
                    "avatar_url": urls.get(("cutout", cid), "") or urls.get(("character_image", cid), ""),
                    "voice": voice_map.get(name, ""),
                    "catchphrase": str(character.get("catchphrase") or ""),
                    "personality": str(character.get("personality") or ""),
                    "lines": lines.get(name, []),
                }
            )
        if not stage_characters:
            continue
        stage_pages.append(
            {
                "page_id": page["id"],
                "page_index": int(page.get("index_no") or 0),
                "title": str(page.get("title") or ""),
                "text": str(page.get("text") or ""),
                "interaction_hint": str(page.get("interaction_hint") or ""),
                "illustration_url": urls.get(("illustration", page["id"]), ""),
                "video_url": urls.get(("page_video", page["id"]), ""),
                "characters": stage_characters,
            }
        )
    return {
        "book_id": book_id,
        "title": str(book.get("title") or ""),
        "style": str(book.get("style") or ""),
        "narrator_voice": voice_map.get(NARRATOR_SPEAKER, DEFAULT_NARRATOR),
        "pages": stage_pages,
        "provider": "cutout+motion",
        "degraded": False,
        "reason": "",
    }



def _media_duration(path: Path) -> float:
    """Best-effort duration.

    DashScope TTS wav headers carry a bogus ``nframes`` field, so ffprobe is tried
    first; if ffprobe is unavailable the duration is estimated from the byte size and
    the (valid) channel/sample-rate header fields.
    """
    import subprocess
    import wave

    try:
        with wave.open(str(path), "rb") as handle:
            channels, sample_width, rate = handle.getnchannels(), handle.getsampwidth(), handle.getframerate()
            frames = handle.getnframes()
        if rate > 0:
            seconds = frames / float(rate)
            if 0 < seconds < 120:
                return round(seconds, 2)
            estimated = max(0.0, (path.stat().st_size - 44) / float(rate * channels * sample_width))
            if 0 < estimated < 120:
                return round(estimated, 2)
    except (wave.Error, EOFError, OSError):
        pass
    try:
        output = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=True,
        )
        return round(float(json.loads(output.stdout)["format"]["duration"]), 2)
    except Exception:  # pragma: no cover - ffprobe missing
        return 0.0


async def speak_line(
    *,
    storage: Storage,
    files: FileStore,
    settings: Settings,
    character_id: str,
    text: str,
) -> dict[str, Any]:
    """Synthesise one line with the character's own voice (cached by text+voice)."""
    character = storage.get("characters", character_id)
    if character is None:
        raise NarrationError("角色不存在", status_code=404)
    line = (text or "").strip()[:MAX_LINE_CHARS]
    if not line:
        raise NarrationError("台词不能为空", status_code=400)
    api_key = (settings.image_api_key or "").strip()
    if not api_key:
        raise NarrationError("未配置 DashScope Key，无法合成角色语音", status_code=503)

    characters = storage.find("characters", {"book_id": str(character.get("book_id") or "")})
    _, persisted_voices = load_voice_overrides(storage, str(character.get("book_id") or ""))
    voice_map = build_voice_map(characters, DEFAULT_NARRATOR)
    voice = persisted_voices.get(character_id) or voice_map.get(str(character.get("name") or ""), "")
    if voice not in VOICE_BY_ID:
        raise NarrationError("该角色没有可用的音色映射", status_code=400)

    cache_dir = Path(settings.data_dir) / "speech_cache"
    digest = hashlib.sha256(f"{voice}|{line}".encode("utf-8")).hexdigest()[:24]
    wav = cache_dir / f"{digest}.wav"

    if not wav.exists() or wav.stat().st_size < 1000:
        synthesized = await synthesize_segment(line, voice, api_key, cache_dir)
        if synthesized is None:
            raise NarrationError("角色语音合成失败", status_code=502)
        wav = synthesized
    stored = files.copy(wav, name=f"{character_id}-{digest}.wav", subdir=f"speech/{character.get('book_id')}")
    return {
        "character_id": character_id,
        "name": str(character.get("name") or ""),
        "voice": voice,
        "url": stored.url,
        "duration": _media_duration(wav),
        "provider": "qwen3-tts-flash",
        "degraded": False,
        "created_at": utc_now(),
    }


__all__ = ["build_stage", "speak_line"]
