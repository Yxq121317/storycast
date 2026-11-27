"""SQLite persistence layer — one generic, typed repository for the whole product.

Why not an ORM: the demo must run on a bare Python install (stdlib ``sqlite3``
only), every query is small, and a generic key/value-shaped repository keeps the
feature modules from stepping on each other (they never edit this file — new
queries are expressed through :meth:`Storage.find` / :meth:`Storage.query`).

Conventions
-----------
* ids are strings (``pg_…``, ``ch_…``) and timestamps are ISO-8601 UTC strings;
* columns ending in ``_json`` (declared in :data:`JSON_COLUMNS`) are transparently
  encoded on write and decoded on read;
* every table has ``id`` + ``created_at``; mutable tables also carry ``updated_at``
  which the layer maintains automatically;
* ``pages.version`` is optimistic-lock protected via ``expected_version``.

A caller may always fall back to :meth:`Storage.query` / :meth:`Storage.execute`
for aggregate SQL, but inserts/updates should go through the typed helpers so that
JSON encoding, timestamps and unknown-column typos are handled consistently.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..config import Settings, get_settings
from ..schemas.common import new_id, utc_now

SCHEMA_VERSION = 1

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS courses (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    subject         TEXT NOT NULL DEFAULT '语言',
    grade           TEXT NOT NULL DEFAULT '中班',
    theme           TEXT NOT NULL DEFAULT '',
    summary         TEXT NOT NULL DEFAULT '',
    story_idea      TEXT NOT NULL DEFAULT '',
    cover_asset_id  TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS books (
    id              TEXT PRIMARY KEY,
    course_id       TEXT NOT NULL,
    title           TEXT NOT NULL,
    style           TEXT NOT NULL DEFAULT '温暖水彩',
    page_count      INTEGER NOT NULL DEFAULT 8,
    status          TEXT NOT NULL DEFAULT 'draft',
    synopsis        TEXT NOT NULL DEFAULT '',
    moral           TEXT NOT NULL DEFAULT '',
    visual_style    TEXT NOT NULL DEFAULT '',
    cover_asset_id  TEXT NOT NULL DEFAULT '',
    outline_json    TEXT NOT NULL DEFAULT '{}',
    memory_json     TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pages (
    id                  TEXT PRIMARY KEY,
    book_id             TEXT NOT NULL,
    index_no            INTEGER NOT NULL,
    title               TEXT NOT NULL DEFAULT '',
    text                TEXT NOT NULL DEFAULT '',
    illustration_prompt TEXT NOT NULL DEFAULT '',
    character_names     TEXT NOT NULL DEFAULT '[]',
    interaction_hint    TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL DEFAULT 'pending',
    version             INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS page_versions (
    id                  TEXT PRIMARY KEY,
    book_id             TEXT NOT NULL,
    page_id             TEXT NOT NULL,
    version             INTEGER NOT NULL,
    title               TEXT NOT NULL DEFAULT '',
    text                TEXT NOT NULL DEFAULT '',
    illustration_prompt TEXT NOT NULL DEFAULT '',
    character_names     TEXT NOT NULL DEFAULT '[]',
    source              TEXT NOT NULL DEFAULT 'generate',
    note                TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS characters (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    name            TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT '主角',
    species         TEXT NOT NULL DEFAULT '',
    gender          TEXT NOT NULL DEFAULT '',
    age             TEXT NOT NULL DEFAULT '',
    appearance      TEXT NOT NULL DEFAULT '',
    personality     TEXT NOT NULL DEFAULT '',
    catchphrase     TEXT NOT NULL DEFAULT '',
    motivation      TEXT NOT NULL DEFAULT '',
    relations       TEXT NOT NULL DEFAULT '[]',
    color_palette   TEXT NOT NULL DEFAULT '[]',
    prompt          TEXT NOT NULL DEFAULT '',
    negative_prompt TEXT NOT NULL DEFAULT '',
    prompt_status   TEXT NOT NULL DEFAULT 'draft',
    source          TEXT NOT NULL DEFAULT 'llm_extract',
    avatar_asset_id TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS props (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    name            TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    prompt          TEXT NOT NULL DEFAULT '',
    prompt_status   TEXT NOT NULL DEFAULT 'draft',
    source          TEXT NOT NULL DEFAULT 'llm_extract',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS assets (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    owner_type      TEXT NOT NULL,
    owner_id        TEXT NOT NULL,
    kind            TEXT NOT NULL,
    path            TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    mime            TEXT NOT NULL DEFAULT 'image/png',
    width           INTEGER NOT NULL DEFAULT 0,
    height          INTEGER NOT NULL DEFAULT 0,
    transparent     INTEGER NOT NULL DEFAULT 0,
    provider        TEXT NOT NULL DEFAULT '',
    prompt          TEXT NOT NULL DEFAULT '',
    source_asset_id TEXT NOT NULL DEFAULT '',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interactive_pages (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    page_id         TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'tap',
    description     TEXT NOT NULL DEFAULT '',
    html            TEXT NOT NULL DEFAULT '',
    css             TEXT NOT NULL DEFAULT '',
    js              TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'draft',
    provider        TEXT NOT NULL DEFAULT '',
    degraded        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogue_sessions (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    character_id    TEXT NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    memory_json     TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogue_messages (
    id                  TEXT PRIMARY KEY,
    session_id          TEXT NOT NULL,
    book_id             TEXT NOT NULL DEFAULT '',
    role                TEXT NOT NULL,
    content             TEXT NOT NULL,
    citations_json      TEXT NOT NULL DEFAULT '[]',
    faithfulness_json   TEXT NOT NULL DEFAULT '{}',
    latency_ms          INTEGER NOT NULL DEFAULT 0,
    provider            TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS edits (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    target_type     TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    field           TEXT NOT NULL DEFAULT '',
    before_text     TEXT NOT NULL DEFAULT '',
    after_text      TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT 'teacher',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generation_runs (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'story',
    status          TEXT NOT NULL DEFAULT 'running',
    provider        TEXT NOT NULL DEFAULT '',
    degraded        INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT NOT NULL,
    finished_at     TEXT NOT NULL DEFAULT '',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    error           TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS traces (
    id              TEXT PRIMARY KEY,
    trace_id        TEXT NOT NULL,
    name            TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'story',
    status          TEXT NOT NULL DEFAULT 'ok',
    book_id         TEXT NOT NULL DEFAULT '',
    latency_ms      INTEGER NOT NULL DEFAULT 0,
    provider        TEXT NOT NULL DEFAULT '',
    degraded        INTEGER NOT NULL DEFAULT 0,
    payload_json    TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metric_events (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    value           REAL NOT NULL DEFAULT 1,
    book_id         TEXT NOT NULL DEFAULT '',
    labels_json     TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evals (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL,
    dataset         TEXT NOT NULL DEFAULT '',
    provider        TEXT NOT NULL DEFAULT '',
    metrics_json    TEXT NOT NULL DEFAULT '[]',
    cases_json      TEXT NOT NULL DEFAULT '[]',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id              TEXT PRIMARY KEY,
    namespace       TEXT NOT NULL,
    book_id         TEXT NOT NULL DEFAULT '',
    ref_type        TEXT NOT NULL DEFAULT '',
    ref_id          TEXT NOT NULL DEFAULT '',
    text            TEXT NOT NULL DEFAULT '',
    embedding_json  TEXT NOT NULL DEFAULT '[]',
    meta_json       TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS uploads (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'image',
    path            TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    mime            TEXT NOT NULL DEFAULT '',
    bytes           INTEGER NOT NULL DEFAULT 0,
    width           INTEGER NOT NULL DEFAULT 0,
    height          INTEGER NOT NULL DEFAULT 0,
    meta_json       TEXT NOT NULL DEFAULT '{}',
    created_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_books_course        ON books(course_id);
CREATE INDEX IF NOT EXISTS idx_pages_book          ON pages(book_id, index_no);
CREATE INDEX IF NOT EXISTS idx_versions_page       ON page_versions(page_id, version);
CREATE INDEX IF NOT EXISTS idx_characters_book     ON characters(book_id);
CREATE INDEX IF NOT EXISTS idx_assets_book         ON assets(book_id, owner_id);
CREATE INDEX IF NOT EXISTS idx_interactive_book    ON interactive_pages(book_id);
CREATE INDEX IF NOT EXISTS idx_sessions_book       ON dialogue_sessions(book_id);
CREATE INDEX IF NOT EXISTS idx_messages_session    ON dialogue_messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_edits_book          ON edits(book_id, created_at);
CREATE INDEX IF NOT EXISTS idx_runs_book           ON generation_runs(book_id, started_at);
CREATE INDEX IF NOT EXISTS idx_traces_created      ON traces(created_at);
CREATE INDEX IF NOT EXISTS idx_metrics_name        ON metric_events(name, created_at);
CREATE INDEX IF NOT EXISTS idx_chunks_namespace    ON chunks(namespace, book_id);

CREATE TABLE IF NOT EXISTS book_voices (
    id              TEXT PRIMARY KEY,
    book_id         TEXT NOT NULL,
    character_id    TEXT NOT NULL,
    voice           TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(book_id, character_id)
);

CREATE INDEX IF NOT EXISTS idx_voices_book ON book_voices(book_id);
"""

