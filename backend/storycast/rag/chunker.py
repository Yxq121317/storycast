"""Character-bible / plot-history chunker for the RAG dialogue index.

For one ``(book, character)`` pair we materialise a small set of retrieval
namespaces — every namespace is prefixed with ``dialogue:<book>:<character>``:

``…:profile``      identity card (role, species, age, appearance)
``…:personality``  personality traits
``…:motivation``   motivation + catchphrase
``…:relations``    named relations (family/friends) and their role
``…:plot``         one chunk per page the character appears on (plot grounding)
``…:lines``        sample of the character's own historical lines (voice priming)
``…:index``        marker chunk holding the source fingerprint (rebuild detection)

The chunker is a pure builder: it reads through the generic repository and returns
:class:`ChunkSpec` objects.  Embedding and persistence live in :mod:`store`, which
keeps the expensive part (vectors) separate from the deterministic text layout that
tests can assert on.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from ..prompts.base import clip
from ..storage.db import Storage

INDEX_KIND = "index"
CHUNK_KINDS: tuple[str, ...] = (
    "profile",
    "personality",
    "motivation",
    "relations",
    "plot",
    "lines",
)
PLOT_TEXT_LIMIT = 600
LINE_TEXT_LIMIT = 220
MAX_LINE_CHUNKS = 10


@dataclass(frozen=True)
class ChunkSpec:
    """One retrieval unit, before it is embedded and persisted."""

    namespace: str
    ref_type: str
    ref_id: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChunkBuild:
    """Deterministic output of :func:`build_chunk_specs`."""

    book_id: str
    character_id: str
    fingerprint: str
    specs: list[ChunkSpec]
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.specs)


def namespace_prefix(book_id: str, character_id: str) -> str:
    """Root namespace shared by every chunk of one ``(book, character)`` index."""
    return f"dialogue:{book_id}:{character_id}"


def namespace_for(book_id: str, character_id: str, kind: str) -> str:
    """Full namespace for one chunk family."""
    return f"{namespace_prefix(book_id, character_id)}:{kind}"


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _fingerprint(
    *,
    character: dict[str, Any],
    book: dict[str, Any],
    pages: list[dict[str, Any]],
    lines: list[dict[str, Any]],
) -> str:
    """Hash every input that can change the chunk text (rebuild signal)."""
    payload = {
        "character": {
            key: character.get(key)
            for key in (
                "id",
                "name",
                "role",
                "species",
                "gender",
                "age",
                "appearance",
                "personality",
                "catchphrase",
                "motivation",
                "relations",
            )
        },
        "book": {key: book.get(key) for key in ("id", "title", "synopsis", "moral")},
        "pages": [
            {key: page.get(key) for key in ("id", "index_no", "title", "text", "character_names")}
            for page in pages
        ],
        "lines": [{key: line.get(key) for key in ("id", "content", "created_at")} for line in lines],
    }
    digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    return digest[:32]


def _relation_names(character: dict[str, Any]) -> str:
    relations = character.get("relations") or []
    parts: list[str] = []
    if isinstance(relations, list):
        for item in relations:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            relation = str(item.get("relation") or "").strip()
            if name:
                parts.append(f"{name}（{relation}）" if relation else name)
    return "、".join(parts)


def _mentions_character(page: dict[str, Any], character_name: str) -> bool:
    names = page.get("character_names") or []
    if isinstance(names, list) and any(str(name) == character_name for name in names):
        return True
    return bool(character_name and character_name in str(page.get("text") or ""))


def _character_lines(storage: Storage, book_id: str, character_id: str) -> list[dict[str, Any]]:
    """The character's own historical lines across all sessions of this book."""
    sessions = storage.find(
        "dialogue_sessions",
        {"book_id": book_id, "character_id": character_id},
        order_by="created_at ASC",
    )
    session_ids = {str(session.get("id")) for session in sessions}
    if not session_ids:
        return []
    messages = storage.find(
        "dialogue_messages",
        {"book_id": book_id},
        order_by="created_at ASC",
    )
    lines = [
        message
        for message in messages
        if str(message.get("session_id")) in session_ids and message.get("role") == "character"
    ]
    return lines[-MAX_LINE_CHUNKS:]


