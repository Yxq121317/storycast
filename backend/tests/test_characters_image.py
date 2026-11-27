"""Tests for AIGC character image generation (Wanx adapter + offline SVG fallback)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from storycast.characters import imagegen

STORY_TEXTS = (
    "秋天到了，小兔子蹦蹦跳跳地走进树林。",
    "小兔子捡到一片金黄的叶子，开心地说：哇，好漂亮呀！",
    "小松鼠送给小兔子一条红围巾。",
)


def seed_pages(client, book_id: str) -> None:
    storage = client.app.state.storage
    for index, text in enumerate(STORY_TEXTS, start=1):
        storage.insert(
            "pages",
            {
                "book_id": book_id,
                "index_no": index,
                "title": f"第{index}页",
                "text": text,
                "illustration_prompt": "",
                "character_names": [],
                "interaction_hint": "",
                "status": "pending",
                "version": 1,
            },
        )


def prepare_confirmed_character(client, book) -> dict:
    """Extract a cast for the test book and confirm the first character's prompt."""
    seed_pages(client, book["id"])
    extracted = client.post(f"/api/books/{book['id']}/characters/extract", json={"max_characters": 3})
    assert extracted.status_code == 200, extracted.text
    character = extracted.json()["characters"][0]
    confirmed = client.post(f"/api/characters/{character['id']}/prompt/confirm", json={})
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


def make_png_bytes(size: tuple[int, int] = (96, 64)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (240, 210, 190)).save(buffer, format="PNG")
    return buffer.getvalue()


# --- API flow ----------------------------------------------------------------


def test_generate_without_confirmed_prompt_returns_400(client, book):
    seed_pages(client, book["id"])
    extracted = client.post(f"/api/books/{book['id']}/characters/extract", json={})
    assert extracted.status_code == 200
    character_id = extracted.json()["characters"][0]["id"]

    response = client.post(f"/api/characters/{character_id}/assets/generate", json={})
    assert response.status_code == 400, response.text
    assert "请先确认提示词" in response.json()["detail"]