# Columns holding JSON documents (auto encode/decode).
JSON_COLUMNS: dict[str, set[str]] = {
    "books": {"outline_json", "memory_json"},
    "pages": {"character_names"},
    "page_versions": {"character_names"},
    "characters": {"relations", "color_palette"},
    "assets": {"meta_json"},
    "dialogue_sessions": {"memory_json"},
    "dialogue_messages": {"citations_json", "faithfulness_json"},
    "generation_runs": {"meta_json"},
    "traces": {"payload_json"},
    "metric_events": {"labels_json"},
    "evals": {"metrics_json", "cases_json"},
    "chunks": {"embedding_json", "meta_json"},
    "uploads": {"meta_json"},
}

TABLE_PKS: dict[str, str] = {
    "courses": "id",
    "books": "id",
    "pages": "id",
    "page_versions": "id",
    "characters": "id",
    "props": "id",
    "assets": "id",
    "interactive_pages": "id",
    "dialogue_sessions": "id",
    "dialogue_messages": "id",
    "edits": "id",
    "generation_runs": "id",
    "traces": "id",
    "metric_events": "id",
    "evals": "id",
    "chunks": "id",
    "uploads": "id",
    "book_voices": "id",
}

# Human-readable id prefixes promised by docs/api.md (``cr_`` course, ``bk_`` book ...).
ID_PREFIX: dict[str, str] = {
    "courses": "cr",
    "books": "bk",
    "pages": "pg",
    "page_versions": "pv",
    "characters": "ch",
    "props": "pr",
    "assets": "as",
    "interactive_pages": "ip",
    "dialogue_sessions": "ds",
    "dialogue_messages": "dm",
    "edits": "ed",
    "generation_runs": "ru",
    "traces": "tr",
    "metric_events": "me",
    "evals": "ev",
    "chunks": "ck",
    "uploads": "up",
    "book_voices": "bv",
}