def build_chunk_specs(storage: Storage, book_id: str, character_id: str) -> ChunkBuild:
    """Build the deterministic chunk list for one ``(book, character)`` index.

    Raises:
        ValueError: if the book or the character row does not exist.
    """
    character = storage.get("characters", character_id)
    if not character or str(character.get("book_id")) != str(book_id):
        raise ValueError(f"character {character_id!r} not found in book {book_id!r}")
    book = storage.get("books", book_id)
    if not book:
        raise ValueError(f"book {book_id!r} not found")

    name = str(character.get("name") or "角色")
    prefix = namespace_prefix(book_id, character_id)
    specs: list[ChunkSpec] = []
    counts: dict[str, int] = {}

    profile_parts = [f"角色档案：{name}"]
    if character.get("role"):
        profile_parts.append(f"身份：{character['role']}")
    if character.get("species"):
        profile_parts.append(f"物种：{character['species']}")
    if character.get("gender"):
        profile_parts.append(f"性别：{character['gender']}")
    if character.get("age"):
        profile_parts.append(f"年龄：{character['age']}")
    if character.get("appearance"):
        profile_parts.append(f"外貌：{character['appearance']}")
    if len(profile_parts) > 1:
        specs.append(
            ChunkSpec(
                namespace=namespace_for(book_id, character_id, "profile"),
                ref_type="character",
                ref_id=character_id,
                text="；".join(profile_parts) + "。",
                meta={"kind": "profile", "name": name, "namespace": prefix},
            )
        )
        counts["profile"] = 1

    if character.get("personality"):
        specs.append(
            ChunkSpec(
                namespace=namespace_for(book_id, character_id, "personality"),
                ref_type="character",
                ref_id=character_id,
                text=f"{name}的性格：{character['personality']}。",
                meta={"kind": "personality", "name": name},
            )
        )
        counts["personality"] = 1

    motivation_parts: list[str] = []
    if character.get("motivation"):
        motivation_parts.append(f"{name}的动机：{character['motivation']}")
    if character.get("catchphrase"):
        motivation_parts.append(f"{name}的口头禅：{character['catchphrase']}")
    if motivation_parts:
        specs.append(
            ChunkSpec(
                namespace=namespace_for(book_id, character_id, "motivation"),
                ref_type="character",
                ref_id=character_id,
                text="；".join(motivation_parts) + "。",
                meta={"kind": "motivation", "name": name},
            )
        )
        counts["motivation"] = 1

    relation_text = _relation_names(character)
    if relation_text:
        specs.append(
            ChunkSpec(
                namespace=namespace_for(book_id, character_id, "relations"),
                ref_type="character",
                ref_id=character_id,
                text=f"{name}的关系：{relation_text}。",
                meta={"kind": "relations", "name": name},
            )
        )
        counts["relations"] = 1

    pages = storage.find("pages", {"book_id": book_id}, order_by="index_no ASC")
    plot_pages = [page for page in pages if _mentions_character(page, name)]
    plot_namespace = namespace_for(book_id, character_id, "plot")
    for page in plot_pages:
        page_text = clip(str(page.get("text") or ""), PLOT_TEXT_LIMIT)
        if not page_text:
            continue
        index_no = int(page.get("index_no") or 0)
        title = str(page.get("title") or "")
        heading = f"第{index_no}页《{title}》" if title else f"第{index_no}页"
        specs.append(
            ChunkSpec(
                namespace=plot_namespace,
                ref_type="page",
                ref_id=str(page.get("id") or ""),
                text=f"{heading}：{page_text}",
                meta={
                    "kind": "plot",
                    "page_index": index_no,
                    "page_title": title,
                    "name": name,
                },
            )
        )
    if plot_pages:
        counts["plot"] = len([spec for spec in specs if spec.namespace == plot_namespace])

    lines = _character_lines(storage, book_id, character_id)
    lines_namespace = namespace_for(book_id, character_id, "lines")
    for line in lines:
        content = clip(str(line.get("content") or ""), LINE_TEXT_LIMIT)
        if not content:
            continue
        specs.append(
            ChunkSpec(
                namespace=lines_namespace,
                ref_type="line",
                ref_id=str(line.get("id") or ""),
                text=f"{name}以前说过：{content}",
                meta={"kind": "lines", "name": name, "session_id": line.get("session_id", "")},
            )
        )
    if lines:
        counts["lines"] = len([spec for spec in specs if spec.namespace == lines_namespace])

    fingerprint = _fingerprint(character=character, book=book, pages=pages, lines=lines)
    return ChunkBuild(
        book_id=book_id,
        character_id=character_id,
        fingerprint=fingerprint,
        specs=specs,
        counts=counts,
    )


__all__ = [
    "CHUNK_KINDS",
    "INDEX_KIND",
    "ChunkBuild",
    "ChunkSpec",
    "build_chunk_specs",
    "namespace_for",
    "namespace_prefix",
]
