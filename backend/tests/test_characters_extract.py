"""Tests for multi-modal character/prop extraction, de-duplication and card editing."""

from __future__ import annotations

import io

from PIL import Image

STORY_TEXTS = (
    "秋天到了，小兔子蹦蹦跳跳地走进树林。",
    "小兔子捡到一片金黄的叶子，开心地说：哇，好漂亮呀！",
    "小松鼠送给小兔子一条红围巾，他们一起把叶子放进小篮子。",
    "兔妈妈在门口等小兔子回家，夸她把秋天带回来了。",
)


def seed_pages(client, book_id: str, texts: tuple[str, ...] = STORY_TEXTS) -> None:
    """Write pages straight through the app storage (no page API needed here)."""
    storage = client.app.state.storage
    for index, text in enumerate(texts, start=1):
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


def extract(client, book_id: str, **body):
    return client.post(f"/api/books/{book_id}/characters/extract", json=body)


def make_png_bytes(color: tuple[int, int, int] = (235, 244, 252), size: tuple[int, int] = (120, 90)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_extract_persists_characters_and_props(client, book):
    seed_pages(client, book["id"])
    response = extract(
        client,
        book["id"],
        text="小兔子和小松鼠是好朋友，他们一起收集秋天的叶子。",
        max_characters=4,
    )
    assert response.status_code == 200, response.text
    data = response.json()

    names = [character["name"] for character in data["characters"]]
    assert names, "extraction must return characters"
    assert names[0] == "小兔子", "the main character comes first and matches the story text"
    assert "小松鼠" in names
    assert len(names) <= 4
    assert data["provider"] == "mock"
    assert data["degraded"] is True, "offline mock output must be reported as degraded"
    assert "角色新增" in data["notes"]

    main = data["characters"][0]
    assert main["prompt"].startswith("children picture book illustration")
    assert "white background" in main["prompt"].lower()
    assert main["negative_prompt"]
    assert main["appearance"] and main["personality"]
    assert main["catchphrase"] and main["motivation"]
    assert main["relations"] and main["relations"][0]["name"] in names
    assert main["color_palette"] and all(color.startswith("#") for color in main["color_palette"])

    props = data["props"]
    assert props, "story props such as the scarf / leaf must be extracted"
    assert any("叶子" in prop["name"] or "围巾" in prop["name"] for prop in props)
    assert all(prop["prompt"] for prop in props)

    storage = client.app.state.storage
    assert storage.count("characters", {"book_id": book["id"]}) == len(names)
    assert storage.count("props", {"book_id": book["id"]}) == len(props)

    listed = client.get(f"/api/books/{book['id']}/characters")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [item["id"] for item in data["characters"]]
    assert all(item["avatar_url"] == "" for item in listed.json())


def test_extract_dedupes_by_name_and_keeps_confirmed_prompt(client, book):
    seed_pages(client, book["id"])
    first = extract(client, book["id"], max_characters=3).json()
    first_ids = [character["id"] for character in first["characters"]]
    assert first_ids

    character_id = first_ids[0]
    confirmed = client.post(
        f"/api/characters/{character_id}/prompt/confirm",
        json={"prompt": "children picture book illustration, a cute rabbit with a red scarf"},
    )
    assert confirmed.status_code == 200, confirmed.text
    confirmed_prompt = confirmed.json()["prompt"]

    second = extract(client, book["id"], max_characters=3).json()
    second_ids = [character["id"] for character in second["characters"]]
    assert second_ids == first_ids, "same-name characters must be updated, not duplicated"
    assert "角色新增 0 个" in second["notes"]

    storage = client.app.state.storage
    assert storage.count("characters", {"book_id": book["id"]}) == len(first_ids)
    row = storage.get("characters", character_id)
    assert row is not None
    assert row["prompt"] == confirmed_prompt
    assert row["prompt_status"] == "confirmed"


def test_extract_analyses_uploaded_picture_locally(client, book):
    seed_pages(client, book["id"])
    upload = client.post(
        "/api/uploads",
        files={"file": ("scene.png", make_png_bytes(), "image/png")},
        data={"book_id": book["id"]},
    )
    assert upload.status_code == 201, upload.text
    upload_id = upload.json()["id"]

    response = extract(client, book["id"], asset_ids=[upload_id, "up_missing"], max_characters=3)
    assert response.status_code == 200, response.text
    data = response.json()
    notes = data["notes"]
    assert "视觉模型" in notes or "VLM" in notes, "must honestly state no VLM was called"
    assert "Pillow" in notes or "本地" in notes
    assert "忽略" in notes, "unknown asset ids must be reported"
    assert data["characters"]


def test_extract_without_pages_uses_theme_defaults(client, book):
    response = extract(client, book["id"])
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["characters"], "a themed fallback cast keeps the offline demo usable"
    assert all(character["name"] for character in data["characters"])


def test_edit_and_confirm_character_card(client, book):
    seed_pages(client, book["id"])
    character = extract(client, book["id"]).json()["characters"][0]

    updated = client.put(
        f"/api/characters/{character['id']}",
        json={
            "catchphrase": "哇，秋天真好看！",
            "appearance": "米白色绒毛，围着红围巾，背着小篮子",
            "color_palette": ["#F5E6D3", "#C0392B"],
        },
    )
    assert updated.status_code == 200, updated.text
    payload = updated.json()
    assert payload["catchphrase"] == "哇，秋天真好看！"
    assert payload["appearance"].startswith("米白色绒毛")
    assert payload["color_palette"] == ["#F5E6D3", "#C0392B"]

    confirmed = client.post(
        f"/api/characters/{character['id']}/prompt/confirm",
        json={
            "prompt": "children picture book illustration, a cute cream rabbit with a red scarf",
            "negative_prompt": "blurry, text",
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    confirmed_payload = confirmed.json()
    assert confirmed_payload["prompt_status"] == "confirmed"
    assert confirmed_payload["negative_prompt"] == "blurry, text"

    edited_after_confirm = client.put(
        f"/api/characters/{character['id']}",
        json={"prompt": "children picture book illustration, a different rabbit"},
    )
    assert edited_after_confirm.status_code == 200
    assert edited_after_confirm.json()["prompt_status"] == "draft"


def test_character_route_404s(client, book):
    assert client.get("/api/books/bk_missing/characters").status_code == 404
    assert extract(client, "bk_missing").status_code == 404
    assert client.put("/api/characters/ch_missing", json={"role": "配角"}).status_code == 404
    assert client.post("/api/characters/ch_missing/prompt/confirm", json={}).status_code == 404