class StorageError(RuntimeError):
    """Raised for invalid repository usage (unknown table/column, ...)."""


class ConcurrencyError(StorageError):
    """Optimistic-lock failure: the row changed under us."""


class Storage:
    """Thread-safe (per-thread connection) SQLite repository."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._columns: dict[str, list[str]] = {}
        self.init_schema()

    # -- connection ----------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=10000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def init_schema(self) -> None:
        self.conn.executescript(SCHEMA_SQL)
        self.conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    # -- introspection -------------------------------------------------------

    def columns(self, table: str) -> list[str]:
        cached = self._columns.get(table)
        if cached is None:
            if table not in TABLE_PKS:
                raise StorageError(f"unknown table: {table!r}")
            rows = self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            cached = [row["name"] for row in rows]
            self._columns[table] = cached
        return cached

    def _encode(self, table: str, record: Mapping[str, Any]) -> dict[str, Any]:
        json_cols = JSON_COLUMNS.get(table, set())
        columns = set(self.columns(table))
        encoded: dict[str, Any] = {}
        for key, value in record.items():
            if key not in columns:
                raise StorageError(f"unknown column {key!r} for table {table!r}")
            if key in json_cols:
                encoded[key] = json.dumps(value if value is not None else {}, ensure_ascii=False)
            elif isinstance(value, bool):
                encoded[key] = int(value)
            else:
                encoded[key] = value
        return encoded

    def _decode(self, table: str, row: sqlite3.Row | Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        for column in JSON_COLUMNS.get(table, set()):
            if column in data and isinstance(data[column], str):
                try:
                    data[column] = json.loads(data[column])
                except json.JSONDecodeError:
                    data[column] = None
        return data

    # -- writes --------------------------------------------------------------

    def insert(self, table: str, record: Mapping[str, Any]) -> dict[str, Any]:
        if table not in TABLE_PKS:
            raise StorageError(f"unknown table: {table!r}")
        record = dict(record)
        now = utc_now()
        if "id" in self.columns(table) and not record.get("id"):
            record["id"] = new_id(ID_PREFIX.get(table, table[:2]))
        for stamp in ("created_at", "updated_at"):
            if stamp in self.columns(table) and not record.get(stamp):
                record[stamp] = now
        data = self._encode(table, record)
        placeholders = ", ".join(f":{key}" for key in data)
        columns = ", ".join(data)
        with self.transaction() as conn:
            conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", data)
        return self.get(table, str(record["id"]))  # type: ignore[return-value]

    def insert_many(self, table: str, records: Sequence[Mapping[str, Any]]) -> int:
        count = 0
        for record in records:
            self.insert(table, record)
            count += 1
        return count

    def update(
        self,
        table: str,
        pk_value: str,
        patch: Mapping[str, Any],
        *,
        expected_version: int | None = None,
    ) -> dict[str, Any] | None:
        """Patch a row.  With ``expected_version`` the update is a CAS on ``version``."""
        columns = set(self.columns(table))
        patch = dict(patch)
        patch.pop("id", None)
        patch.pop("created_at", None)
        if "updated_at" in columns:
            patch["updated_at"] = utc_now()
        data = self._encode(table, patch)
        if not data:
            return self.get(table, pk_value)

        pk = TABLE_PKS[table]
        assignments = ", ".join(f"{key} = :{key}" for key in data)
        data["__pk"] = pk_value
        sql = f"UPDATE {table} SET {assignments} WHERE {pk} = :__pk"
        if expected_version is not None:
            sql += " AND version = :__expected"
            data["__expected"] = int(expected_version)
        with self.transaction() as conn:
            cursor = conn.execute(sql, data)
        if expected_version is not None and cursor.rowcount == 0:
            raise ConcurrencyError(f"{table}:{pk_value} version changed (expected {expected_version})")
        return self.get(table, pk_value)

    def upsert(self, table: str, record: Mapping[str, Any]) -> dict[str, Any]:
        pk = TABLE_PKS[table]
        existing = self.get(table, str(record.get(pk) or ""))
        if existing:
            return self.update(table, str(record[pk]), record) or existing
        return self.insert(table, record)

    def delete(self, table: str, pk_value: str) -> bool:
        pk = TABLE_PKS[table]
        with self.transaction() as conn:
            cursor = conn.execute(f"DELETE FROM {table} WHERE {pk} = ?", (pk_value,))
        return cursor.rowcount > 0

    def delete_where(self, table: str, where: Mapping[str, Any]) -> int:
        clause, params = self._where(where)
        with self.transaction() as conn:
            cursor = conn.execute(f"DELETE FROM {table}{clause}", params)
        return cursor.rowcount

    # -- reads ---------------------------------------------------------------

    def get(self, table: str, pk_value: str) -> dict[str, Any] | None:
        pk = TABLE_PKS.get(table)
        if pk is None:
            raise StorageError(f"unknown table: {table!r}")
        row = self.conn.execute(f"SELECT * FROM {table} WHERE {pk} = ?", (pk_value,)).fetchone()
        return self._decode(table, row)

    def find(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        *,
        order_by: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clause, params = self._where(where or {})
        sql = f"SELECT * FROM {table}{clause}"
        if order_by:
            sql += f" ORDER BY {order_by}"
        if limit is not None:
            sql += f" LIMIT {int(limit)} OFFSET {int(offset)}"
        rows = self.conn.execute(sql, params).fetchall()
        return [self._decode(table, row) for row in rows]  # type: ignore[misc]

    def find_one(self, table: str, where: Mapping[str, Any], *, order_by: str | None = None) -> dict[str, Any] | None:
        rows = self.find(table, where, order_by=order_by, limit=1)
        return rows[0] if rows else None

    def count(self, table: str, where: Mapping[str, Any] | None = None) -> int:
        clause, params = self._where(where or {})
        row = self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}{clause}", params).fetchone()
        return int(row["n"]) if row else 0

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        """Raw SELECT escape hatch (aggregates, joins).  Returns plain dicts."""
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.transaction() as conn:
            cursor = conn.execute(sql, tuple(params))
        return cursor.rowcount

    @staticmethod
    def _where(where: Mapping[str, Any]) -> tuple[str, list[Any]]:
        if not where:
            return "", []
        clauses: list[str] = []
        params: list[Any] = []
        for key, value in where.items():
            if value is None:
                clauses.append(f"{key} IS NULL")
            else:
                clauses.append(f"{key} = ?")
                params.append(value)
        return " WHERE " + " AND ".join(clauses), params

    # -- testing helpers -----------------------------------------------------

    def reset(self) -> None:
        """Drop every table (tests only)."""
        with self.transaction() as conn:
            conn.executescript(
                "\n".join(
                    f"DROP TABLE IF EXISTS {table};"
                    for table in (
                        "uploads",
                        "chunks",
                        "evals",
                        "metric_events",
                        "traces",
                        "generation_runs",
                        "edits",
                        "dialogue_messages",
                        "dialogue_sessions",
                        "interactive_pages",
                        "assets",
                        "props",
                        "characters",
                        "page_versions",
                        "pages",
                        "books",
                        "courses",
                    )
                )
            )
        self._columns.clear()
        self.init_schema()


_STORAGE: Storage | None = None


def get_storage(settings: Settings | None = None) -> Storage:
    """Process-wide storage singleton (keyed by settings' db path)."""
    global _STORAGE
    settings = settings or get_settings()
    if _STORAGE is None or _STORAGE.db_path != settings.db_path:
        _STORAGE = Storage(settings.db_path)
    return _STORAGE


def reset_storage() -> None:
    """Testing helper: drop the singleton (does not touch the database)."""
    global _STORAGE
    if _STORAGE is not None:
        _STORAGE.close()
    _STORAGE = None


__all__ = [
    "ConcurrencyError",
    "ID_PREFIX",
    "JSON_COLUMNS",
    "SCHEMA_SQL",
    "Storage",
    "StorageError",
    "TABLE_PKS",
    "get_storage",
    "reset_storage",
]
