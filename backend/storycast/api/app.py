"""FastAPI application factory.

Lifespan wiring: ``settings -> sqlite storage -> LLM provider -> tracer -> file store
-> seed courses``.  Everything is reachable from ``app.state`` so route modules never
construct process-wide objects themselves — that is what makes the test-suite able to
spin up an isolated app per test (temporary data dir + mock provider).
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .. import APP_NAME, __version__
from ..config import REPO_DIR, Settings, get_settings
from ..llm.base import JSONGuardError, LLMError
from ..llm.registry import get_provider
from ..quality.tracer import get_tracer
from ..seed import ensure_seed_courses
from ..storage.db import ConcurrencyError, get_storage
from ..storage.files import get_file_store
from .routes import (
    animate,
    characters,
    courses,
    dialogue,
    health,
    interactive,
    metrics,
    narration,
    stage,
    story,
    training,
    uploads,
)

logger = logging.getLogger("storycast.api")

# Importing the feature mock fixtures registers their deterministic handlers.
try:  # pragma: no cover - import side effect only
    from .. import mocks as _mocks  # noqa: F401
except Exception:  # pragma: no cover - a broken fixture must not kill the API
    logger.warning("mock fixture registration failed", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = getattr(app.state, "settings", None) or get_settings()
    settings.ensure_dirs()
    storage = get_storage(settings)
    provider = get_provider(settings)
    tracer = get_tracer(settings)
    files = get_file_store(settings)
    try:
        ensure_seed_courses(storage)
    except Exception:  # pragma: no cover - seeding must never block startup
        logger.warning("seed courses failed", exc_info=True)

    app.state.settings = settings
    app.state.storage = storage
    app.state.llm = provider
    app.state.tracer = tracer
    app.state.files = files
    logger.info(
        "StoryCast ready: llm_mode=%s provider=%s db=%s",
        settings.llm_mode,
        provider.describe().get("name"),
        settings.db_path,
    )
    try:
        yield
    finally:
        primary = getattr(provider, "primary", None)
        if primary is not None and hasattr(primary, "aclose"):
            try:
                await primary.aclose()
            except Exception:  # pragma: no cover
                logger.debug("provider close failed", exc_info=True)
        storage.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title=APP_NAME,
        description="幼师 AI 绘本工坊：故事长文生成 · AIGC 角色素材 · RAG 角色扮演 · LLM 互动页 · 质量评测",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for router in (
        health.router,
        courses.router,
        uploads.router,
        story.router,
        characters.router,
        dialogue.router,
        interactive.router,
        narration.router,
        animate.router,
        stage.router,
        metrics.router,
        training.router,
    ):
        app.include_router(router, prefix=settings.api_prefix)

    @app.exception_handler(ConcurrencyError)
    async def _concurrency_handler(_request: Request, exc: ConcurrencyError):
        return JSONResponse(status_code=409, content={"code": "version_conflict", "detail": str(exc)})

    @app.exception_handler(ValueError)
    async def _value_error_handler(_request: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"code": "validation_error", "detail": str(exc)})

    @app.exception_handler(JSONGuardError)
    async def _json_guard_handler(_request: Request, exc: JSONGuardError):
        return JSONResponse(status_code=502, content={"code": "llm_json_invalid", "detail": str(exc)})

    @app.exception_handler(LLMError)
    async def _llm_error_handler(_request: Request, exc: LLMError):
        return JSONResponse(status_code=502, content={"code": "llm_error", "detail": str(exc)})

    _mount_static(app, settings)
    return app


def _mount_static(app: FastAPI, settings: Settings) -> None:
    """Serve generated assets and the production frontend build."""
    assets = Path(settings.asset_dir)
    assets.mkdir(parents=True, exist_ok=True)
    app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    dist = (REPO_DIR / "frontend" / "dist").resolve()
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=str(dist), html=True), name="frontend")


app = create_app()
