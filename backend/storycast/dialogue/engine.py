"""Role-play dialogue engine: retrieval -> grounded in-character reply -> audit.

One dialogue turn is a small RAG pipeline:

1. load session/character/book, refresh the character's chunk index if its source
   content changed (:mod:`storycast.rag.store`);
2. retrieve the top-k hybrid chunks for the child/teacher utterance;
3. in **strict** mode, if no chunk is relevant enough, skip generation entirely and
   ask a deterministic in-character clarifying question (never invent an answer);
4. otherwise stream a reply from the ``dialogue_reply`` text task with the character
   bible, retrieved evidence and rolling memory injected into the prompt;
5. audit the reply (:mod:`storycast.dialogue.faithfulness`), persist both messages
   with citations/report/latency/provider, and roll the session memory forward.

``run_turn`` is an async event generator consumed by the SSE route (deltas first,
then citations/faithfulness/message), while ``chat`` exposes the same turn as a
non-streaming :class:`DialogueReply` for tests and batch evaluation.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings, get_settings
from ..llm.base import BaseLLMProvider, LLMError
from ..prompts.dialogue import DIALOGUE_TASK, build_dialogue_messages, clarifying_question
from ..quality.tracer import Tracer
from ..rag import store as rag_store
from ..rag.store import RetrievedChunk
from ..schemas.dialogue import Citation, DialogueMessageOut, DialogueReply, FaithfulnessReport
from . import service
from . import mock as _dialogue_mock  # noqa: F401  (import side effect: registers mock fixtures)
from .faithfulness import audit_reply
from .service import DialogueNotFound

logger = logging.getLogger("storycast.dialogue.engine")

HISTORY_MESSAGES = 12
MAX_CITATIONS = 8


@dataclass
class TurnPreparation:
    """Everything resolved before generation: scope, evidence, citations, history."""

    session: dict[str, Any]
    character: dict[str, Any]
    book: dict[str, Any]
    retrieved: list[RetrievedChunk]
    citations: list[Citation]
    strict_no_evidence: bool
    prior_messages: list[dict[str, Any]] = field(default_factory=list)
    index_info: dict[str, Any] = field(default_factory=dict)
    provider: str = ""
    degraded: bool = False
    last_content: str = ""

    @property
    def character_name(self) -> str:
        return str(self.character.get("name") or "")

    @property
    def memory(self) -> dict[str, Any]:
        value = self.session.get("memory_json")
        return dict(value) if isinstance(value, dict) else {}


class DialogueEngine:
    """RAG + role-play orchestrator bound to one storage/provider/settings tuple."""

    def __init__(
        self,
        *,
        storage: Any,
        llm: BaseLLMProvider,
        settings: Settings | None = None,
        tracer: Tracer | None = None,
    ):
        self.storage = storage
        self.llm = llm
        self.settings = settings or get_settings()
        self.tracer = tracer

    # -- scope / index -------------------------------------------------------

    async def ensure_index(self, book_id: str, character_id: str) -> dict[str, Any]:
        """Refresh the ``(book, character)`` chunk index (hash-invalidated rebuild)."""
        return await rag_store.ensure_book_index(
            self.storage, book_id, character_id, settings=self.settings
        )

    async def prepare(
        self,
        session_id: str,
        message: str,
        *,
        top_k: int | None = None,
        strict: bool = True,
    ) -> TurnPreparation:
        """Resolve session scope, rebuild the index and retrieve evidence."""
        session = service.get_session_row(self.storage, session_id)
        book_id = str(session.get("book_id") or "")
        character_id = str(session.get("character_id") or "")
        character = self.storage.get("characters", character_id)
        if not character:
            raise DialogueNotFound(f"character {character_id!r} not found for session {session_id!r}")
        book = self.storage.get("books", book_id)
        if not book:
            raise DialogueNotFound(f"book {book_id!r} not found for session {session_id!r}")

        index_info = await self.ensure_index(book_id, character_id)
        retrieved = await rag_store.retrieve(
            self.storage,
            message,
            book_id=book_id,
            character_id=character_id,
            top_k=top_k,
            settings=self.settings,
        )
        strict_no_evidence = bool(strict) and not rag_store.has_evidence(retrieved)
        citations = [] if strict_no_evidence else citations_from_chunks(retrieved, limit=MAX_CITATIONS)
        prior_messages = service.recent_messages(self.storage, session_id, limit=HISTORY_MESSAGES)
        return TurnPreparation(
            session=session,
            character=character,
            book=book,
            retrieved=retrieved,
            citations=citations,
            strict_no_evidence=strict_no_evidence,
            prior_messages=prior_messages,
            index_info=index_info,
        )

    # -- generation ----------------------------------------------------------

    def build_messages(self, preparation: TurnPreparation, message: str) -> list[dict[str, str]]:
        """Assemble the role-play prompt for this turn."""
        return build_dialogue_messages(
            character=preparation.character,
            book=preparation.book,
            message=message,
            retrieved=preparation.retrieved,
            memory=preparation.memory,
            strict=not preparation.strict_no_evidence,
        )

    def mock_context(self, preparation: TurnPreparation, message: str) -> dict[str, Any]:
        """Context dict handed to the provider (also the Mock fixture's input)."""
        return {
            "character": preparation.character,
            "book": preparation.book,
            "message": message,
            "citations": [citation.model_dump() for citation in preparation.citations],
            "memory": preparation.memory,
            "strict": not preparation.strict_no_evidence,
            "turn": int(preparation.memory.get("turn_count") or 0),
        }

    def _provider_label(self) -> str:
        return str(getattr(self.llm, "model", "") or getattr(self.llm, "name", "") or "unknown")

    def _degraded(self) -> bool:
        if bool(getattr(self.llm, "degraded", False)):
            return True
        mode = str(getattr(self.llm, "mode", ""))
        return mode not in {"", "mock"} and getattr(self.llm, "primary", None) is None

    async def stream_reply(
        self,
        preparation: TurnPreparation,
        message: str,
    ) -> AsyncIterator[str]:
        """Stream reply chunks, recording the final content/provider on ``preparation``.

        Strict no-evidence turns stream the deterministic clarifying question instead
        of calling the LLM, so no unsupported content can ever be generated.
        """
        if preparation.strict_no_evidence:
            preparation.provider = "rule"
            preparation.degraded = False
            content = clarifying_question(preparation.character, message)
            preparation.last_content = content
            for start in range(0, len(content), 14):
                yield content[start : start + 14]
            return

        preparation.provider = self._provider_label()
        preparation.degraded = self._degraded()
        messages = self.build_messages(preparation, message)
        context = self.mock_context(preparation, message)
        chunks: list[str] = []
        async for chunk in self.llm.stream(messages, task=DIALOGUE_TASK, context=context):
            if not chunk:
                continue
            chunks.append(chunk)
            yield chunk
        content = "".join(chunks).strip()

        if not content:
            # Some providers do not implement streaming; fall back to a one-shot call.
            try:
                response = await self.llm.complete(messages, task=DIALOGUE_TASK, context=context)
                content = (response.text or "").strip()
            except LLMError as exc:  # pragma: no cover - provider failure path
                logger.warning("dialogue reply fallback failed: %s", exc)
                content = ""
            if content:
                yield content

        if not content:  # pragma: no cover - degraded double-failure safety net
            content = clarifying_question(preparation.character, message)
            preparation.provider = "rule"
            preparation.degraded = True
            yield content
        preparation.last_content = content

    # -- turn ----------------------------------------------------------------

    async def run_turn(
        self,
        session_id: str,
        message: str,
        *,
        top_k: int | None = None,
        strict: bool = True,
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Run one full turn, yielding ``(event, data)`` in SSE order.

        Events yielded (the route wraps them in ``started`` / ``error`` / ``done``):
        ``delta`` (many), then ``citations``, ``faithfulness``, ``message``.
        """
        started = time.perf_counter()
        preparation = await self.prepare(session_id, message, top_k=top_k, strict=strict)
        service.insert_user_message(self.storage, preparation.session, message)

        parts: list[str] = []
        async for chunk in self.stream_reply(preparation, message):
            parts.append(chunk)
            yield ("delta", {"text": chunk})
        content = preparation.last_content or "".join(parts).strip()

        prior_messages = service.recent_messages(self.storage, session_id, limit=HISTORY_MESSAGES)
        report = await audit_reply(
            reply=content,
            character=preparation.character,
            retrieved=preparation.retrieved,
            prior_messages=prior_messages,
            llm=self.llm,
            settings=self.settings,
            strict_no_evidence=preparation.strict_no_evidence,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        citations = [] if preparation.strict_no_evidence else preparation.citations
        message_out = service.insert_character_message(
            self.storage,
            preparation.session,
            content=content,
            citations=citations,
            faithfulness=report,
            latency_ms=latency_ms,
            provider=preparation.provider,
        )
        service.update_memory(
            self.storage,
            preparation.session,
            user_text=message,
            reply_text=content,
            character_name=preparation.character_name,
        )

        yield ("citations", {"citations": [citation.model_dump() for citation in citations]})
        yield ("faithfulness", {"faithfulness": report.model_dump(mode="json")})
        yield ("message", {"message": message_out.model_dump(mode="json")})

    async def chat(
        self,
        session_id: str,
        message: str,
        *,
        top_k: int | None = None,
        strict: bool = True,
    ) -> DialogueReply:
        """Non-streaming variant of :meth:`run_turn` (tests / batch evaluation)."""
        message_out: DialogueMessageOut | None = None
        report: FaithfulnessReport | None = None
        provider = self._provider_label()
        degraded = self._degraded()
        latency_ms = 0
        async for event, data in self.run_turn(session_id, message, top_k=top_k, strict=strict):
            if event == "faithfulness":
                report = FaithfulnessReport.model_validate(data["faithfulness"])
            elif event == "message":
                message_out = DialogueMessageOut.model_validate(data["message"])
                provider = str(data.get("provider") or message_out.provider or provider)
                latency_ms = int(data.get("latency_ms") or message_out.latency_ms)
        if message_out is None or report is None:  # pragma: no cover - generator contract
            raise LLMError("dialogue turn produced no message")
        return DialogueReply(
            session_id=session_id,
            message=message_out,
            citations=list(message_out.citations),
            faithfulness=report,
            provider=message_out.provider or provider,
            degraded=degraded,
            latency_ms=message_out.latency_ms or latency_ms,
        )


MIN_CITATION_RELEVANCE = 0.01


def citations_from_chunks(chunks: list[RetrievedChunk], *, limit: int = MAX_CITATIONS) -> list[Citation]:
    """Convert retrieved chunks to deduplicated API citations, best score first.

    Chunks that carry no lexical/semantic signal at all are dropped: a citation is a
    grounding claim, so a zero-score neighbour should not appear as one.
    """
    best: dict[tuple[str, str, str], dict[str, Any]] = {}
    for chunk in chunks:
        relevance = max(float(chunk.before_score), float(chunk.lexical_score))
        if relevance < MIN_CITATION_RELEVANCE:
            continue
        payload = chunk.as_citation()
        key = (
            str(payload["ref_type"]),
            str(payload["ref_id"]),
            str(payload["quote"])[:16],
        )
        previous = best.get(key)
        if previous is None or float(payload["score"]) > float(previous["score"]):
            best[key] = payload
    ordered = sorted(best.values(), key=lambda item: (-float(item["score"]), item["ref_type"], item["ref_id"]))
    return [Citation(**payload) for payload in ordered[:limit]]


__all__ = ["DialogueEngine", "TurnPreparation", "citations_from_chunks"]
