"""Offline narration tests: voice catalog, script splitting, TTS cache and publishing.

Real TTS is never called in tests: ``synthesize_segment`` is monkeypatched with a
deterministic wav writer, so the publishing path (assets + meta + voice signature) is
exercised without network.  ``NarrationResult`` publishing is what the React player
reads, so it must stay schema-valid.
"""

from __future__ import annotations

import hashlib
import io
import wave

import pytest

from storycast.narration import service as narration_service
from storycast.storage.files import FileStore
from storycast.narration.service import (
    NarrationError,
    build_voice_map,
    concat_wavs,
    detect_speaker,
    split_narration,
    wav_duration,
)


def _wav_bytes(seconds: float = 0.12, rate: int = 24000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


def test_voice_map_is_deterministic_and_unique():
    characters = [
        {"name": "壮壮", "role": "主角"},
        {"name": "妈妈", "role": "配角"},
        {"name": "枫树爷爷", "role": "配角"},
    ]
    first = build_voice_map(characters, "Serena")
    second = build_voice_map(characters, "Serena")
    assert first == second
    assert first["旁白"] == "Serena"
    assert first["壮壮"] == "Dylan"  # 主角按性别/外观用男声，和旁白音色明显区分
    assert first["妈妈"].startswith(("Serena", "Jada", "Sunny", "Chelsie"))
    assert first["枫树爷爷"] == "Ethan"
    voices = [voice for voice in first.values()]
    assert len(voices) == len(set(voices)), "同页角色不应共用音色"


def test_split_narration_detects_speakers():
    text = "小兔子跑到妈妈面前，举起小书：“妈妈，这是送给你的！”妈妈抱起小兔子，笑着说：“秋天真美，谢谢你！”"
    segments = split_narration(text, ["小兔子", "妈妈"], ["小兔子", "妈妈"])
    assert [speaker for speaker, _ in segments] == ["旁白", "小兔子", "旁白", "妈妈"]
    assert segments[1][1] == "妈妈，这是送给你的！"


def test_detect_speaker_subject_wins_over_object():
    window = "妈妈抱起小兔子，笑着说："
    assert detect_speaker(window, ["小兔子", "妈妈"], "小兔子") == "妈妈"


def test_concat_wavs_and_duration(tmp_path):
    parts = []
    for index in range(3):
        part = tmp_path / f"part-{index}.wav"
        part.write_bytes(_wav_bytes())
        parts.append(part)
    target = tmp_path / "page.wav"
    assert concat_wavs(parts, target) is True
    # 3 * 0.12s + 2 * 0.18s gap
    assert wav_duration(target) == pytest.approx(0.72, abs=0.02)


async def test_generate_book_narration_publishes_assets(client, storage, book, settings, tmp_path, monkeypatch):
    pages = []
    for index in range(1, 3):
        pages.append(
            storage.insert(
                "pages",
                {
                    "book_id": book["id"],
                    "index_no": index,
                    "title": f"第 {index} 页",
                    "text": f"壮壮说：“我想吃胡萝卜！”小兔说：“给你！”（第 {index} 页）",
                    "character_names": ["壮壮", "小兔"],
                },
            )
        )
    storage.insert("characters", {"book_id": book["id"], "name": "壮壮", "role": "主角"})
    storage.insert("characters", {"book_id": book["id"], "name": "小兔", "role": "配角"})

    async def fake_synthesize(text, voice, api_key, cache_dir, attempts=2):
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(f"{voice}|{text}".encode()).hexdigest()[:16]
        target = cache_dir / f"{digest}.wav"
        target.write_bytes(_wav_bytes())
        return target

    monkeypatch.setattr(narration_service, "synthesize_segment", fake_synthesize)

    response = client.post(
        f"/api/books/{book['id']}/narration",
        json={"narrator_voice": "Serena"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["narrator_voice"] == "Serena"
    assert payload["generated"] == 2
    assert payload["degraded"] is False
    assert payload["voice_map"]["壮壮"] == "Dylan"
    assert {page["page_index"] for page in payload["pages"]} == {1, 2}
    assert all(page["duration"] > 0 for page in payload["pages"])

    detail = client.get(f"/api/books/{book['id']}").json()
    narration_assets = [asset for asset in detail["assets"] if asset["kind"] == "narration"]
    assert len(narration_assets) == 2
    assert all(asset["url"].startswith("/assets/narration/") for asset in narration_assets)

    # 第二次同音色：整本命中页级缓存，不再触发 TTS。
    calls = {"n": 0}

    async def counting_synthesize(*args, **kwargs):
        calls["n"] += 1
        return None

    monkeypatch.setattr(narration_service, "synthesize_segment", counting_synthesize)
    again = client.post(f"/api/books/{book['id']}/narration", json={"narrator_voice": "Serena"}).json()
    assert again["cached"] == 2 and again["generated"] == 0 and calls["n"] == 0
    assert pages


async def test_narration_requires_dashscope_key(book, storage, settings):
    storage.insert(
        "pages",
        {"book_id": book["id"], "index_no": 1, "title": "第一页", "text": "小兔子出发了。"},
    )
    with pytest.raises(NarrationError) as exc:
        await narration_service.generate_book_narration(
            storage=storage,
            files=FileStore(root=settings.asset_dir),
            settings=settings.with_overrides(image_api_key=""),
            book_id=book["id"],
        )
    assert exc.value.status_code == 503


def test_voice_catalog_and_unknown_voice(client):
    catalog = client.get("/api/narration/voices").json()
    assert catalog["default_narrator"] == "Chelsie"
    assert len(catalog["narrator_voices"]) >= 5
    ids = {voice["id"] for voice in catalog["character_voices"]}
    assert {"Cherry", "Serena", "Ethan"} <= ids

    response = client.post("/api/books/nope/narration", json={"narrator_voice": "NoSuchVoice"})
    assert response.status_code == 404
