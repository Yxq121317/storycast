"""FastAPI dependency helpers.

Long-lived objects (settings, storage, provider, tracer, file store) are wired onto
``app.state`` in the lifespan handler; route modules only use these ``Depends``
helpers, which keeps tests free to construct an app with temporary settings.
"""

from __future__ import annotations

from fastapi import Request

from ..config import Settings, get_settings
from ..llm.registry import AutoProvider, get_provider
from ..quality.tracer import Tracer, get_tracer
from ..storage.db import Storage, get_storage
from ..storage.files import FileStore, get_file_store


def get_app_settings(request: Request) -> Settings:
    """Settings bound to the running app (falls back to the process defaults)."""
    settings = getattr(request.app.state, "settings", None)
    return settings or get_settings()


def current_settings() -> Settings:
    """Process-wide settings for code paths outside a request."""
    return get_settings()


def get_storage_dep(request: Request) -> Storage:
    storage = getattr(request.app.state, "storage", None)
    return storage or get_storage(get_app_settings(request))


def get_llm_dep(request: Request) -> AutoProvider:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:  # pragma: no cover - only if lifespan did not run
        llm = get_provider(get_app_settings(request))
    return llm


def get_tracer_dep(request: Request) -> Tracer:
    tracer = getattr(request.app.state, "tracer", None)
    return tracer or get_tracer(get_app_settings(request))


def get_files_dep(request: Request) -> FileStore:
    files = getattr(request.app.state, "files", None)
    return files or get_file_store(get_app_settings(request))


__all__ = ["get_app_settings", "get_files_dep", "get_llm_dep", "get_storage_dep", "get_tracer_dep"]
