"""Render the picture book as a dynamic classroom video — one block per page.

This is the "绘本动态课堂" link of StoryCast: per-page / per-character TTS narration,
FFmpeg composition, page-level incremental regeneration and any-page playback.

Pipeline
--------
1. read pages + published illustrations + character cards from the demo database;
2. split each page into narration + quoted character lines, assign each character a
   deterministic voice (attribute/keyword mapping, no LLM needed for the mapping);
3. synthesise every segment with DashScope ``qwen3-tts-flash`` and cache the wav by
   ``sha256(voice + text)`` — editing one page only re-runs that page's changed lines;
4. render 1280×720 frames (Ken-Burns illustration, text panel, progress bar) and
   encode ``docs/assets/video/lesson-NN.mp4`` with a 0.35s fade in/out;
5. publish the per-page narration as ``assets.kind="narration"`` so the React
   "动态绘本" player can play the same character voices in the browser;
6. concatenate the blocks into ``storybook-full.mp4`` and write ``manifest.json``.

    python scripts/book_video.py --book-id bk_745764aa6356
    python scripts/book_video.py --book-id bk_745764aa6356 --force   # ignore caches

Offline-safe: ``--no-tts`` renders silent clips; missing illustrations fall back to
a card. The React player and these clips share one segmentation ("一节一块").
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parents[1]
if str(REPO / "backend") not in sys.path:
    sys.path.insert(0, str(REPO / "backend"))

from storycast.narration.service import build_voice_map, split_narration  # noqa: E402
from storycast.narration.voices import DEFAULT_NARRATOR  # noqa: E402

DEFAULT_DB = REPO / "backend" / ".data" / "demo" / "storycast.db"
OUT_DIR = REPO / "docs" / "assets" / "video"

W, H = 1280, 720
FPS = 24
FONT_REGULAR = r"C:\Windows\Fonts\msyh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
CREAM = (251, 245, 234)
AMBER = (200, 127, 66)
MUTED = (196, 178, 152)

# qwen3-tts-flash 音色：用关键词/属性做确定性映射（同页多角色不会撞音色）。
NARRATOR_VOICE = "Chelsie"
FEMALE_VOICES = ["Serena", "Jada"]
MALE_VOICES = ["Ethan", "Dylan", "Peter"]
FEMALE_HINTS = ("妈妈", "姐姐", "妹妹", "阿姨", "奶奶", "姑娘", "女")
MALE_HINTS = ("爷爷", "叔叔", "爸爸", "哥哥", "先生", "老", "男")


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for candidate in (REPO / ".env", REPO / "backend" / ".env"):
        if not candidate.exists():
            continue
        for raw in candidate.read_text(encoding="utf-8-sig").splitlines():
            raw = raw.strip()
            if raw and not raw.startswith("#") and "=" in raw:
                key, _, value = raw.partition("=")
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return env


def load_book(db_path: Path, book_id: str) -> tuple[dict, list[dict], list[dict]]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    book = connection.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if book is None:
        raise SystemExit(f"book {book_id} not found")
    pages = [
        dict(row)
        for row in connection.execute(
            "SELECT id, index_no, title, text, interaction_hint, character_names FROM pages "
            "WHERE book_id = ? ORDER BY index_no",
            (book_id,),
        )
    ]
    characters = [dict(row) for row in connection.execute("SELECT * FROM characters WHERE book_id = ?", (book_id,))]
    illustrations: dict[str, Path] = {}
    for row in connection.execute(
        "SELECT owner_id, path FROM assets WHERE book_id = ? AND kind = 'illustration'", (book_id,)
    ):
        candidate = Path(row["path"])
        if candidate.exists():
            illustrations[row["owner_id"]] = candidate
    for page in pages:
        page["illustration"] = illustrations.get(page["id"])
    return dict(book), pages, characters


# --- voice mapping / script splitting: shared with the narration API -------------


# --- TTS ---------------------------------------------------------------------


def tts_segment(text: str, voice: str, api_key: str, cache_dir: Path) -> Path | None:
    """Content-addressed TTS cache: same voice+text never hits the API twice."""
    digest = hashlib.sha256(f"{voice}|{text}".encode("utf-8")).hexdigest()[:32]
    target = cache_dir / f"{digest}.wav"
    if target.exists() and target.stat().st_size > 1000:
        return target
    import httpx

    payload = {"model": "qwen3-tts-flash", "input": {"text": text[:900], "voice": voice}}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for attempt in range(2):
        try:
            with httpx.Client(timeout=60.0) as client:
                response = client.post(
                    "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
                    headers=headers,
                    json=payload,
                )
                response.raise_for_status()
                url = (response.json().get("output", {}).get("audio") or {}).get("url")
                if not url:
                    continue
                audio = client.get(url, timeout=60.0, follow_redirects=True)
                audio.raise_for_status()
                target.write_bytes(audio.content)
                return target
        except Exception as exc:  # pragma: no cover - network/API failure
            print(f"      [warn] TTS({voice}) attempt {attempt + 1} failed: {type(exc).__name__}")
    return None


def silence_wav(path: Path, seconds: float = 0.16) -> Path | None:
    if path.exists() and path.stat().st_size > 100:
        return path
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"anullsrc=r=24000:cl=mono",
                "-t",
                f"{seconds}",
                str(path),
            ],
            check=True,
        )
        return path
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover
        return None


def concat_wavs(parts: list[Path], out_path: Path) -> bool:
    listing = out_path.parent / f"{out_path.stem}.txt"
    listing.write_text("\n".join(f"file '{part.as_posix()}'" for part in parts), encoding="utf-8")
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out_path)],
            check=True,
        )
        return out_path.exists() and out_path.stat().st_size > 1000
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover
        return False
    finally:
        listing.unlink(missing_ok=True)


def audio_duration(path: Path) -> float:
    try:
        output = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=True,
        )
        return float(json.loads(output.stdout)["format"]["duration"])
    except Exception:  # pragma: no cover - ffprobe missing
        return 0.0


# --- frame rendering ---------------------------------------------------------


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REGULAR, size)


def wrap(text: str, draw: ImageDraw.ImageDraw, face: ImageFont.FreeTypeFont, width: int) -> list[str]:
    text = (text or '').replace('\r', '').replace('\n', ' ').strip()
    lines: list[str] = []
    current = ""
    for char in text:
        if draw.textlength(current + char, font=face) <= width or not current:
            current += char
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines


def split_sentences(text: str) -> list[str]:
    pieces = re.split(r"(?<=[。！？；!?;])", (text or "").strip())
    lines = [piece.strip() for piece in pieces if piece.strip()]
    merged: list[str] = []
    for line in lines:
        if re.fullmatch(r"[”’」』）】]+", line) and merged:
            merged[-1] += line
        else:
            merged.append(line)
    return merged or [(text or "").strip()]


def rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0], size[1]), radius=radius, fill=255)
    return mask


def build_background(illustration: Image.Image | None) -> Image.Image:
    canvas = Image.new("RGB", (W, H), (28, 22, 16))
    if illustration is not None:
        cover = illustration.convert("RGB").resize((W, H), Image.LANCZOS)
        cover = cover.filter(ImageFilter.GaussianBlur(26))
        canvas = Image.blend(cover, Image.new("RGB", (W, H), (18, 14, 10)), 0.62)
    return canvas


def illustration_crop(source: Image.Image, t: float, size: int) -> Image.Image:
    zoom = 1.0 + 0.08 * t
    crop_w = int(source.width / zoom)
    crop_h = int(source.height / zoom)
    span_x = source.width - crop_w
    span_y = source.height - crop_h
    left = int(span_x * (0.38 + 0.24 * t))
    top = int(span_y * (0.44 + 0.12 * t))
    return source.crop((left, top, left + crop_w, top + crop_h)).resize((size, size), Image.LANCZOS)


def render_frames(
    page: dict,
    duration: float,
    frame_dir: Path,
    book_title: str,
    block_index: int,
    total_blocks: int,
    voices: list[str],
) -> int:
    source = Image.open(page["illustration"]).convert("RGB") if page.get("illustration") else None
    background = build_background(source)
    mask = rounded_mask((640, 640), 24)

    title_face = font(40, True)
    body_face = font(24)
    meta_face = font(20)
    small_face = font(17)
    probe = ImageDraw.Draw(background)

    title_lines = wrap(page.get("title") or "", probe, title_face, 470)
    body_lines: list[str] = []
    for sentence in split_sentences(page.get("text") or ""):
        body_lines.extend(wrap(sentence, probe, body_face, 470))
    if len(body_lines) > 13:
        body_face = font(21)
        body_lines = []
        for sentence in split_sentences(page.get("text") or ""):
            body_lines.extend(wrap(sentence, probe, body_face, 470))
    body_lines = body_lines[:14]

    total_frames = max(1, int(round(duration * FPS)))
    for frame_index in range(total_frames):
        t = frame_index / max(1, total_frames - 1)
        frame = background.copy()
        draw = ImageDraw.Draw(frame)

        if source is not None:
            card = illustration_crop(source, t, 640)
            frame.paste(card, (56, 40), mask)
        else:
            card = Image.new("RGB", (640, 640), (58, 46, 33))
            ImageDraw.Draw(card).text((40, 300), f"第 {page['index_no']} 页", font=font(36, True), fill=MUTED)
            frame.paste(card, (56, 40), mask)

        text_alpha = min(1.0, max(0.0, (t * duration) / 0.7))
        alpha = int(255 * text_alpha)
        rise = int(10 * (1 - text_alpha))
        x_text = 736
        y = 96 + rise
        for line in title_lines:
            draw.text((x_text, y), line, font=title_face, fill=(255, 233, 201, alpha))
            y += 52
        y += 14
        for line in body_lines:
            draw.text((x_text, y), line, font=body_face, fill=(242, 229, 210, alpha))
            y += 40

        draw.line((56, 686, W - 56, 686), fill=(255, 255, 255, 26), width=1)
        draw.text((56, 694), f"StoryCast · {book_title}", font=small_face, fill=(196, 178, 152, alpha))
        counter = f"第 {block_index + 1} / {total_blocks} 节"
        width = draw.textlength(counter, font=meta_face)
        draw.text((W - 56 - width, 694), counter, font=meta_face, fill=(233, 180, 111, alpha))
        voice_label = " · ".join(dict.fromkeys(voices))
        draw.text((300, 694), f"配音：{voice_label}", font=small_face, fill=(196, 178, 152, alpha))

        draw.rectangle((56, 678, W - 56, 681), fill=(255, 255, 255, 30))
        draw.rectangle((56, 678, 56 + int((W - 112) * t), 681), fill=(200, 127, 66, 230))

        frame.save(frame_dir / f"{frame_index:05d}.jpg", quality=90)
    return total_frames


# --- encoding ----------------------------------------------------------------


def encode_segment(frame_dir: Path, narration: Path | None, out_path: Path, duration: float) -> None:
    fade = min(0.35, duration / 6)
    command = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-framerate",
        str(FPS),
        "-i",
        str(frame_dir / "%05d.jpg"),
    ]
    if narration is not None and narration.exists() and narration.stat().st_size > 1000:
        command += ["-i", str(narration), "-af", "apad", "-c:a", "aac", "-b:a", "96k"]
    else:
        command += ["-an"]
    command += [
        "-vf",
        f"fade=t=in:st=0:d={fade:.2f},fade=t=out:st={max(0.0, duration - fade):.2f}:d={fade:.2f}",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-tune",
        "stillimage",
        "-crf",
        "28",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),
        "-t",
        f"{duration:.3f}",
        "-movflags",
        "+faststart",
        str(out_path),
    ]
    subprocess.run(command, check=True)


def concat_segments(segments: list[Path], out_path: Path) -> None:
    listing = out_path.parent / "concat.txt"
    listing.write_text("\n".join(f"file '{segment.as_posix()}'" for segment in segments), encoding="utf-8")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out_path)],
        check=True,
    )
    listing.unlink(missing_ok=True)


# --- publish narration to the app --------------------------------------------


def publish_narration(db_path: Path, book_id: str, page_id: str, page_index: int, wav: Path) -> str:
    """Register the page narration as an asset so the React player uses the same voices."""
    if str(REPO / "backend") not in sys.path:
        sys.path.insert(0, str(REPO / "backend"))
    from storycast.storage.db import Storage
    from storycast.storage.files import FileStore

    data_dir = db_path.parent
    storage = Storage(db_path)
    files = FileStore(root=data_dir / "assets")
    stored = files.copy(wav, name=f"page-{page_index:02d}.wav", subdir=f"narration/{book_id}")
    existing = storage.find_one(
        "assets", {"book_id": book_id, "owner_type": "page", "owner_id": page_id, "kind": "narration"}
    )
    payload = {
        "book_id": book_id,
        "owner_type": "page",
        "owner_id": page_id,
        "kind": "narration",
        "path": str(stored.path),
        "url": stored.url,
        "mime": "audio/wav",
        "provider": "qwen3-tts-flash",
        "prompt": "",
        "meta_json": {"page_index": page_index, "source": "book_video.py"},
    }
    if existing:
        storage.update("assets", existing["id"], payload)
    else:
        storage.insert("assets", payload)
    storage.close()
    return stored.url


# --- main --------------------------------------------------------------------


def main() -> int:
    global FPS
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-id", required=True)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--no-tts", action="store_true", help="silent clips (no narration API calls)")
    parser.add_argument("--fps", type=int, default=FPS)
    parser.add_argument("--force", action="store_true", help="ignore page-level caches and re-render everything")
    args = parser.parse_args()
    FPS = args.fps

    db_path = Path(args.db)
    book, pages, characters = load_book(db_path, args.book_id)
    if not pages:
        raise SystemExit("book has no pages")
    missing = [page["index_no"] for page in pages if not page.get("illustration")]
    if missing:
        print(f"[warn] pages without published illustration: {missing} (fallback card will be used)")

    env = load_env()
    tts_key = env.get("ASR_API_KEY") or env.get("IMAGE_API_KEY") or env.get("DASHSCOPE_API_KEY", "")
    voice_map = build_voice_map(characters, DEFAULT_NARRATOR)
    names = list(voice_map)
    cache_dir = db_path.parent / "video_cache" / "tts"
    cache_dir.mkdir(parents=True, exist_ok=True)
    silence = silence_wav(db_path.parent / "video_cache" / "silence.wav")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT_DIR / "manifest.json"
    previous: dict[str, dict] = {}
    if manifest_path.exists() and not args.force:
        try:
            previous = {item["index"]: item for item in json.loads(manifest_path.read_text(encoding="utf-8")).get("pages", [])}
        except (OSError, json.JSONDecodeError, KeyError):
            previous = {}

    work = Path(tempfile.mkdtemp(prefix="storycast-video-"))
    segments: list[Path] = []
    manifest_pages: list[dict] = []
    total_duration = 0.0
    try:
        for index, page in enumerate(pages):
            page_text = page.get("text") or ""
            raw_names = page.get("character_names") or []
            if isinstance(raw_names, str):
                try:
                    raw_names = json.loads(raw_names)
                except json.JSONDecodeError:
                    raw_names = []
            page_names = [name for name in raw_names if name in voice_map]
            segments_text = split_narration(page_text, page_names, names)
            voices = [voice_map.get(speaker, "Cherry") for speaker, _ in segments_text]
            content_hash = hashlib.sha256(
                json.dumps(
                    {
                        "text": page_text,
                        "title": page.get("title"),
                        "voices": [f"{speaker}:{voice}" for (speaker, _), voice in zip(segments_text, voices)],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()[:16]
            segment_path = OUT_DIR / f"lesson-{page['index_no']:02d}.mp4"
            cached = previous.get(index)
            if (
                not args.force
                and cached
                and cached.get("hash") == content_hash
                and segment_path.exists()
                and cached.get("bytes") == segment_path.stat().st_size
            ):
                segments.append(segment_path)
                manifest_pages.append(cached)
                total_duration += float(cached.get("duration") or 0)
                print(f"[{index + 1}/{len(pages)}] 第 {page['index_no']} 节《{page.get('title', '')}》 命中页级缓存，跳过")
                continue

            print(f"[{index + 1}/{len(pages)}] 第 {page['index_no']} 节《{page.get('title', '')}》 配音 {sorted(set(voices))}")
            frame_dir = work / f"frames-{index:02d}"
            frame_dir.mkdir(parents=True, exist_ok=True)
            narration_path = work / f"narration-{index:02d}.wav"
            narration_ok = False
            if not args.no_tts and tts_key:
                parts: list[Path] = []
                for (speaker, text), voice in zip(segments_text, voices):
                    part = tts_segment(text, voice, tts_key, cache_dir)
                    if part is None and voice != "Cherry":
                        part = tts_segment(text, "Cherry", tts_key, cache_dir)
                    if part is not None:
                        parts.append(part)
                        if silence is not None:
                            parts.append(silence)
                if parts and silence is not None and parts[-1] == silence:
                    parts.pop()
                narration_ok = bool(parts) and concat_wavs(parts, narration_path)
            narration_duration = audio_duration(narration_path) if narration_ok else 0.0
            if narration_ok:
                duration = max(6.5, min(22.0, narration_duration + 1.2))
            else:
                duration = max(6.5, min(14.0, 7.5 + len(page_text) / 60))
            total_frames = render_frames(
                page, duration, frame_dir, book.get("title", ""), index, len(pages), voices
            )
            encode_segment(frame_dir, narration_path if narration_ok else None, segment_path, duration)
            shutil.rmtree(frame_dir, ignore_errors=True)

            narration_url = ""
            if narration_ok:
                try:
                    narration_url = publish_narration(db_path, book["id"], page["id"], page["index_no"], narration_path)
                except Exception as exc:  # pragma: no cover - publishing is best effort
                    print(f"    [warn] narration publish failed: {type(exc).__name__}: {exc}")
            entry = {
                "index": index,
                "page_id": page["id"],
                "page_index": page["index_no"],
                "title": page.get("title", ""),
                "hash": content_hash,
                "duration": round(duration, 2),
                "frames": total_frames,
                "bytes": segment_path.stat().st_size,
                "file": segment_path.name,
                "voices": sorted(set(voices)),
                "speakers": [{"speaker": speaker, "voice": voice} for (speaker, _), voice in zip(segments_text, voices)],
                "narration_url": narration_url,
            }
            manifest_pages.append(entry)
            total_duration += duration
            segments.append(segment_path)
            print(
                f"    -> {segment_path.name}  {duration:.1f}s  {total_frames} frames  "
                f"{segment_path.stat().st_size // 1024} KB  narration={'yes' if narration_ok else 'no'}"
            )

        full = OUT_DIR / "storybook-full.mp4"
        concat_segments(segments, full)
        manifest = {
            "book_id": book["id"],
            "title": book.get("title", ""),
            "style": book.get("style", ""),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "fps": FPS,
            "resolution": f"{W}x{H}",
            "blocks": len(segments),
            "total_duration": round(total_duration, 2),
            "voice_map": voice_map,
            "full_video": full.name,
            "pages": manifest_pages,
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nfull cut: {full.relative_to(REPO)}  {full.stat().st_size // 1024} KB  {total_duration:.1f}s")
        print(f"blocks:  {len(segments)} clips + manifest.json in {OUT_DIR.relative_to(REPO)}")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
