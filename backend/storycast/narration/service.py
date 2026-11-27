"""Per-page / per-character narration generation with content-addressed caching.

The page script is split into narration + quoted character lines; every line is
synthesised with its speaker's voice.  Audio segments are cached by
``sha256(voice + text)`` (editing one sentence only re-synthesises that sentence) and
the concatenated page wav is published as ``assets.kind="narration"`` so the React
player can play the same voices in the browser.  A voice-signature suffix in the
published filename busts browser caches when the teacher picks another narrator voice.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import subprocess
import wave
from pathlib import Path
from typing import Any

import httpx

from ..config import Settings
from ..schemas.common import utc_now
from ..storage.db import Storage
from ..storage.files import FileStore
from .voices import (
    DEFAULT_NARRATOR,
    DEFAULT_PROTAGONIST_VOICE,
    FEMALE_HINTS,
    FEMALE_POOL,
    MALE_HINTS,
    MALE_POOL,
    NARRATOR_SPEAKER,
    VOICE_BY_ID,
)

logger = logging.getLogger("storycast.narration")

TTS_ENDPOINT = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
TTS_MODEL = "qwen3-tts-flash"
SPEECH_VERB = re.compile(r"(说|问|喊|回答|道|嘟囔|笑着|轻声|大声|嚷)")
MAX_SEGMENT_CHARS = 900
SEGMENT_GAP_SECONDS = 0.18

NARRATOR_SLOT = "__narrator__"


def load_voice_overrides(storage: Storage, book_id: str) -> tuple[str, dict[str, str]]:
    """Return ``(narrator_voice, {character_id: voice})`` persisted for this book."""
    narrator = ""
    by_character: dict[str, str] = {}
    for row in storage.find("book_voices", {"book_id": book_id}):
        character_id = str(row.get("character_id") or "")
        voice = str(row.get("voice") or "")
        if voice not in VOICE_BY_ID:
            continue
        if character_id == NARRATOR_SLOT:
            narrator = voice
        else:
            by_character[character_id] = voice
    return narrator, by_character


def save_voice_overrides(
    storage: Storage,
    book_id: str,
    character_voices: dict[str, str],
    narrator_voice: str = "",
) -> None:
    """Upsert per-book voices (``character_id -> voice``; narrator uses a sentinel id)."""
    for voice in character_voices.values():
        if voice not in VOICE_BY_ID:
            raise NarrationError(f"未知音色：{voice}")
    if narrator_voice and narrator_voice not in VOICE_BY_ID:
        raise NarrationError(f"未知旁白音色：{narrator_voice}")
    existing = {str(row.get("character_id")): row for row in storage.find("book_voices", {"book_id": book_id})}
    now = utc_now()

    def upsert(character_id: str, voice: str) -> None:
        row = existing.get(character_id)
        if row:
            storage.update("book_voices", row["id"], {"voice": voice, "updated_at": now})
        else:
            storage.insert(
                "book_voices",
                {
                    "book_id": book_id,
                    "character_id": character_id,
                    "voice": voice,
                    "created_at": now,
                    "updated_at": now,
                },
            )

    for character_id, voice in character_voices.items():
        upsert(str(character_id), voice)
    if narrator_voice:
        upsert(NARRATOR_SLOT, narrator_voice)





class NarrationError(RuntimeError):
    """Narration generation failed (validation, missing key, TTS error)."""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# --- script splitting --------------------------------------------------------


def detect_speaker(window: str, names: list[str], default: str) -> str:
    """Pick the speaker for a quoted line from the text right before the quote.

    Only the last sentence fragment of the window is inspected, then the leftmost
    name whose following ≤10 chars contain a speech verb wins:
    ``妈妈抱起小兔子，笑着说：`` → 妈妈, ``小兔子指着红毛线说：`` → 小兔子.
    """
    fragment = re.split(r"[。！？；!?;\n]", window)[-1]
    best: tuple[int, str] | None = None
    for name in names:
        for match in re.finditer(re.escape(name), fragment):
            tail = fragment[match.end() : match.end() + 10]
            if SPEECH_VERB.search(tail):
                if best is None or match.start() < best[0]:
                    best = (match.start(), name)
    return best[1] if best else default


def split_narration(page_text: str, page_names: list[str], all_names: list[str]) -> list[tuple[str, str]]:
    """Split a page into ``(speaker, text)`` segments: narration + quoted lines."""
    text = (page_text or "").strip()
    if not text:
        return []
    default_speaker = page_names[0] if page_names else NARRATOR_SPEAKER
    segments: list[tuple[str, str]] = []
    cursor = 0
    for match in re.finditer(r"[“\"]([^”\"]{1,80})[”\"]", text):
        before = text[cursor : match.start()].strip()
        if before:
            segments.append((NARRATOR_SPEAKER, before))
        window = text[max(0, match.start() - 60) : match.start()]
        speaker = detect_speaker(window, page_names or all_names, default_speaker)
        segments.append((speaker, match.group(1).strip()))
        cursor = match.end()
    tail = text[cursor:].strip()
    if tail:
        segments.append((NARRATOR_SPEAKER, tail))
    return segments or [(NARRATOR_SPEAKER, text)]


# --- voice mapping -----------------------------------------------------------


def _gender_hint(character: dict[str, Any]) -> str:
    """Infer male / female / unknown from name + appearance + role keywords."""
    name = str(character.get("name") or "")
    role = str(character.get("role") or "")
    gender = str(character.get("gender") or "")
    age = str(character.get("age") or "")
    species = str(character.get("species") or "")
    appearance = str(character.get("appearance") or "")
    haystack = f"{name}{role}{gender}{age}{species}{appearance}"
    if "女" in gender:
        return "female"
    if "男" in gender:
        return "male"
    if any(hint in haystack for hint in MALE_HINTS):
        return "male"
    if any(hint in haystack for hint in FEMALE_HINTS):
        return "female"
    return "unknown"


def pick_voice(character: dict[str, Any], used: set[str], narrator_voice: str = DEFAULT_NARRATOR) -> str:
    """Deterministic role→voice mapping; avoids two on-stage characters sharing a voice.

    主角优先用「孩童音 + 与旁白不同性别倾向」的音色（男主角 Dylan / 女主角 Sunny），
    这样旁白与角色对白在音高和音色上都能明显区分，不会听起来像同一个人在念。
    """
    hint = _gender_hint(character)
    if "主角" in str(character.get("role") or ""):
        return "Dylan" if hint == "male" else ("Sunny" if hint == "female" else DEFAULT_PROTAGONIST_VOICE)

    candidates = list(MALE_POOL) if hint == "male" else list(FEMALE_POOL) if hint == "female" else list(FEMALE_POOL) + list(MALE_POOL)
    if hint == "unknown":
        index = int(hashlib.sha256(str(character.get("name") or "").encode("utf-8")).hexdigest()[:6], 16) % len(candidates)
        candidates = candidates[index:] + candidates[:index]

    for voice in candidates:
        if voice not in used and voice != narrator_voice:
            return voice
    for voice in candidates:
        if voice not in used:
            return voice
    return candidates[0]


def build_voice_map(
    characters: list[dict[str, Any]],
    narrator_voice: str = DEFAULT_NARRATOR,
) -> dict[str, str]:
    """Return ``{"旁白": narrator, <character name>: voice, ...}``."""
    if narrator_voice not in VOICE_BY_ID:
        raise NarrationError(f"未知旁白音色：{narrator_voice}")
    mapping: dict[str, str] = {NARRATOR_SPEAKER: narrator_voice}
    used: set[str] = {"Cherry", "Sunny", "Dylan", narrator_voice}
    ordered = sorted(characters, key=lambda item: 0 if "主角" in str(item.get("role")) else 1)
    for character in ordered:
        name = str(character.get("name") or "")
        if not name or name in mapping:
            continue
        voice = pick_voice(character, used, narrator_voice)
        mapping[name] = voice
        used.add(voice)
    return mapping


# --- TTS ---------------------------------------------------------------------


async def _tts_once(text: str, voice: str, api_key: str) -> bytes | None:
    payload = {"model": TTS_MODEL, "input": {"text": text[:MAX_SEGMENT_CHARS], "voice": voice}}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(TTS_ENDPOINT, headers=headers, json=payload)
        response.raise_for_status()
        info = (response.json().get("output", {}).get("audio") or {})
        url = info.get("url")
        if not url:
            return None
        audio = await client.get(url, timeout=60.0, follow_redirects=True)
        audio.raise_for_status()
        return audio.content


async def synthesize_segment(
    text: str,
    voice: str,
    api_key: str,
    cache_dir: Path,
    *,
    attempts: int = 2,
) -> Path | None:
    """Content-addressed TTS cache: same voice+text never hits the API twice."""
    digest = hashlib.sha256(f"{voice}|{text}".encode("utf-8")).hexdigest()[:32]
    target = cache_dir / f"{digest}.wav"
    if target.exists() and target.stat().st_size > 1000:
        return target
    cache_dir.mkdir(parents=True, exist_ok=True)
    for attempt in range(attempts):
        try:
            data = await _tts_once(text, voice, api_key)
            if data:
                target.write_bytes(data)
                return target
        except Exception as exc:  # noqa: BLE001 - fall back to next voice/attempt
            logger.info("TTS(%s) attempt %s failed: %s", voice, attempt + 1, type(exc).__name__)
    return None


def _wav_params(path: Path) -> tuple[int, int, int] | None:
    try:
        with wave.open(str(path), "rb") as handle:
            return handle.getnchannels(), handle.getsampwidth(), handle.getframerate()
    except (wave.Error, EOFError, OSError):
        return None


def concat_wavs(parts: list[Path], target: Path, gap_seconds: float = SEGMENT_GAP_SECONDS) -> bool:
    """Concatenate PCM wav segments (with a short pause) using the stdlib ``wave``."""
    if not parts:
        return False
    params = _wav_params(parts[0])
    if params is None:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with wave.open(str(target), "wb") as output:
            output.setnchannels(params[0])
            output.setsampwidth(params[1])
            output.setframerate(params[2])
            silence = b"\x00" * int(params[1] * params[0] * params[2] * gap_seconds)
            for index, part in enumerate(parts):
                if _wav_params(part) != params:
                    raise NarrationError("TTS 音频格式不一致，无法拼接")
                with wave.open(str(part), "rb") as handle:
                    output.writeframes(handle.readframes(handle.getnframes()))
                if index < len(parts) - 1 and silence:
                    output.writeframes(silence)
        return target.exists() and target.stat().st_size > 1000
    except (wave.Error, EOFError, OSError) as exc:  # pragma: no cover - fallback path
        logger.warning("stdlib wav concat failed (%s); trying ffmpeg", exc)
        return _concat_with_ffmpeg(parts, target)


def _concat_with_ffmpeg(parts: list[Path], target: Path) -> bool:  # pragma: no cover - rare
    listing = target.with_suffix(".txt")
    listing.write_text("\n".join(f"file '{part.as_posix()}'" for part in parts), encoding="utf-8")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(target)],
            check=True,
        )
        return target.exists() and target.stat().st_size > 1000
    except (OSError, subprocess.CalledProcessError):
        return False
    finally:
        listing.unlink(missing_ok=True)


def wav_duration(path: Path) -> float:
    params = _wav_params(path)
    if params is None:
        return 0.0
    try:
        with wave.open(str(path), "rb") as handle:
            return round(handle.getnframes() / float(params[2] or 1), 2)
    except (wave.Error, EOFError, OSError):
        return 0.0


# --- book-level orchestration ------------------------------------------------


def _page_names(page: dict[str, Any], voice_map: dict[str, str]) -> list[str]:
    raw = page.get("character_names") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = []
    return [str(name) for name in raw if str(name) in voice_map]


async def generate_book_narration(
    *,
    storage: Storage,
    files: FileStore,
    settings: Settings,
    book_id: str,
    narrator_voice: str = "",
    character_voices: dict[str, str] | None = None,
    page_ids: list[str] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """(Re)generate narration for a book and publish it as narration assets."""
    book = storage.get("books", book_id)
    if book is None:
        raise NarrationError("绘本不存在", status_code=404)
    narrator = (narrator_voice or DEFAULT_NARRATOR).strip()
    if narrator not in VOICE_BY_ID:
        raise NarrationError(f"未知旁白音色：{narrator}")

    characters = storage.find("characters", {"book_id": book_id})
    persisted_narrator, persisted_voices = load_voice_overrides(storage, book_id)
    if not narrator_voice and persisted_narrator:
        narrator = persisted_narrator
    voice_map = build_voice_map(characters, narrator)
    character_name_by_id = {str(row.get("id")): str(row.get("name") or "") for row in characters}
    for character_id, voice in persisted_voices.items():
        name = character_name_by_id.get(character_id)
        if name:
            voice_map[name] = voice
    for name, voice in (character_voices or {}).items():
        voice = (voice or "").strip()
        if not voice:
            continue
        if voice not in VOICE_BY_ID:
            raise NarrationError(f"未知角色音色：{voice}")
        voice_map[str(name)] = voice

    pages = storage.find("pages", {"book_id": book_id}, order_by="index_no ASC")
    if page_ids:
        wanted = set(page_ids)
        pages = [page for page in pages if page["id"] in wanted]
    if not pages:
        raise NarrationError("这本绘本还没有可配音的页面", status_code=400)

    api_key = (settings.image_api_key or "").strip()
    if not api_key:
        raise NarrationError(
            "未配置 DashScope IMAGE_API_KEY，无法生成配音（可先用浏览器旁白）", status_code=503
        )

    cache_dir = Path(settings.data_dir) / "narration_cache"
    signature = hashlib.sha256(
        json.dumps(voice_map, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:8]
    semaphore = asyncio.Semaphore(2)
    results: dict[str, dict[str, Any]] = {}
    generated = 0
    cached = 0
    failures: list[str] = []

    async def render_page(page: dict[str, Any]) -> None:
        nonlocal generated, cached
        page_index = int(page.get("index_no") or 0)
        names = _page_names(page, voice_map)
        segments = split_narration(page.get("text") or "", names, [key for key in voice_map if key != NARRATOR_SPEAKER])
        speakers = [{"speaker": speaker, "voice": voice_map.get(speaker, narrator)} for speaker, _ in segments]

        existing = storage.find_one(
            "assets", {"book_id": book_id, "owner_type": "page", "owner_id": page["id"], "kind": "narration"}
        )
        if (
            not force
            and existing
            and (existing.get("meta_json") or {}).get("signature") == signature
            and Path(existing.get("path", "")).exists()
        ):
            meta = existing.get("meta_json") or {}
            results[page["id"]] = {
                "page_id": page["id"],
                "page_index": page_index,
                "url": existing.get("url", ""),
                "duration": float(meta.get("duration") or 0),
                "speakers": meta.get("speakers") or speakers,
                "cached": True,
            }
            cached += 1
            return

        async with semaphore:
            parts: list[Path] = []
            for speaker, text in segments:
                voice = voice_map.get(speaker, narrator)
                part = await synthesize_segment(text, voice, api_key, cache_dir)
                if part is None and voice != narrator:
                    part = await synthesize_segment(text, narrator, api_key, cache_dir)
                if part is not None:
                    parts.append(part)
            if not parts:
                failures.append(f"第 {page_index} 页")
                return
            page_wav = cache_dir / f"page-{page['id']}-{signature}.wav"
            if not concat_wavs(parts, page_wav):
                failures.append(f"第 {page_index} 页")
                return
            duration = wav_duration(page_wav)
            stored = files.copy(page_wav, name=f"page-{page_index:02d}-{signature}.wav", subdir=f"narration/{book_id}")
            payload = {
                "book_id": book_id,
                "owner_type": "page",
                "owner_id": page["id"],
                "kind": "narration",
                "path": str(stored.path),
                "url": stored.url,
                "mime": "audio/wav",
                "width": 0,
                "height": 0,
                "provider": TTS_MODEL,
                "prompt": "",
                "meta_json": {
                    "page_index": page_index,
                    "narrator_voice": narrator,
                    "voice_map": voice_map,
                    "speakers": speakers,
                    "duration": duration,
                    "signature": signature,
                    "generated_at": utc_now(),
                },
            }
            if existing:
                storage.update("assets", existing["id"], payload)
            else:
                storage.insert("assets", payload)
            results[page["id"]] = {
                "page_id": page["id"],
                "page_index": page_index,
                "url": stored.url,
                "duration": duration,
                "speakers": speakers,
                "cached": False,
            }
            generated += 1

    await asyncio.gather(*(render_page(page) for page in pages))

    ordered = [results[page["id"]] for page in pages if page["id"] in results]
    ordered.sort(key=lambda item: item["page_index"])
    degraded = bool(failures)
    return {
        "book_id": book_id,
        "narrator_voice": narrator,
        "voice_map": voice_map,
        "pages": ordered,
        "generated": generated,
        "cached": cached,
        "provider": TTS_MODEL,
        "degraded": degraded,
        "reason": ("部分页面配音失败：" + "、".join(failures)) if failures else "",
    }


__all__ = [
    "DEFAULT_NARRATOR",
    "NarrationError",
    "build_voice_map",
    "concat_wavs",
    "detect_speaker",
    "generate_book_narration",
    "pick_voice",
    "split_narration",
    "synthesize_segment",
    "wav_duration",
]
