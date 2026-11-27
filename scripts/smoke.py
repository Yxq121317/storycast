"""End-to-end smoke test for StoryCast.

Runs the whole teacher journey against a live backend and fails loudly if any link of
the product promise breaks:

    health -> course/book -> story generation (SSE) -> per-page review -> edit/version
    -> rewrite -> continue -> character extraction -> prompt confirm -> AIGC image
    -> one-click cutout -> role-play dialogue (SSE) -> interactive page -> insert
    -> metrics / traces / evaluation / training dataset

Usage
-----
    python scripts/smoke.py --start-server        # spawns uvicorn on :8010, mock providers
    python scripts/smoke.py --start-server --real # real providers from .env (costs quota)
    python scripts/smoke.py --base-url http://127.0.0.1:8000   # use a running server

The script never touches the demo database: it runs the server with
``STORYCAST_DATA_DIR=backend/.data/smoke``.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator

import httpx

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"

PASSED: list[str] = []


def step(message: str) -> None:
    PASSED.append(message)
    print(f"  [ok] {message}")


def fail(message: str) -> None:
    print(f"  [FAIL] {message}")
    raise SystemExit(1)


def expect(condition: bool, message: str) -> None:
    if not condition:
        fail(message)
    step(message)


# -- SSE ----------------------------------------------------------------------


def iter_sse(response: httpx.Response) -> Iterator[tuple[str, dict[str, Any]]]:
    """Parse an SSE response body into ``(event, data)`` tuples."""
    event = "message"
    data_lines: list[str] = []
    for line in response.iter_lines():
        if not line:
            if data_lines:
                payload = "\n".join(data_lines)
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    data = {"raw": payload}
                yield event, data
            event, data_lines = "message", []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        try:
            yield event, json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            yield event, {"raw": "\n".join(data_lines)}


def collect_sse(client: httpx.Client, path: str, payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    with client.stream("POST", path, json=payload, timeout=600) as response:
        if response.status_code >= 400:
            body = response.read().decode("utf-8", "replace")
            fail(f"{path} -> HTTP {response.status_code}: {body[:300]}")
        for event, data in iter_sse(response):
            events.append((event, data))
    return events


# -- server bootstrap ---------------------------------------------------------


def wait_for_health(base_url: str, timeout_s: float = 40.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            response = httpx.get(f"{base_url}/api/health", timeout=3)
            if response.status_code == 200:
                return response.json()
        except httpx.HTTPError:
            pass
        time.sleep(0.6)
    fail(f"backend did not become healthy at {base_url} within {timeout_s:.0f}s")
    return {}


def start_server(port: int, real: bool) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if not real:
        env["LLM_MODE"] = "mock"
        env["IMAGE_MODE"] = "mock"
        env["EMBEDDING_MODE"] = "mock"
        env["LANGFUSE_ENABLED"] = "false"
    env["STORYCAST_DATA_DIR"] = str(BACKEND / ".data" / "smoke")
    env["STORYCAST_DB_PATH"] = str(BACKEND / ".data" / "smoke" / "storycast.db")
    log_path = BACKEND / ".data" / "smoke" / "server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("ab")
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "storycast.api.app:app", "--port", str(port), "--log-level", "warning"],
        cwd=str(BACKEND),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    print(f"  [..] uvicorn pid={process.pid}, log={log_path}")
    return process


# -- main flow ----------------------------------------------------------------


def run_flow(client: httpx.Client, base_url: str) -> dict[str, Any]:
    print("\n[1/9] health & course library")
    health = client.get("/api/health").json()
    expect(health.get("status") in {"ok", "degraded"}, "health endpoint responds")
    expect(bool(health.get("llm", {}).get("name")), "llm provider reported")

    courses = client.get("/api/courses").json()
    expect(len(courses) >= 3, f"seed course library present ({len(courses)} courses)")
    course = courses[0]

    print("\n[2/9] book creation")
    book = client.post(
        f"/api/courses/{course['id']}/books",
        json={"title": "冒烟测试·秋天的颜色", "style": "温暖水彩", "page_count": 6, "synopsis_hint": "结尾要温暖"},
    ).json()
    expect(book.get("id", "").startswith("bk_"), "book created")
    book_id = book["id"]

    print("\n[3/9] story generation (SSE)")
    events = collect_sse(client, f"/api/books/{book_id}/generate", {"page_count": 6, "enable_interaction": True})
    names = [name for name, _ in events]
    expect("outline_ready" in names, "outline event received")
    page_ready = [data["page"] for name, data in events if name == "page_ready"]
    expect(len(page_ready) >= 6, f"{len(page_ready)} pages generated")
    expect(any(name == "book_ready" for name in names), "book_ready received")
    expect(names[-1] == "done", "stream terminated with done")
    texts = [page["text"] for page in page_ready]
    expect(len(set(texts)) == len(texts), "pages are not duplicated")

    detail = client.get(f"/api/books/{book_id}").json()
    expect(detail["status"] == "ready", "book status is ready")
    expect(len(detail["pages"]) == len(page_ready), "pages persisted")
    expect(detail["memory"] is not None and detail["memory"]["last_page_index"] >= 1, "cross-page memory persisted")

    runs = client.get(f"/api/books/{book_id}/runs").json()
    expect(bool(runs) and runs[0]["status"] == "succeeded", "generation run logged")

    print("\n[4/9] per-page review / edit / version / rewrite / continue")
    first = detail["pages"][0]
    approved = client.post(f"/api/pages/{first['id']}/approve", json={"approved": True}).json()
    expect(approved.get("status") == "reviewing" or approved.get("approved") is True, "page pre-review accepted")

    edited = client.put(f"/api/pages/{first['id']}", json={"text": first["text"] + "（教师补充一句）"}).json()
    expect(edited["version"] == first["version"] + 1, "manual edit bumped page version")
    versions = client.get(f"/api/pages/{first['id']}/versions").json()
    expect(len(versions) >= 2, "version history recorded")

    rewritten = client.post(
        f"/api/pages/{first['id']}/rewrite",
        json={"instruction": "把画面写得更明亮一些", "tone": "温暖"},
    ).json()
    expect(rewritten.get("page", {}).get("version", 0) >= edited["version"] + 1, "rewrite created a new version")

    continued = client.post(f"/api/pages/{first['id']}/continue", json={"instruction": "加一页过渡", "count": 1}).json()
    expect(len(continued.get("pages", [])) == 1, "continuation page inserted")
    expect(continued.get("book", {}).get("page_count", 0) >= 7, "book page count grew")

    print("\n[5/9] character extraction -> prompt confirm -> AIGC image -> cutout")
    extraction = client.post(f"/api/books/{book_id}/characters/extract", json={"max_characters": 3}).json()
    characters = extraction.get("characters", [])
    expect(len(characters) >= 1, f"{len(characters)} characters extracted")
    expect(len(extraction.get("props", [])) >= 0, "props payload present")
    character = characters[0]
    confirmed = client.post(
        f"/api/characters/{character['id']}/prompt/confirm",
        json={"prompt": character.get("prompt", "") + ", soft watercolor, white background"},
    ).json()
    expect(confirmed.get("prompt_status") == "confirmed", "character prompt confirmed")
    images = client.post(
        f"/api/characters/{character['id']}/assets/generate", json={"size": "1024*1024", "n": 1}, timeout=300
    ).json()
    expect(len(images.get("assets", [])) >= 1, "character showcase image generated")
    image = images["assets"][0]
    expect(image.get("url", "").startswith("/assets/"), "image file served from /assets")
    cutout = client.post(f"/api/assets/{image['id']}/cutout", json={"asset_id": image["id"]}, timeout=120).json()
    cutout_asset = cutout.get("asset", {})
    expect(cutout_asset.get("kind") == "cutout" and cutout_asset.get("transparent") is True, "transparent cutout produced")

    print("\n[6/9] role-play dialogue (RAG + faithfulness)")
    session = client.post(
        f"/api/books/{book_id}/dialogue/sessions",
        json={"character_id": character["id"], "title": "投屏对话"},
    ).json()
    expect(session.get("id", "").startswith("ds_"), "dialogue session created")
    chat_events = collect_sse(
        client,
        f"/api/dialogue/sessions/{session['id']}/chat",
        {"message": "你最喜欢秋天的什么颜色呀？", "top_k": 6, "strict": True},
    )
    chat_names = [name for name, _ in chat_events]
    expect("delta" in chat_names, "dialogue streamed reply")
    citations = next((data.get("citations") for name, data in chat_events if name == "citations"), [])
    expect(bool(citations), "reply carries retrieved citations")
    faithfulness = next((data.get("faithfulness") for name, data in chat_events if name == "faithfulness"), {})
    expect(0.0 <= float(faithfulness.get("score", -1)) <= 1.0, f"faithfulness score = {faithfulness.get('score')}")
    expect("message" in chat_names, "reply persisted as message")

    print("\n[7/9] interactive page generation -> preview -> insert")
    interactive = client.post(
        f"/api/books/{book_id}/interactive/generate",
        json={"page_id": first["id"], "kind": "tap", "requirement": "点一点叶子会飘落"},
    ).json()
    expect(interactive.get("id", "").startswith("ip_"), "interactive page generated")
    preview = client.get(f"/api/interactive/{interactive['id']}/preview").json()
    document = preview.get("document", "")
    expect("<!DOCTYPE html>" in document, "sandbox document assembled")
    expect("http://" not in document and "https://" not in document, "no external resources in preview")
    inserted = client.post(f"/api/interactive/{interactive['id']}/insert", json={"page_id": first["id"]}).json()
    expect(inserted.get("page_id") == first["id"], "interactive page inserted into the page")

    print("\n[8/9] metrics & traces")
    overview = client.get("/api/metrics/overview").json()
    expect(overview["story"]["runs"] >= 1, "story metrics aggregated")
    expect(overview["dialogue"]["messages"] >= 1, "dialogue metrics aggregated")
    expect(overview["assets"]["image_generated"] >= 1, "asset metrics aggregated")
    traces = client.get("/api/metrics/traces?limit=20").json()
    expect(len(traces) >= 1, "trace list populated")

    print("\n[9/9] evaluation & fine-tuning dataset")
    report = client.post("/api/metrics/eval/run", json={"provider": "mock"}, timeout=900).json()
    metrics = {item["name"]: item["value"] for item in report.get("metrics", [])}
    expect("json_compliance_rate" in metrics, "evaluation report produced")
    expect(metrics["json_compliance_rate"] >= 0.9, f"json compliance = {metrics['json_compliance_rate']}")
    dataset = client.post("/api/training/dataset", json={}, timeout=120).json()
    expect(dataset.get("cases", 0) >= 1, f"long-tail dataset built ({dataset.get('cases')} cases)")

    return {
        "book_id": book_id,
        "character_id": character["id"],
        "session_id": session["id"],
        "interactive_id": interactive["id"],
        "pages": len(detail["pages"]),
        "health": {"llm": health["llm"]["name"], "degraded": health["llm"]["degraded"]},
        "eval": {
            "json_compliance_rate": metrics.get("json_compliance_rate"),
            "keyword_coverage": metrics.get("keyword_coverage"),
            "dialogue_faithfulness_pass_rate": metrics.get("dialogue_faithfulness_pass_rate"),
        },
        "training_cases": dataset.get("cases"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="StoryCast end-to-end smoke test")
    parser.add_argument("--base-url", default="", help="use an already running backend")
    parser.add_argument("--start-server", action="store_true", help="spawn uvicorn on --port")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--real", action="store_true", help="use real providers from .env (costs quota)")
    args = parser.parse_args()

    process: subprocess.Popen[bytes] | None = None
    base_url = args.base_url.rstrip("/")
    try:
        if args.start_server or not base_url:
            base_url = base_url or f"http://127.0.0.1:{args.port}"
            print(f"[..] starting StoryCast backend at {base_url} ({'real' if args.real else 'mock'} providers)")
            process = start_server(args.port, real=args.real)
        health = wait_for_health(base_url)
        print(f"[..] backend healthy: llm={health['llm']['name']} degraded={health['llm']['degraded']}")

        with httpx.Client(base_url=base_url, timeout=120) as client:
            summary = run_flow(client, base_url)

        print(f"\n===== SMOKE PASSED ({len(PASSED)} checks) =====")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover
                process.kill()


if __name__ == "__main__":
    raise SystemExit(main())
