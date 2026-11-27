"""Asset file store: writes bytes under ``data_dir/assets`` and returns public URLs.

The default backend is the local filesystem so the demo is self-contained.  An OSS
adapter is intentionally left as a seam (``upload_to_oss`` hook): a production
deployment only has to replace :meth:`FileStore.save_bytes` to return a CDN URL —
nothing else in the codebase knows where a PNG physically lives.
"""

from __future__ import annotations

import mimetypes
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings, get_settings

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._-]+")


@dataclass(frozen=True)
class StoredFile:
    path: Path
    url: str
    bytes: int
    mime: str

    def as_dict(self) -> dict[str, object]:
        return {"path": str(self.path), "url": self.url, "bytes": self.bytes, "mime": self.mime}


class FileStore:
    """Local-disk asset store mounted at ``/assets`` by the FastAPI app."""

    def __init__(self, root: Path | None = None, *, url_prefix: str = "/assets", settings: Settings | None = None):
        settings = settings or get_settings()
        self.root = Path(root or settings.asset_dir)
        self.url_prefix = url_prefix.rstrip("/")
        self.root.mkdir(parents=True, exist_ok=True)

    def _relative(self, subdir: str, name: str) -> Path:
        safe_subdir = "/".join(_SAFE_NAME.sub("_", part) for part in subdir.strip("/").split("/") if part)
        safe_name = _SAFE_NAME.sub("_", name.strip()) or f"file-{uuid.uuid4().hex[:8]}"
        target = self.root / safe_subdir / safe_name
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def save_bytes(self, data: bytes, *, name: str, subdir: str = "misc", mime: str = "") -> StoredFile:
        target = self._relative(subdir, name)
        target.write_bytes(data)
        mime = mime or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return StoredFile(path=target, url=self.public_url(target), bytes=len(data), mime=mime)

    def save_svg(self, markup: str, *, name: str = "", subdir: str = "misc") -> StoredFile:
        name = name or f"{uuid.uuid4().hex[:10]}.svg"
        if not name.endswith(".svg"):
            name += ".svg"
        return self.save_bytes(markup.encode("utf-8"), name=name, subdir=subdir, mime="image/svg+xml")

    def copy(self, source: Path, *, name: str = "", subdir: str = "misc") -> StoredFile:
        name = name or source.name
        target = self._relative(subdir, name)
        shutil.copyfile(source, target)
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return StoredFile(path=target, url=self.public_url(target), bytes=target.stat().st_size, mime=mime)

    def public_url(self, path: Path) -> str:
        try:
            relative = path.resolve().relative_to(self.root.resolve())
        except ValueError:  # pragma: no cover - path outside the store
            relative = Path(path.name)
        return f"{self.url_prefix}/{relative.as_posix()}"

    def local_path(self, url: str) -> Path | None:
        """Map a public URL back to disk (used by the cutout pipeline)."""
        if not url.startswith(self.url_prefix):
            return None
        relative = url[len(self.url_prefix) :].lstrip("/")
        candidate = (self.root / relative).resolve()
        try:
            candidate.relative_to(self.root.resolve())
        except ValueError:  # pragma: no cover - traversal attempt
            return None
        return candidate if candidate.exists() else None

    def exists(self, url: str) -> bool:
        return self.local_path(url) is not None


_STORE: FileStore | None = None


def get_file_store(settings: Settings | None = None) -> FileStore:
    global _STORE
    settings = settings or get_settings()
    if _STORE is None or _STORE.root != settings.asset_dir:
        _STORE = FileStore(settings=settings)
    return _STORE


def reset_file_store() -> None:
    global _STORE
    _STORE = None


__all__ = ["FileStore", "StoredFile", "get_file_store", "reset_file_store"]
