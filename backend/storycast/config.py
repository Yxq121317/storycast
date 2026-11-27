"""Runtime configuration for StoryCast.

Resolution order for every knob: environment variable > ``.env`` file (repository
root or ``backend/``) > hard-coded default.  The defaults are deliberately
offline-first: with no ``.env`` at all the whole product runs on the
deterministic Mock providers, which is what the test-suite and the demo rely on.

Three pluggable providers are configured here:

* **LLM** (``LLM_MODE``): ``auto`` (real endpoint when configured, degrade to
  Mock on any failure) / ``real`` / ``mock``.
* **Image generation** (``IMAGE_MODE``): DashScope Wanx (通义万相) or the offline
  SVG character painter.
* **Embeddings** (``EMBEDDING_MODE``): DashScope text-embedding, a custom
  OpenAI-compatible ``/embeddings`` endpoint, or a deterministic hash embedder.

``auto`` is always the recommended value: a demo must never hang or crash
because a third-party endpoint is down.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
PACKAGE_DIR = Path(__file__).resolve().parent


def _parse_env_file(path: Path, into: dict[str, str]) -> None:
    """Minimal ``.env`` parser (no python-dotenv dependency).

    Supports ``KEY=value``, ``export KEY=value``, ``#`` comments, blank lines and
    single/double quoted values.  Existing keys are never overwritten so that a
    real shell environment always wins.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):  # pragma: no cover - unreadable env file
        return
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in into:
            into[key] = value


def _bootstrap_env() -> None:
    """Load the repository ``.env`` once, without overriding real env vars."""
    if getattr(_bootstrap_env, "_done", False):  # pragma: no cover - tiny guard
        return
    collected: dict[str, str] = {}
    for candidate in (REPO_DIR / ".env", BACKEND_DIR / ".env"):
        if candidate.exists():
            _parse_env_file(candidate, collected)
    for key, value in collected.items():
        os.environ.setdefault(key, value)
    _bootstrap_env._done = True  # type: ignore[attr-defined]