def test_generate_creates_real_svg_asset_and_binds_avatar(client, book):
    character = prepare_confirmed_character(client, book)
    response = client.post(
        f"/api/characters/{character['id']}/assets/generate",
        json={"size": "1024*1024", "background": "白底"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["provider"] == "offline-svg"
    assert data["degraded"] is True
    assert len(data["assets"]) == 1

    asset = data["assets"][0]
    assert asset["kind"] == "character_image"
    assert asset["owner_type"] == "character"
    assert asset["owner_id"] == character["id"]
    assert asset["transparent"] is False
    assert asset["url"].startswith("/assets/")
    asset_path = Path(asset["path"])
    assert asset_path.is_file(), "mock generation must produce a real image file"
    assert asset_path.suffix == ".svg"
    markup = asset_path.read_text(encoding="utf-8")
    assert "<svg" in markup and 'width="512"' in markup
    assert character["name"] in markup
    assert any(color.upper() in markup.upper() for color in character["color_palette"])

    characters = client.get(f"/api/books/{book['id']}/characters").json()
    bound = next(item for item in characters if item["id"] == character["id"])
    assert bound["avatar_asset_id"] == asset["id"]
    assert bound["avatar_url"] == asset["url"]

    assets = client.get(f"/api/books/{book['id']}/assets").json()
    assert any(item["id"] == asset["id"] for item in assets)

    storage = client.app.state.storage
    assert storage.count("metric_events", {"name": "image.generated"}) >= 1
    assert storage.count("metric_events", {"name": "image.degraded"}) >= 1
    assert storage.count("traces", {"kind": "character"}) >= 1


def test_generate_multiple_variants(client, book):
    character = prepare_confirmed_character(client, book)
    response = client.post(
        f"/api/characters/{character['id']}/assets/generate", json={"n": 2}
    )
    assert response.status_code == 200, response.text
    assets = response.json()["assets"]
    assert len(assets) == 2
    assert assets[0]["id"] != assets[1]["id"]
    assert all(Path(asset["path"]).is_file() for asset in assets)


def test_generate_missing_character_returns_404(client):
    assert client.post("/api/characters/ch_missing/assets/generate", json={}).status_code == 404


# --- provider behaviour ------------------------------------------------------


@pytest.mark.asyncio
async def test_mock_provider_generates_svg_file(settings):
    result = await imagegen.generate_image(
        "children picture book illustration, a cute rabbit with a red scarf",
        size="512*512",
        character_name="小兔子",
        species="兔子",
        palette=["#F5E6D3", "#E8A87C"],
        settings=settings,
    )
    assert result.provider == imagegen.OFFLINE_PROVIDER
    assert result.degraded is True
    assert result.cached is False
    assert result.path.is_file()
    assert result.path.suffix == ".svg"
    assert (result.width, result.height) == (512, 512)
    markup = result.path.read_text(encoding="utf-8")
    assert "<svg" in markup
    assert "小兔子" in markup
    assert "兔子" in markup
    assert "#F5E6D3" in markup
    assert 'width="512"' in markup

    cached = await imagegen.generate_image(
        "children picture book illustration, a cute rabbit with a red scarf",
        size="512*512",
        character_name="小兔子",
        species="兔子",
        palette=["#F5E6D3", "#E8A87C"],
        settings=settings,
    )
    assert cached.cached is True
    assert cached.path == result.path


@pytest.mark.asyncio
async def test_auto_mode_with_key_uses_wanx_and_caches(settings, monkeypatch):
    live_settings = settings.with_overrides(image_mode="auto", image_api_key="sk-test")
    png = make_png_bytes((200, 120))
    calls = {"count": 0}

    async def fake_wanx(*, prompt, negative_prompt, size, settings):  # noqa: ARG001
        calls["count"] += 1
        return png

    monkeypatch.setattr(imagegen, "_generate_via_wanx", fake_wanx)
    result = await imagegen.generate_image("prompt wanx", size="1024*1024", settings=live_settings)
    assert result.provider == imagegen.WANX_PROVIDER
    assert result.degraded is False
    assert result.mime == "image/png"
    assert result.path.suffix == ".png"
    assert (result.width, result.height) == (200, 120)

    cached = await imagegen.generate_image("prompt wanx", size="1024*1024", settings=live_settings)
    assert cached.cached is True
    assert cached.provider == imagegen.WANX_PROVIDER
    assert calls["count"] == 1, "cache hit must not consume another API call"


@pytest.mark.asyncio
async def test_auto_mode_degrades_to_svg_when_wanx_fails(settings, monkeypatch):
    live_settings = settings.with_overrides(image_mode="auto", image_api_key="sk-test")

    async def failing_wanx(**_kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(imagegen, "_generate_via_wanx", failing_wanx)
    result = await imagegen.generate_image(
        "prompt failing", size="1024*1024", character_name="小松鼠", settings=live_settings
    )
    assert result.provider == imagegen.OFFLINE_PROVIDER
    assert result.degraded is True
    assert "降级" in result.reason
    assert result.path.is_file() and result.path.suffix == ".svg"


def test_image_provider_status(settings):
    mock_status = imagegen.image_provider_status(settings)
    assert mock_status["name"] == imagegen.OFFLINE_PROVIDER
    assert mock_status["mode"] == "mock"
    assert mock_status["degraded"] is True

    auto_no_key = imagegen.image_provider_status(
        settings.with_overrides(image_mode="auto", image_api_key="")
    )
    assert auto_no_key["name"] == imagegen.OFFLINE_PROVIDER
    assert auto_no_key["degraded"] is True

    auto_with_key = imagegen.image_provider_status(
        settings.with_overrides(image_mode="auto", image_api_key="sk-test")
    )
    assert auto_with_key["name"] == imagegen.WANX_PROVIDER
    assert auto_with_key["model"] == settings.image_model
    assert auto_with_key["degraded"] is False

    real_no_key = imagegen.image_provider_status(
        settings.with_overrides(image_mode="real", image_api_key="")
    )
    assert real_no_key["degraded"] is True


def test_health_reports_image_provider(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["checks"]["image"] == "ok"
    assert payload["image"]["name"] == imagegen.OFFLINE_PROVIDER
    assert payload["image"]["mode"] == "mock"
    assert payload["image"]["degraded"] is True
