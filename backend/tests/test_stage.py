"""Character stage tests: cutout sprites, per-page lines, per-character speech.

TTS is monkeypatched (no network): the contract that matters is that the API returns
a playable speech wav URL with the character's own voice id and a sane duration.
"""

from __future__ import annotations

import io
import wave

import pytest

import storycast.stage as stage_module
from storycast.narration.service import NarrationError
from storycast.schemas.stage import SpeakResult
from storycast.storage.files import FileStore


def _png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGBA", (256, 256), (240, 220, 200, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def _wav_bytes(seconds: float = 0.2, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


@pytest.fixture()
def stage_book(client, storage, book, settings):
    """One page with a cutout protagonist and one quoted line."""
    files = FileStore(root=settings.asset_dir)
    character = storage.insert(
        "characters", {"book_id": book["id"], "name": "壮壮", "role": "主角", "catchphrase": "我不要吃蔬菜！"}
    )
    stored = files.save_bytes(_png_bytes(), name="cutout.png", subdir=f"characters/{character['id']}")
    storage.insert(
        "assets",
        {
            "book_id": book["id"],
            "owner_type": "character",
            "owner_id": character["id"],
            "kind": "cutout",
            "path": str(stored.path),
            "url": stored.url,
            "mime": "image/png",
            "width": 256,
            "height": 256,
        },
    )
    page = storage.insert(
        "pages",
        {
            "book_id": book["id"],
            "index_no": 1,
            "title": "壮壮只爱吃肉",
            "text": "壮壮把蔬菜碗推开：“我不要吃蔬菜！”",
            "character_names": ["壮壮"],
        },
    )
    return {"book": book, "character": character, "page": page}


def test_stage_payload(client, stage_book):
    book = stage_book["book"]
    response = client.get(f"/api/books/{book['id']}/stage")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["provider"] == "cutout+motion"
    page = next(item for item in payload["pages"] if item["page_id"] == stage_book["page"]["id"])
    assert len(page["characters"]) == 1
    character = page["characters"][0]
    assert character["name"] == "壮壮"
    assert character["voice"] == "Dylan"  # 男声主角，与旁白音色区分
    assert character["cutout_url"].startswith("/assets/characters/")
    assert character["lines"] == ["我不要吃蔬菜！"]


async def test_stage_skips_pages_without_cutout(client, storage, book):
    storage.insert(
        "pages",
        {"book_id": book["id"], "index_no": 1, "title": "空页", "text": "小兔子出发了。", "character_names": []},
    )
    payload = client.get(f"/api/books/{book['id']}/stage").json()
    assert payload["pages"] == []


async def test_speak_uses_character_voice(client, stage_book, monkeypatch):
    calls: list[tuple[str, str]] = []

    async def fake_synthesize(text, voice, api_key, cache_dir, attempts=2):
        calls.append((text, voice))
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / "fake.wav"
        target.write_bytes(_wav_bytes())
        return target

    monkeypatch.setattr(stage_module, "synthesize_segment", fake_synthesize)
    character = stage_book["character"]
    response = client.post(f"/api/characters/{character['id']}/speak", json={"text": "我壮壮才不吃蔬菜呢！"})
    assert response.status_code == 200, response.text
    payload = SpeakResult(**response.json())
    assert payload.voice == "Dylan"
    assert payload.url.startswith("/assets/speech/")
    assert 0.1 <= payload.duration <= 2.0
    assert calls == [("我壮壮才不吃蔬菜呢！", "Dylan")]


async def test_speak_requires_key_and_valid_character(stage_book, storage, settings):
    character = stage_book["character"]
    files = FileStore(root=settings.asset_dir)
    with pytest.raises(NarrationError) as exc:
        await stage_module.speak_line(
            storage=storage,
            files=files,
            settings=settings.with_overrides(image_api_key=""),
            character_id=character["id"],
            text="你好",
        )
    assert exc.value.status_code == 503


def test_speak_unknown_character_404(client):
    response = client.post("/api/characters/ch_missing/speak", json={"text": "你好"})
    assert response.status_code == 404


def test_voice_settings_persist_and_apply(client, stage_book, monkeypatch):
    book = stage_book["book"]
    character = stage_book["character"]

    initial = client.get(f"/api/books/{book['id']}/voices")
    assert initial.status_code == 200
    payload = initial.json()
    assert payload["narrator_voice"] == "Chelsie"
    assert payload["characters"][0]["voice"] == "Dylan"
    assert len(payload["character_options"]) >= 8

    updated = client.put(
        f"/api/books/{book['id']}/character-voices",
        json={"voices": {character["id"]: "Ethan"}},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["characters"][0]["voice"] == "Ethan"

    stage = client.get(f"/api/books/{book['id']}/stage").json()
    page = next(item for item in stage["pages"] if item["page_id"] == stage_book["page"]["id"])
    assert page["characters"][0]["voice"] == "Ethan"

    async def fake_synthesize(text, voice, api_key, cache_dir, attempts=2):
        cache_dir.mkdir(parents=True, exist_ok=True)
        target = cache_dir / "fake.wav"
        target.write_bytes(_wav_bytes())
        return target

    monkeypatch.setattr(stage_module, "synthesize_segment", fake_synthesize)
    speak = client.post(f"/api/characters/{character['id']}/speak", json={"text": "你好呀"}).json()
    assert speak["voice"] == "Ethan"


def test_voice_settings_validation(client, stage_book):
    book = stage_book["book"]
    assert client.put(f"/api/books/{book['id']}/character-voices", json={"voices": {"ch_missing": "Ethan"}}).status_code == 400
    assert client.put(f"/api/books/{book['id']}/character-voices", json={"voices": {stage_book["character"]["id"]: "NoSuchVoice"}}).status_code == 400
    assert client.get("/api/books/bk_missing/voices").status_code == 404
