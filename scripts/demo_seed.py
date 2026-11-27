"""Prepare a rich demo dataset for screenshots / manual demo.

Runs against a live backend (real providers by default) and creates the full teacher
journey data: an 8-page generated picture book with mixed review states, characters
with confirmed prompts + AIGC images + cutouts, two role-play sessions with history,
and two interactive pages inserted into pages.

    python scripts/demo_seed.py --base-url http://127.0.0.1:8020

The script is idempotent at the book level: if the demo book already exists with the
expected page count it reuses it (set --reset to delete and recreate).
"""

from __future__ import annotations

import argparse
import json
import time
from typing import Any, Iterator

import httpx


def iter_sse(response: httpx.Response) -> Iterator[tuple[str, dict[str, Any]]]:
    event = "message"
    data_lines: list[str] = []
    for line in response.iter_lines():
        if not line:
            if data_lines:
                try:
                    yield event, json.loads("\n".join(data_lines))
                except json.JSONDecodeError:
                    pass
            event, data_lines = "message", []
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())


def sse(client: httpx.Client, path: str, payload: dict[str, Any], timeout: float = 900) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    with client.stream("POST", path, json=payload, timeout=timeout) as response:
        response.raise_for_status()
        events.extend(iter_sse(response))
    return events


def find_course(client: httpx.Client, title: str) -> dict[str, Any] | None:
    for course in client.get("/api/courses").json():
        if course["title"] == title:
            return course
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8020")
    parser.add_argument("--reset", action="store_true", help="delete the existing demo book first")
    parser.add_argument("--pages", type=int, default=8)
    args = parser.parse_args()

    with httpx.Client(base_url=args.base_url, timeout=120) as client:
        health = client.get("/api/health").json()
        print("health:", health["llm"]["name"], "degraded=", health["llm"]["degraded"])

        course = find_course(client, "秋天的颜色")
        if course is None:
            raise SystemExit("seed course 秋天的颜色 missing")
        books = client.get(f"/api/courses/{course['id']}/books").json()
        book = next((item for item in books if "秋天的颜色" in item["title"]), None)
        if book and args.reset:
            client.delete(f"/api/books/{book['id']}")
            book = None

        if book is None:
            book = client.post(
                f"/api/courses/{course['id']}/books",
                json={
                    "title": "秋天的颜色·绘本",
                    "style": "温暖水彩",
                    "page_count": args.pages,
                    "synopsis_hint": "以《秋天的颜色》课程为素材，主角小兔子，结尾发现秋天是彩色的并把叶子做成小书送给妈妈",
                },
            ).json()
            print("created book", book["id"])
        else:
            print("reuse book", book["id"])

        detail = client.get(f"/api/books/{book['id']}").json()
        if len(detail["pages"]) < args.pages:
            print(f"generating {args.pages} pages ...")
            started = time.time()
            events = sse(client, f"/api/books/{book['id']}/generate", {"page_count": args.pages, "enable_interaction": True})
            pages = [data["page"] for name, data in events if name == "page_ready"]
            print(f"  generated {len(pages)} pages in {time.time() - started:.1f}s")
            detail = client.get(f"/api/books/{book['id']}").json()

        pages = detail["pages"]
        print("pages:", len(pages))

        # Mixed review states so the screenshot shows every status dot.
        for index, page in enumerate(pages):
            if index < 5:
                client.post(f"/api/pages/{page['id']}/approve", json={"approved": True})
        if pages:
            client.put(
                f"/api/pages/{pages[2]['id']}",
                json={"text": pages[2]["text"] + "（教师补充：小兔子把红叶夹进小本子，轻轻拍了拍。）"},
            )
        detail = client.get(f"/api/books/{book['id']}").json()
        pages = detail["pages"]

        # Characters: extract, confirm two prompts, generate + cutout.
        characters = detail.get("characters") or []
        if not characters:
            print("extracting characters ...")
            extraction = client.post(
                f"/api/books/{book['id']}/characters/extract", json={"max_characters": 4}, timeout=300
            ).json()
            characters = extraction.get("characters", [])
            print("  characters:", [item["name"] for item in characters])
        detail = client.get(f"/api/books/{book['id']}").json()
        characters = detail.get("characters") or []

        for character in characters[:2]:
            if character["prompt_status"] != "confirmed":
                client.post(
                    f"/api/characters/{character['id']}/prompt/confirm",
                    json={"prompt": character["prompt"] or f"children picture book illustration, cute {character['species'] or character['name']}, soft watercolor, plain white background"},
                )
        for character in characters[:2]:
            existing = [
                asset
                for asset in detail.get("assets", [])
                if asset["owner_id"] == character["id"] and asset["kind"] == "character_image"
            ]
            if existing:
                continue
            print(f"generating character image for {character['name']} ...")
            result = client.post(
                f"/api/characters/{character['id']}/assets/generate",
                json={"size": "1024*1024", "n": 1},
                timeout=600,
            ).json()
            assets = result.get("assets", [])
            print("  image:", assets[0]["provider"] if assets else "none", "degraded=", result.get("degraded"))
            if assets:
                cutout = client.post(f"/api/assets/{assets[0]['id']}/cutout", json={}, timeout=180).json()
                print("  cutout:", cutout.get("asset", {}).get("provider"))

        # Dialogue sessions with a little history.
        detail = client.get(f"/api/books/{book['id']}").json()
        characters = detail.get("characters") or []
        existing_sessions = client.get(f"/api/books/{book['id']}/dialogue/sessions").json()
        if not existing_sessions and characters:
            prompts = ["你最喜欢秋天的什么颜色呀？", "可以把你的叶子小书给我看看吗？"]
            for character, question in zip(characters[:1], prompts):
                session = client.post(
                    f"/api/books/{book['id']}/dialogue/sessions",
                    json={"character_id": character["id"], "title": "投屏对话·秋天的颜色"},
                ).json()
                for text in prompts:
                    sse(client, f"/api/dialogue/sessions/{session['id']}/chat", {"message": text, "strict": True}, timeout=300)
                    print("  dialogue turn:", text)
            if len(characters) > 1:
                session2 = client.post(
                    f"/api/books/{book['id']}/dialogue/sessions",
                    json={"character_id": characters[1]["id"], "title": "投屏对话·兔妈妈"},
                ).json()
                sse(client, f"/api/dialogue/sessions/{session2['id']}/chat", {"message": "小兔子今天做了什么呀？", "strict": True}, timeout=300)

        # Interactive pages.
        detail = client.get(f"/api/books/{book['id']}").json()
        existing = detail.get("interactive_pages") or []
        if len(existing) < 2 and pages:
            requests = [
                (pages[0]["id"], "tap", "点一点枫叶，叶子会飘落并说出秋天的颜色"),
                (pages[min(3, len(pages) - 1)]["id"], "quiz", "三选一：秋天是什么颜色？正确答案是彩色"),
            ]
            for page_id, kind, requirement in requests:
                result = client.post(
                    f"/api/books/{book['id']}/interactive/generate",
                    json={"page_id": page_id, "kind": kind, "requirement": requirement},
                    timeout=300,
                )
                if result.status_code == 201:
                    created = result.json()
                    client.post(f"/api/interactive/{created['id']}/insert", json={"page_id": page_id})
                    print("  interactive:", kind, created["provider"], "degraded=", created["degraded"])

        # One more book in draft state for the library screenshot.
        books = client.get(f"/api/courses/{course['id']}/books").json()
        if not any("小水滴" in item["title"] for item in books):
            water = find_course(client, "小水滴的旅行")
            if water:
                client.post(
                    f"/api/courses/{water['id']}/books",
                    json={"title": "小水滴的旅行·绘本", "style": "清新水彩", "page_count": 6},
                )

        detail = client.get(f"/api/books/{book['id']}").json()
        summary = {
            "book_id": book["id"],
            "title": detail["title"],
            "status": detail["status"],
            "pages": len(detail["pages"]),
            "approved": sum(1 for page in detail["pages"] if page["status"] == "approved"),
            "characters": len(detail["characters"]),
            "assets": len(detail["assets"]),
            "interactive": len(detail["interactive_pages"]),
            "sessions": len(client.get(f"/api/books/{book['id']}/dialogue/sessions").json()),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
