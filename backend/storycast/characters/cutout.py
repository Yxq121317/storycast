"""One-click background removal for character showcase images.

Algorithm (stdlib + Pillow only, no external service):

1. **SVG source** — the offline character painter emits a deliberately simple SVG
   (``rect`` / ``circle`` / ``line`` / ``text``).  It is rasterised here onto a
   transparent canvas, skipping the white background rect, so the result is already
   a transparent PNG.
2. **Already transparent raster source** — reused as-is (converted to RGBA PNG);
   flood-filling a picture that already has an alpha channel would only destroy the
   intended transparency.
3. **Opaque raster source** — flood fill the background colour from the four image
   corners with a colour tolerance, turn the filled area into ``alpha=0``, feather
   the edge with a Gaussian blur on the alpha channel, then crop to the content
   bounding box plus a small margin so the classroom projection UI can scale it.

Everything is deterministic and offline; the service layer wraps the call in
``asyncio.to_thread`` so the event loop is never blocked.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont

DEFAULT_TOLERANCE = 28
DEFAULT_FEATHER = 2
DEFAULT_MARGIN = 8

# A colour very unlikely to appear in a generated character image; used as the
# flood-fill marker before building the alpha mask.
_FILL_SENTINEL = (1, 254, 1)
_ALPHA_CUTOFF = 250


class CutoutError(RuntimeError):
    """Raised when a source cannot be turned into a transparent PNG."""


@dataclass(frozen=True)
class CutoutResult:
    """Outcome of one cutout operation."""

    path: Path
    width: int
    height: int
    transparent: bool
    method: str
    source: Path
    background: tuple[int, int, int] | None
    tolerance: int
    feather: int
    margin: int
    meta: dict[str, Any] | None = None

    def read_bytes(self) -> bytes:
        """Return the transparent PNG payload."""
        return self.path.read_bytes()


# --- public entry point ------------------------------------------------------


def cutout_image(
    src_path: str | Path,
    *,
    tolerance: int = DEFAULT_TOLERANCE,
    feather: int = DEFAULT_FEATHER,
    margin: int = DEFAULT_MARGIN,
    output_path: str | Path | None = None,
) -> CutoutResult:
    """Remove the background of ``src_path`` and write a transparent RGBA PNG.

    ``src_path`` may be a PNG/JPEG/WebP raster image or the SVG produced by the
    offline character painter.  The return value describes what happened; the actual
    file is written to ``output_path`` (default: sibling ``*-cutout.png``).
    """
    source = Path(src_path)
    if not source.exists():
        raise CutoutError(f"素材文件不存在：{source}")
    tolerance = max(0, min(120, int(tolerance)))
    feather = max(0, min(16, int(feather)))
    margin = max(0, min(64, int(margin)))
    target = Path(output_path) if output_path else source.with_name(f"{source.stem}-cutout.png")
    target.parent.mkdir(parents=True, exist_ok=True)

    if source.suffix.lower() == ".svg":
        result = _cutout_svg(source, target, tolerance=tolerance, feather=feather, margin=margin)
    else:
        result = _cutout_raster(source, target, tolerance=tolerance, feather=feather, margin=margin)
    result_width, result_height = _png_size(target)
    return CutoutResult(
        path=target,
        width=result_width,
        height=result_height,
        transparent=True,
        method=result["method"],
        source=source,
        background=result["background"],
        tolerance=tolerance,
        feather=feather,
        margin=margin,
        meta=result,
    )


# --- raster sources ----------------------------------------------------------


def _cutout_raster(
    source: Path,
    target: Path,
    *,
    tolerance: int,
    feather: int,
    margin: int,
) -> dict[str, Any]:
    try:
        with Image.open(source) as opened:
            opened.load()
            has_alpha = opened.mode in {"RGBA", "LA", "PA"} or "transparency" in opened.info
            rgba = opened.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise CutoutError(f"无法读取图片：{exc}") from exc

    if has_alpha:
        alpha_min, _alpha_max = rgba.getchannel("A").getextrema()
        if alpha_min < _ALPHA_CUTOFF:
            return _reuse_transparent(rgba, target)

    rgb = rgba.convert("RGB")
    width, height = rgb.size
    if width < 3 or height < 3:
        raise CutoutError("图片尺寸过小，无法抠图")
    background = _average_corners(rgb)

    filled = rgb.copy()
    for seed in ((0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)):
        try:
            ImageDraw.floodfill(filled, seed, _FILL_SENTINEL, thresh=tolerance)
        except (ValueError, IndexError):  # pragma: no cover - degenerate pixel access
            continue

    alpha_bytes = bytes(
        0 if pixel == _FILL_SENTINEL else 255 for pixel in filled.getdata()
    )
    alpha = Image.frombytes("L", (width, height), alpha_bytes)
    if feather > 0:
        alpha = alpha.filter(ImageFilter.GaussianBlur(radius=float(feather)))

    result = rgb.convert("RGBA")
    result.putalpha(alpha)
    cropped = _crop_with_margin(result, alpha, margin)
    cropped.save(target, format="PNG")
    return {
        "method": "floodfill",
        "background": background,
        "source_size": [width, height],
    }


def _reuse_transparent(rgba: Image.Image, target: Path) -> dict[str, Any]:
    """A source that already has transparency is reused, not flood-filled."""
    rgba.save(target, format="PNG")
    return {
        "method": "reuse-alpha",
        "background": None,
        "source_size": [rgba.width, rgba.height],
    }


def _average_corners(rgb: Image.Image) -> tuple[int, int, int]:
    width, height = rgb.size
    corners = [
        rgb.getpixel((0, 0)),
        rgb.getpixel((width - 1, 0)),
        rgb.getpixel((0, height - 1)),
        rgb.getpixel((width - 1, height - 1)),
    ]
    channels = list(zip(*corners))
    return tuple(int(sum(channel) / len(channel)) for channel in channels)  # type: ignore[return-value]


def _crop_with_margin(rgba: Image.Image, alpha: Image.Image, margin: int) -> Image.Image:
    """Crop to the opaque bbox plus ``margin`` transparent pixels on every side."""
    content = alpha.point(lambda value: 255 if value > 8 else 0)
    bbox = content.getbbox()
    if bbox is None:
        raise CutoutError("没有可保留的前景（整张图都是背景色）")
    left, top, right, bottom = bbox
    width, height = rgba.size
    box = (
        max(0, left - margin),
        max(0, top - margin),
        min(width, right + margin),
        min(height, bottom + margin),
    )
    return rgba.crop(box)


# --- SVG sources -------------------------------------------------------------


def _cutout_svg(
    source: Path,
    target: Path,
    *,
    tolerance: int,
    feather: int,
    margin: int,
) -> dict[str, Any]:
    """Rasterise the offline painter SVG directly onto a transparent canvas."""
    del tolerance, feather, margin  # already transparent; filtering is unnecessary
    try:
        tree = ET.parse(source)
    except (ET.ParseError, OSError) as exc:
        raise CutoutError(f"无法解析 SVG：{exc}") from exc
    root = tree.getroot()
    width, height = _svg_size(root)
    if width <= 0 or height <= 0:  # pragma: no cover - malformed svg
        raise CutoutError("SVG 缺少有效尺寸")
    view_box = _parse_view_box(root.get("viewBox"))
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    scale_x = width / view_box[2] if view_box else 1.0
    scale_y = height / view_box[3] if view_box else 1.0
    offset_x = view_box[0] if view_box else 0.0
    offset_y = view_box[1] if view_box else 0.0

    for element in root.iter():
        tag = str(element.tag).split("}")[-1]
        try:
            if tag == "rect":
                _draw_rect(draw, element, scale_x, scale_y, offset_x, offset_y)
            elif tag == "circle":
                _draw_circle(draw, element, scale_x, scale_y, offset_x, offset_y)
            elif tag == "ellipse":
                _draw_ellipse(draw, element, scale_x, scale_y, offset_x, offset_y)
            elif tag == "line":
                _draw_line(draw, element, scale_x, scale_y, offset_x, offset_y)
            elif tag == "text":
                _draw_text(draw, element, scale_x, scale_y, offset_x, offset_y)
        except Exception:  # noqa: BLE001 - one broken element must not lose the image
            continue
    canvas.save(target, format="PNG")
    return {
        "method": "svg-transparent",
        "background": None,
        "source_size": [width, height],
    }


def _svg_size(root: ET.Element) -> tuple[int, int]:
    width = _parse_length(root.get("width"), 0.0)
    height = _parse_length(root.get("height"), 0.0)
    if width > 0 and height > 0:
        return int(round(width)), int(round(height))
    view_box = _parse_view_box(root.get("viewBox"))
    if view_box:
        return int(round(view_box[2])), int(round(view_box[3]))
    return 0, 0  # pragma: no cover - invalid svg


def _parse_view_box(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    parts = [part for part in value.replace(",", " ").split() if part]
    if len(parts) != 4:
        return None
    try:
        numbers = tuple(float(part) for part in parts)
    except ValueError:
        return None
    return numbers  # type: ignore[return-value]


def _parse_length(value: str | None, default: float = 0.0) -> float:
    if not value:
        return default
    cleaned = str(value).strip().lower().replace("px", "")
    try:
        return float(cleaned)
    except ValueError:
        return default


def _color(value: str | None) -> tuple[int, int, int, int] | None:
    if not value:
        return None
    label = str(value).strip()
    if not label or label.lower() in {"none", "transparent"}:
        return None
    try:
        rgb = ImageColor.getrgb(label)
    except ValueError:
        return None
    if len(rgb) == 4:
        return rgb
    return (rgb[0], rgb[1], rgb[2], 255)


def _draw_rect(
    draw: ImageDraw.ImageDraw,
    element: ET.Element,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    if str(element.get("data-background", "")).lower() in {"true", "1"}:
        return
    fill = _color(element.get("fill"))
    if fill is None:
        return
    x = (_parse_length(element.get("x")) - offset_x) * scale_x
    y = (_parse_length(element.get("y")) - offset_y) * scale_y
    width = _parse_length(element.get("width")) * scale_x
    height = _parse_length(element.get("height")) * scale_y
    if width <= 0 or height <= 0:
        return
    radius = _parse_length(element.get("rx") or element.get("ry")) * min(scale_x, scale_y)
    box = (x, y, x + width, y + height)
    if radius > 0:
        draw.rounded_rectangle(box, radius=radius, fill=fill)
    else:
        draw.rectangle(box, fill=fill)


def _draw_circle(
    draw: ImageDraw.ImageDraw,
    element: ET.Element,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    fill = _color(element.get("fill"))
    if fill is None:
        return
    cx = (_parse_length(element.get("cx")) - offset_x) * scale_x
    cy = (_parse_length(element.get("cy")) - offset_y) * scale_y
    radius = _parse_length(element.get("r")) * min(scale_x, scale_y)
    if radius <= 0:
        return
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=fill)


def _draw_ellipse(
    draw: ImageDraw.ImageDraw,
    element: ET.Element,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    fill = _color(element.get("fill"))
    if fill is None:
        return
    cx = (_parse_length(element.get("cx")) - offset_x) * scale_x
    cy = (_parse_length(element.get("cy")) - offset_y) * scale_y
    rx = _parse_length(element.get("rx")) * scale_x
    ry = _parse_length(element.get("ry")) * scale_y
    if rx <= 0 or ry <= 0:
        return
    draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=fill)


def _draw_line(
    draw: ImageDraw.ImageDraw,
    element: ET.Element,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    stroke = _color(element.get("stroke"))
    if stroke is None:
        return
    x1 = (_parse_length(element.get("x1")) - offset_x) * scale_x
    y1 = (_parse_length(element.get("y1")) - offset_y) * scale_y
    x2 = (_parse_length(element.get("x2")) - offset_x) * scale_x
    y2 = (_parse_length(element.get("y2")) - offset_y) * scale_y
    width = max(1, int(round(_parse_length(element.get("stroke-width"), 1.0) * min(scale_x, scale_y))))
    draw.line((x1, y1, x2, y2), fill=stroke, width=width)


def _draw_text(
    draw: ImageDraw.ImageDraw,
    element: ET.Element,
    scale_x: float,
    scale_y: float,
    offset_x: float,
    offset_y: float,
) -> None:
    content = "".join(element.itertext()).strip()
    fill = _color(element.get("fill"))
    if not content or fill is None:
        return
    x = (_parse_length(element.get("x")) - offset_x) * scale_x
    y = (_parse_length(element.get("y")) - offset_y) * scale_y
    size = max(8, int(round(_parse_length(element.get("font-size"), 18.0) * min(scale_x, scale_y))))
    font = _load_font(size)
    anchor = str(element.get("text-anchor", "start")).strip()
    if anchor == "middle":
        draw.text((x, y), content, font=font, fill=fill, anchor="ms")
    elif anchor == "end":
        draw.text((x, y), content, font=font, fill=fill, anchor="rs")
    else:
        draw.text((x, y), content, font=font, fill=fill, anchor="ls")


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


# --- helpers -----------------------------------------------------------------


def _png_size(path: Path) -> tuple[int, int]:
    try:
        with Image.open(path) as image:
            return int(image.width), int(image.height)
    except (OSError, ValueError):  # pragma: no cover - should not happen
        return 0, 0


__all__ = [
    "CutoutError",
    "CutoutResult",
    "DEFAULT_FEATHER",
    "DEFAULT_MARGIN",
    "DEFAULT_TOLERANCE",
    "cutout_image",
]
