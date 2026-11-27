"""Render a generated picture book into a real storybook preview (PNG + PDF).

For a given book id this script:

1. reads the generated pages + character cards from SQLite;
2. renders one illustration per page with the AIGC provider (Wanx when available,
   offline SVG painter otherwise) using the page's ``illustration_prompt`` plus the
   on-page character appearance for cross-page visual consistency;
3. lays the pages out as picture-book pages (illustration + title + text + page no.)
   and writes a printable PDF plus two 2×2 contact sheets for the README/chat.

    python scripts/book_preview.py --book-id bk_745764aa6356

Offline-safe: with no API key (or IMAGE_MODE=mock) it still produces a complete book
using the deterministic offline painter.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sqlite3
import sys
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parents[1]
# Allow `python scripts/book_preview.py` from anywhere: the storycast package lives in backend/.
if str(REPO / "backend") not in sys.path:
    sys.path.insert(0, str(REPO / "backend"))

from storycast.characters.imagegen import generate_image  # noqa: E402
from storycast.config import get_settings  # noqa: E402

DEFAULT_DB = REPO / "backend" / ".data" / "demo" / "storycast.db"
OUT_DIR = REPO / "docs" / "assets"
WORK_DIR = REPO / "backend" / ".data" / "demo" / "book_preview"

CARD_W, CARD_H = 1240, 1754  # A4 portrait @150dpi
MARGIN = 60
CREAM = (251, 245, 234)
INK = (74, 52, 34)
SUBTLE = (140, 116, 92)
ACCENT = (200, 127, 66)

FONT_REGULAR = r"C:\Windows\Fonts\msyh.ttc"
FONT_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"


def load_book(db_path: Path, book_id: str) -> tuple[dict, list[dict], dict[str, dict]]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    book = connection.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if book is None:
        raise SystemExit(f"book {book_id} not found in {db_path}")
    pages = [
        dict(row)
        for row in connection.execute(
            "SELECT id, index_no, title, text, illustration_prompt, character_names FROM pages "
            "WHERE book_id = ? ORDER BY index_no",
            (book_id,),
        )
    ]
    characters = {
        row["name"]: dict(row)
        for row in connection.execute("SELECT * FROM characters WHERE book_id = ?", (book_id,))
    }
    return dict(book), pages, characters


def build_illustration_prompt(page: dict, characters: dict[str, dict], style: str) -> str:
    parts = [(page.get("illustration_prompt") or "").strip()]
    names = [name for name in (page.get("character_names") or []) if name]
    looks = []
    for name in names:
        card = characters.get(name)
        if card and card.get("appearance"):
            looks.append(f"{name}：{card['appearance']}")
    if looks:
        parts.append("角色形象保持一致——" + "；".join(looks))
    parts.append(f"儿童绘本插画，{style}，柔和温暖的水彩纸质感，构图完整，画面中不要出现文字。")
    prompt = "。".join(part for part in parts if part)
    return prompt[:780]


async def render_illustrations(
    book: dict,
    pages: list[dict],
    characters: dict[str, dict],
    *,
    regen_pages: set[int] | None = None,
) -> list[Path | None]:
    settings = get_settings()
    print(f"image provider: mode={settings.image_mode} key={'yes' if settings.image_api_key else 'no'}")
    results: list[Path | None] = [None] * len(pages)
    regen_pages = regen_pages or set()

    # Visual identity lock for the recurring protagonist.  Wanx has no reference-image
    # input in this API, so a repeated description is the cheapest consistency lever.
    protagonist = next(iter(characters.values()), None)
    protagonist_hint = ""
    if protagonist and protagonist.get("appearance"):
        protagonist_hint = f"主角形象固定为：{protagonist['appearance']}。"
    else:
        protagonist_hint = "主角形象固定为：圆滚滚的小白兔，短耳朵，红眼睛，穿浅棕色小背心。"

    async def render(index: int, page: dict) -> None:
        prompt = build_illustration_prompt(page, characters, book.get("style") or "温暖水彩")
        cache_key = f"storybook-{book['id']}-page-{page['index_no']}"
        if page["index_no"] in regen_pages:
            prompt = protagonist_hint + prompt
            cache_key += "-regen1"
        # One at a time: Wanx enforces a low QPS on the demo account (HTTP 429), and
        # sequential calls plus disk cache are faster in practice than a throttled burst.
        for attempt in range(3):
            try:
                image = await generate_image(
                    prompt,
                    size="1024*1024",
                    cache_key=cache_key,
                    settings=settings,
                )
                results[index] = image.path
                print(
                    f"  page {page['index_no']}: {image.provider} {image.width}x{image.height}"
                    f"{' (degraded)' if image.degraded else ''}"
                )
                return
            except Exception as exc:  # pragma: no cover - provider failure fallback
                print(f"  page {page['index_no']}: attempt {attempt + 1} failed ({type(exc).__name__})")
                await asyncio.sleep(3 * (attempt + 1))
        results[index] = None
        print(f"  page {page['index_no']}: illustration failed -> placeholder")

    for index, page in enumerate(pages):
        await render(index, page)
    return results


def _edge_executable() -> str | None:
    for candidate in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def rasterize_svg(svg_path: Path, size: int = 1024) -> Path | None:
    """The offline painter emits SVG; browser-rasterise it so it can join the PDF."""
    edge = _edge_executable()
    if edge is None:
        return None
    target = WORK_DIR / f"{svg_path.stem}-raster.png"
    if not target.exists():
        import subprocess

        try:
            subprocess.run(
                [
                    edge,
                    "--headless=new",
                    "--disable-gpu",
                    "--hide-scrollbars",
                    f"--window-size={size},{size}",
                    f"--screenshot={target}",
                    svg_path.as_uri(),
                ],
                timeout=90,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired):  # pragma: no cover
            return None
    return target if target.exists() else None


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_BOLD if bold else FONT_REGULAR, size)


def wrap_text(text: str, draw: ImageDraw.ImageDraw, face: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    text = (text or '').replace('\r', '').replace('\n', ' ').strip()
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if draw.textlength(candidate, font=face) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines


def rounded(image: Image.Image, radius: int = 30) -> Image.Image:
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, image.size[0], image.size[1]), radius=radius, fill=255)
    output = image.convert("RGBA")
    output.putalpha(mask)
    return output


def render_page_card(index: int, total: int, page: dict, illustration: Path | None, book: dict) -> Image.Image:
    card = Image.new("RGB", (CARD_W, CARD_H), CREAM)
    draw = ImageDraw.Draw(card)

    # illustration area
    area_w, area_h = CARD_W - 2 * MARGIN, 1120
    picture_path = illustration
    if picture_path is not None and picture_path.suffix.lower() == ".svg":
        picture_path = rasterize_svg(picture_path)
    if picture_path and picture_path.exists():
        picture = Image.open(picture_path).convert("RGB")
        picture = picture.resize((area_w, area_h), Image.LANCZOS)
        rounded_picture = rounded(picture, 34)
        card.paste(rounded_picture, (MARGIN, MARGIN), rounded_picture)
    else:
        placeholder = Image.new("RGB", (area_w, area_h), (238, 225, 205))
        ImageDraw.Draw(placeholder).text((40, area_h // 2), "插画生成失败", font=font(40, True), fill=SUBTLE)
        rounded_placeholder = rounded(placeholder, 34)
        card.paste(rounded_placeholder, (MARGIN, MARGIN), rounded_placeholder)

    # title
    title_face = font(48, True)
    draw.text((MARGIN, 1215), f"{page['index_no']}. {page.get('title') or ''}", font=title_face, fill=INK)

    # body text (auto-fit 6-8 lines)
    body_face = font(34)
    max_width = CARD_W - 2 * MARGIN
    lines = wrap_text((page.get("text") or "").strip(), draw, body_face, max_width)
    if len(lines) > 6:
        body_face = font(31)
        lines = wrap_text((page.get("text") or "").strip(), draw, body_face, max_width)
    line_height = 54
    y = 1290
    for line in lines[:9]:
        draw.text((MARGIN, y), line, font=body_face, fill=INK)
        y += line_height

    # footer: brand + page counter
    draw.line((MARGIN, CARD_H - 92, CARD_W - MARGIN, CARD_H - 92), fill=(226, 210, 190), width=2)
    draw.text((MARGIN, CARD_H - 72), f"StoryCast · {book.get('title', '')}", font=font(24), fill=SUBTLE)
    counter = f"{index + 1} / {total}"
    counter_face = font(26, True)
    width = draw.textlength(counter, font=counter_face)
    draw.text((CARD_W - MARGIN - width, CARD_H - 74), counter, font=counter_face, fill=ACCENT)
    return card


def contact_sheet(cards: list[Image.Image], name: str, columns: int = 2) -> Path:
    scale = 0.63
    thumb_w, thumb_h = int(CARD_W * scale), int(CARD_H * scale)
    rows = (len(cards) + columns - 1) // columns
    gap = 18
    sheet = Image.new("RGB", (columns * thumb_w + gap * (columns + 1), rows * thumb_h + gap * (rows + 1)), (240, 232, 219))
    for position, card in enumerate(cards):
        thumb = card.resize((thumb_w, thumb_h), Image.LANCZOS)
        column, row = position % columns, position // columns
        sheet.paste(thumb, (gap + column * (thumb_w + gap), gap + row * (thumb_h + gap)))
    path = OUT_DIR / f"{name}.jpg"
    sheet.save(path, quality=88, optimize=True, progressive=True)
    print(f"  wrote {path.relative_to(REPO)} ({path.stat().st_size // 1024} KB)")
    return path


def publish_illustrations(db_path: Path, book: dict, pages: list[dict], paths: list[Path | None]) -> int:
    """Register rendered page illustrations as ``assets`` so the teacher UI can play them.

    The animated-story player in the React app reads page illustrations from the book
    detail payload (``assets`` with ``kind="illustration"`` and ``owner_id=<page id>``),
    so publishing keeps the web player and this PDF export on the same files.
    """
    from storycast.storage.db import Storage
    from storycast.storage.files import FileStore

    data_dir = db_path.parent
    storage = Storage(db_path)
    files = FileStore(root=data_dir / "assets")
    published = 0
    for page, path in zip(pages, paths):
        if path is None or not path.exists():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        stored = files.save_bytes(data, name=f"page-{page['index_no']:02d}.png", subdir=f"illustrations/{book['id']}")
        existing = storage.find_one(
            "assets",
            {
                "book_id": book["id"],
                "owner_type": "page",
                "owner_id": page["id"],
                "kind": "illustration",
            },
        )
        payload = {
            "book_id": book["id"],
            "owner_type": "page",
            "owner_id": page["id"],
            "kind": "illustration",
            "path": str(stored.path),
            "url": stored.url,
            "mime": "image/png",
            "width": 1024,
            "height": 1024,
            "transparent": False,
            "provider": "wanx" if path.suffix.lower() == ".png" else "offline",
            "prompt": page.get("illustration_prompt") or "",
            "meta_json": {"page_index": page["index_no"], "source": "book_preview.py"},
        }
        if existing:
            storage.update("assets", existing["id"], payload)
        else:
            storage.insert("assets", payload)
        published += 1
    storage.close()
    print(f"  published {published} page illustrations to {data_dir / 'assets'}")
    return published


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-id", required=True)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument(
        "--regen",
        default="",
        help="comma separated page numbers to re-render with the stronger protagonist identity prompt",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="register the rendered page illustrations as assets for the animated-story player",
    )
    parser.add_argument(
        "--name",
        default="storybook",
        help="output file prefix in docs/assets (default: storybook)",
    )
    args = parser.parse_args()
    regen_pages = {int(item) for item in args.regen.split(",") if item.strip().isdigit()}

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    book, pages, characters = load_book(Path(args.db), args.book_id)
    if not pages:
        raise SystemExit("book has no pages yet; generate the story first")
    print(f"book: {book['title']} · {len(pages)} pages · style={book.get('style')}")

    illustration_paths = asyncio.run(render_illustrations(book, pages, characters, regen_pages=regen_pages))

    cards: list[Image.Image] = []
    for index, (page, illustration) in enumerate(zip(pages, illustration_paths)):
        card = render_page_card(index, len(pages), page, illustration, book)
        page_png = WORK_DIR / f"page-{page['index_no']:02d}.png"
        card.save(page_png, optimize=True)
        cards.append(card)

    pdf_path = OUT_DIR / f"{args.name}.pdf"
    cards[0].save(pdf_path, save_all=True, append_images=cards[1:], resolution=150.0, optimize=True)
    print(f"  wrote {pdf_path.relative_to(REPO)} ({pdf_path.stat().st_size // 1024} KB)")

    contact_sheet(cards[:4], f"{args.name}-pages-1-4")
    contact_sheet(cards[4:], f"{args.name}-pages-5-8")
    if args.publish:
        publish_illustrations(Path(args.db), book, pages, illustration_paths)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
