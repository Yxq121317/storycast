"""Tests for one-click cutout: transparent PNG output and the API flow."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from storycast.characters import imagegen
from storycast.characters.cutout import cutout_image

STORY_TEXTS = (
    "秋天到了，小兔子蹦蹦跳跳地走进树林。",
    "小兔子捡到一片金黄的叶子。",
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


def prepare_generated_asset(client, book) -> tuple[dict, dict]:
    """Extract + confirm + generate; return ``(character, source_asset)``."""
    seed_pages(client, book["id"])
    extracted = client.post(f"/api/books/{book['id']}/characters/extract", json={"max_characters": 3})
    assert extracted.status_code == 200, extracted.text
    character = extracted.json()["characters"][0]
    confirmed = client.post(f"/api/characters/{character['id']}/prompt/confirm", json={})
    assert confirmed.status_code == 200, confirmed.text
    generated = client.post(f"/api/characters/{character['id']}/assets/generate", json={})
    assert generated.status_code == 200, generated.text
    return confirmed.json(), generated.json()["assets"][0]


def assert_corners_transparent(path: Path) -> None:
    with Image.open(path) as image:
        assert image.mode == "RGBA", f"cutout must be RGBA, got {image.mode}"
        width, height = image.size
        for corner in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
            assert image.getpixel(corner)[3] == 0, f"corner {corner} must be transparent"


# --- API flow ----------------------------------------------------------------


def test_cutout_endpoint_creates_transparent_png_and_binds_avatar(client, book):
    character, source = prepare_generated_asset(client, book)
    response = client.post(
        f"/api/assets/{source['id']}/cutout",
        json={"asset_id": source["id"], "tolerance": 30, "feather": 2},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    cutout = data["asset"]
    assert cutout["kind"] == "cutout"
    assert cutout["transparent"] is True
    assert cutout["source_asset_id"] == source["id"]
    assert cutout["owner_type"] == "character"
    assert cutout["owner_id"] == character["id"]
    assert data["provider"].startswith("pillow-")
    path = Path(cutout["path"])
    assert path.is_file()
    assert path.suffix == ".png"
    assert (cutout["width"], cutout["height"]) == (512, 512)
    assert_corners_transparent(path)

    characters = client.get(f"/api/books/{book['id']}/characters").json()
    bound = next(item for item in characters if item["id"] == character["id"])
    assert bound["avatar_asset_id"] == cutout["id"]
    assert bound["avatar_url"] == cutout["url"]

    assets = client.get(f"/api/books/{book['id']}/assets").json()
    assert {item["id"] for item in assets} >= {source["id"], cutout["id"]}

    storage = client.app.state.storage
    assert storage.count("metric_events", {"name": "cutout.ok"}) >= 1
    assert storage.count("traces", {"kind": "character"}) >= 1


def test_cutout_existing_cutout_asset_is_reused(client, book):
    _, source = prepare_generated_asset(client, book)
    first = client.post(f"/api/assets/{source['id']}/cutout", json={})
    assert first.status_code == 200
    cutout = first.json()["asset"]

    second = client.post(f"/api/assets/{cutout['id']}/cutout", json={})
    assert second.status_code == 200, second.text
    assert second.json()["provider"] == "reuse"
    assert second.json()["asset"]["id"] == cutout["id"]


def test_cutout_missing_asset_returns_404(client):
    assert client.post("/api/assets/as_missing/cutout", json={}).status_code == 404


# --- cutout_image unit tests -------------------------------------------------


def test_cutout_image_floodfills_opaque_background(tmp_path):
    source = tmp_path / "scene.png"
    image = Image.new("RGB", (200, 160), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.ellipse((60, 30, 140, 130), fill=(200, 60, 60))
    image.save(source, format="PNG")

    result = cutout_image(source, tolerance=30, feather=2, output_path=tmp_path / "out.png")
    assert result.method == "floodfill"
    assert result.transparent is True
    assert result.background is not None
    assert result.path.is_file()
    assert_corners_transparent(result.path)
    with Image.open(result.path) as cutout:
        assert cutout.mode == "RGBA"
        assert cutout.getchannel("A").getextrema() == (0, 255)
        assert cutout.width <= 200 and cutout.height <= 160


def test_cutout_image_reuses_transparent_source(tmp_path):
    source = tmp_path / "already-transparent.png"
    image = Image.new("RGBA", (120, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((30, 20, 90, 80), fill=(40, 160, 90, 255))
    image.save(source, format="PNG")

    result = cutout_image(source, output_path=tmp_path / "reuse.png")
    assert result.method == "reuse-alpha"
    assert result.transparent is True
    assert_corners_transparent(result.path)


@pytest.mark.asyncio
async def test_cutout_image_rasterises_svg_source(settings, tmp_path):
    generated = await imagegen.generate_image(
        "children picture book illustration, a cute rabbit",
        character_name="小兔子",
        species="兔子",
        palette=["#F5E6D3", "#E8A87C"],
        settings=settings,
    )
    assert generated.path.suffix == ".svg"
    result = cutout_image(generated.path, output_path=tmp_path / "svg-cutout.png")
    assert result.method == "svg-transparent"
    assert result.transparent is True
    assert (result.width, result.height) == (512, 512)
    assert_corners_transparent(result.path)