_bootstrap_env()


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _env_alias(default: str, *names: str) -> str:
    """Return the first non-empty value among ``names`` (alias chain)."""
    for name in names:
        value = os.environ.get(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "y"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(float(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _mode(raw: str) -> str:
    value = (raw or "auto").strip().lower()
    return value if value in {"auto", "real", "mock"} else "auto"


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings; read via :func:`get_settings`."""

    app_name: str = "StoryCast"
    env: str = field(default_factory=lambda: _env("STORYCAST_ENV", "dev"))
    debug: bool = field(default_factory=lambda: _env_bool("STORYCAST_DEBUG", False))

    # --- storage -----------------------------------------------------------------
    data_dir: Path = field(default_factory=lambda: Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))))
    db_path: Path = field(
        default_factory=lambda: Path(
            _env("STORYCAST_DB_PATH", str(Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))) / "storycast.db"))
        )
    )
    asset_dir: Path = field(
        default_factory=lambda: Path(
            _env("STORYCAST_ASSET_DIR", str(Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))) / "assets"))
        )
    )
    image_cache_dir: Path = field(
        default_factory=lambda: Path(
            _env("IMAGE_CACHE_DIR", str(Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))) / "image_cache"))
        )
    )
    trace_dir: Path = field(
        default_factory=lambda: Path(
            _env("STORYCAST_TRACE_DIR", str(Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))) / "traces"))
        )
    )
    eval_dir: Path = field(
        default_factory=lambda: Path(
            _env("STORYCAST_EVAL_DIR", str(Path(_env("STORYCAST_DATA_DIR", str(BACKEND_DIR / ".data"))) / "evals"))
        )
    )
    seed_dir: Path = field(
        default_factory=lambda: Path(_env("STORYCAST_SEED_DIR", str(PACKAGE_DIR / "data" / "seed")))
    )
    max_upload_mb: int = field(default_factory=lambda: _env_int("STORYCAST_MAX_UPLOAD_MB", 20))

    # --- LLM ---------------------------------------------------------------------
    llm_mode: str = field(default_factory=lambda: _mode(_env_alias("auto", "LLM_MODE", "STORYCAST_LLM_MODE")))
    llm_base_url: str = field(default_factory=lambda: _env_alias("https://api.deepseek.com", "BASE_URL", "LLM_BASE_URL"))
    llm_api_key: str = field(default_factory=lambda: _env_alias("", "API_KEY", "LLM_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env_alias("deepseek-chat", "MODEL_NAME", "LLM_MODEL"))
    llm_timeout_s: float = field(default_factory=lambda: _env_float("LLM_TIMEOUT_S", 120.0))
    llm_temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.7))
    llm_max_tokens: int = field(default_factory=lambda: _env_int("LLM_MAX_TOKENS", 4096))
    llm_json_retries: int = field(default_factory=lambda: _env_int("LLM_JSON_RETRIES", 2))
    llm_stream: bool = field(default_factory=lambda: _env_bool("LLM_STREAM", True))

    # --- AIGC images -------------------------------------------------------------
    image_mode: str = field(default_factory=lambda: _mode(_env("IMAGE_MODE", "auto")))
    image_api_key: str = field(
        default_factory=lambda: _env_alias("", "IMAGE_API_KEY", "DASHSCOPE_API_KEY", "ASR_API_KEY")
    )
    image_model: str = field(default_factory=lambda: _env("IMAGE_MODEL", "wanx2.1-t2i-turbo"))
    image_base_url: str = field(
        default_factory=lambda: _env_alias("https://dashscope.aliyuncs.com", "IMAGE_BASE_URL", "ASR_BASE_URL_BASE")
    )
    image_size: str = field(default_factory=lambda: _env("IMAGE_SIZE", "1024*1024"))
    image_timeout_s: float = field(default_factory=lambda: _env_float("IMAGE_TIMEOUT_S", 180.0))
    image_poll_interval_s: float = field(default_factory=lambda: _env_float("IMAGE_POLL_INTERVAL_S", 2.0))

    # --- 图生视频（页面动态化）---------------------------------------------------
    # auto: 优先真实图生视频 API（需要 png/mp4 的公网 URL），不可用则用本地
    #       FFmpeg/Pillow 渲染 3-5s 无声循环动效（Ken Burns ping-pong）兜底；
    # real: 只允许真实 API；mock: 只做本地动效。
    video_mode: str = field(default_factory=lambda: _mode(_env("VIDEO_MODE", "auto")))
    video_provider: str = field(default_factory=lambda: _env("VIDEO_PROVIDER", "auto").strip().lower())
    video_api_key: str = field(
        default_factory=lambda: _env_alias("", "VIDEO_API_KEY", "I2V_API_KEY", "DASHSCOPE_API_KEY", "ASR_API_KEY")
    )
    video_model: str = field(default_factory=lambda: _env("VIDEO_MODEL", "wanx2.1-i2v-turbo"))
    video_base_url: str = field(default_factory=lambda: _env("VIDEO_BASE_URL", "https://dashscope.aliyuncs.com"))
    video_duration_s: float = field(default_factory=lambda: _env_float("VIDEO_DURATION_S", 4.0))
    video_timeout_s: float = field(default_factory=lambda: _env_float("VIDEO_TIMEOUT_S", 300.0))

    # --- Embeddings / RAG --------------------------------------------------------
    embedding_mode: str = field(default_factory=lambda: _mode(_env("EMBEDDING_MODE", "auto")))
    embedding_api_key: str = field(
        default_factory=lambda: _env_alias("", "EMBEDDING_API_KEY", "DASHSCOPE_API_KEY", "ASR_API_KEY")
    )
    embedding_model: str = field(default_factory=lambda: _env("EMBEDDING_MODEL", "text-embedding-v4"))
    embedding_base_url: str = field(default_factory=lambda: _env("EMBEDDING_BASE_URL", "https://dashscope.aliyuncs.com"))
    embedding_dim: int = field(default_factory=lambda: _env_int("EMBEDDING_DIM", 1024))
    embedding_timeout_s: float = field(default_factory=lambda: _env_float("EMBEDDING_TIMEOUT_S", 20.0))
    # 自定义 OpenAI 兼容 embedding 端点（若有配置则优先尝试）
    custom_embedding_base_url: str = field(default_factory=lambda: _env("EMB_BASE_URL", ""))
    custom_embedding_model: str = field(default_factory=lambda: _env("EMB_MODEL_NAME", ""))
    custom_embedding_api_key: str = field(default_factory=lambda: _env("EMB_API_KEY", ""))

    # --- generation behaviour ----------------------------------------------------
    default_page_count: int = field(default_factory=lambda: _env_int("STORYCAST_DEFAULT_PAGES", 8))
    max_page_count: int = field(default_factory=lambda: _env_int("STORYCAST_MAX_PAGES", 16))
    rag_top_k: int = field(default_factory=lambda: _env_int("RAG_TOP_K", 6))
    rag_rerank: bool = field(default_factory=lambda: _env_bool("RAG_RERANK", True))
    dialogue_faithfulness_threshold: float = field(
        default_factory=lambda: _env_float("DIALOGUE_FAITHFULNESS_THRESHOLD", 0.75)
    )

    # --- observability -----------------------------------------------------------
    langfuse_enabled: bool = field(default_factory=lambda: _env_bool("LANGFUSE_ENABLED", False))
    langfuse_public_key: str = field(default_factory=lambda: _env("LANGFUSE_PUBLIC_KEY", ""))
    langfuse_secret_key: str = field(default_factory=lambda: _env("LANGFUSE_SECRET_KEY", ""))
    langfuse_host: str = field(default_factory=lambda: _env("LANGFUSE_HOST", "https://cloud.langfuse.com"))
    langfuse_timeout_s: float = field(default_factory=lambda: _env_float("LANGFUSE_TIMEOUT_S", 5.0))

    # --- HTTP --------------------------------------------------------------------
    cors_origins: list[str] = field(default_factory=lambda: _env_list("STORYCAST_CORS_ORIGINS", ["*"]))
    api_prefix: str = field(default_factory=lambda: _env("STORYCAST_API_PREFIX", "/api"))

    @property
    def offline(self) -> bool:
        """True when every provider is forced to its deterministic Mock."""
        return self.llm_mode == "mock" and self.image_mode == "mock" and self.embedding_mode == "mock"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.asset_dir,
            self.image_cache_dir,
            self.trace_dir,
            self.eval_dir,
            self.db_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def with_overrides(self, **kwargs: object) -> "Settings":
        return replace(self, **kwargs)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings object (cached)."""
    settings = Settings()
    settings.ensure_dirs()
    return settings


def reset_settings_cache() -> None:
    """Testing helper: drop the cached settings object."""
    get_settings.cache_clear()
