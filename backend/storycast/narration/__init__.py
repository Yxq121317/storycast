"""Narration: voice catalog, script splitting, per-page / per-character TTS.

The dynamic classroom needs the same two things the interview script describes:

* **角色-音色语义映射** — deterministic mapping from character attributes/keywords to a
  TTS voice (the LLM extracts characters; the mapping stays rule-based and testable);
* **按页/按角色 TTS** — a page is split into narration + quoted character lines, every
  line is synthesised with its speaker's voice and cached by ``sha256(voice+text)``.

``scripts/book_video.py`` uses the voice catalog/script helpers from this package, and
``POST /api/books/{id}/narration`` regenerates narration with a teacher-selected
narrator voice (the player exposes it as a dropdown).
"""

from .service import (
    DEFAULT_NARRATOR,
    NarrationError,
    build_voice_map,
    detect_speaker,
    generate_book_narration,
    pick_voice,
    split_narration,
)
from .voices import NARRATOR_VOICES, VOICE_BY_ID, VOICE_CATALOG, VoiceOption

__all__ = [
    "DEFAULT_NARRATOR",
    "NarrationError",
    "NARRATOR_VOICES",
    "VOICE_BY_ID",
    "VOICE_CATALOG",
    "VoiceOption",
    "build_voice_map",
    "detect_speaker",
    "generate_book_narration",
    "pick_voice",
    "split_narration",
]
