"""RAG layer tests — everything here runs fully offline (hash embeddings).

Covered:
* deterministic fixed-dimension hash embeddings + provider status;
* chunk construction / persistence / content-hash rebuild;
* Chinese bigram hybrid retrieval hitting the relevant chunk;
* optional rerank fallback returning before/after scores;
* faithfulness report shape and off-character detection.
"""

from __future__ import annotations

import math

from storycast.dialogue import mock as _dialogue_mock  # noqa: F401  (registers mock fixtures)
from storycast.dialogue.faithfulness import audit_reply
from storycast.llm.registry import get_provider
from storycast.rag.embed import embed_texts, embedding_provider_status, reset_embedding_state
from storycast.rag.rerank import rerank_candidates
from storycast.rag.store import RetrievedChunk, ensure_book_index, has_evidence, retrieve


def _seed_book_and_character(storage):
    """Create a small autumn story with one speaking character."""
    book = storage.insert(
        "books",
        {
            "course_id": "cr_dialogue_test",
            "title": "秋天的颜色",
            "synopsis": "小兔子在秋天里寻找颜色，最后和兔妈妈一起分享金叶子。",
            "page_count": 4,
            "style": "温暖水彩",
        },
    )
    character = storage.insert(
        "characters",
        {
            "book_id": book["id"],
            "name": "小兔子",
            "role": "主角",
            "species": "兔子",
            "gender": "女",
            "age": "5 岁",
            "appearance": "米白色绒毛，长耳朵，红色围巾",
            "personality": "好奇、有点急性子",
            "catchphrase": "哇，好漂亮呀！",
            "motivation": "找到秋天的颜色",
            "relations": [{"name": "兔妈妈", "relation": "妈妈"}],
            "color_palette": ["#F5E6D3", "#E8A87C"],
        },
    )
    storage.insert(
        "pages",
        {
            "book_id": book["id"],
            "index_no": 1,
            "title": "秋天的第一片叶子",
            "text": "小兔子跳进树林，捡起一片红红的枫叶。",
            "character_names": ["小兔子"],
        },
    )
    storage.insert(
        "pages",
        {
            "book_id": book["id"],
            "index_no": 2,
            "title": "兔妈妈的口袋",
            "text": "兔妈妈笑眯眯地把金叶子放进小兔子的口袋。",
            "character_names": ["小兔子", "兔妈妈"],
        },
    )
    return book, character


# ---------------------------------------------------------------------------
# embeddings
# ---------------------------------------------------------------------------


async def test_hash_embedding_is_deterministic_and_fixed_dim(settings):
    reset_embedding_state()
    texts = ["小兔子捡起红红的枫叶", "小兔子捡起红红的枫叶"]
    vectors = await embed_texts(texts, settings=settings)
    assert len(vectors) == 2
    assert all(len(vector) == settings.embedding_dim for vector in vectors)
    assert vectors[0] == vectors[1]

    other = (await embed_texts(["兔妈妈把金叶子放进口袋"], settings=settings))[0]
    assert len(other) == settings.embedding_dim
    assert other != vectors[0]

    norm = math.sqrt(sum(value * value for value in vectors[0]))
    assert abs(norm - 1.0) < 1e-4

    empty = (await embed_texts([""], settings=settings))[0]
    assert len(empty) == settings.embedding_dim
    assert any(value != 0.0 for value in empty)


async def test_hash_embedding_matches_across_calls(settings):
    first = await embed_texts(["同一个句子"], settings=settings)
    second = await embed_texts(["同一个句子"], settings=settings)
    assert first == second


def test_embedding_provider_status_reports_offline_hash(settings):
    status = embedding_provider_status(settings)
    assert {"name", "model", "mode", "degraded", "reason"} <= set(status)
    assert status["mode"] == "mock"
    assert status["name"] == "hash"
    assert status["degraded"] is False


# ---------------------------------------------------------------------------
# chunk index
# ---------------------------------------------------------------------------


async def test_ensure_index_writes_chunks_and_rebuilds_on_content_change(settings, storage):
    book, character = _seed_book_and_character(storage)
    first = await ensure_book_index(storage, book["id"], character["id"], settings=settings)
    assert first["rebuilt"] is True
    assert first["chunks"] > 0

    rows = storage.find("chunks", {"book_id": book["id"]})
    data_rows = [row for row in rows if row["ref_type"] != "index"]
    assert len(data_rows) == first["chunks"]
    kinds = {row["meta_json"].get("kind") for row in rows}
    assert {"profile", "personality", "motivation", "relations", "plot"} <= kinds
    assert all(len(row["embedding_json"]) == settings.embedding_dim for row in data_rows)
    assert all(row["meta_json"].get("character_id") == character["id"] for row in rows)

    again = await ensure_book_index(storage, book["id"], character["id"], settings=settings)
    assert again["rebuilt"] is False
    assert again["chunks"] == first["chunks"]

    page = storage.find_one("pages", {"book_id": book["id"], "index_no": 1})
    storage.update("pages", page["id"], {"text": "小兔子在树林里发现了一颗闪闪发光的星星。"})
    rebuilt = await ensure_book_index(storage, book["id"], character["id"], settings=settings)
    assert rebuilt["rebuilt"] is True
    all_text = "".join(row["text"] for row in storage.find("chunks", {"book_id": book["id"]}))
    assert "闪闪发光的星星" in all_text


def test_build_chunk_specs_is_pure_and_stable(storage):
    from storycast.rag.chunker import build_chunk_specs

    book, character = _seed_book_and_character(storage)
    first = build_chunk_specs(storage, book["id"], character["id"])
    second = build_chunk_specs(storage, book["id"], character["id"])
    assert first.fingerprint == second.fingerprint
    assert [spec.text for spec in first.specs] == [spec.text for spec in second.specs]
    namespaces = {spec.namespace for spec in first.specs}
    assert any(namespace.endswith(":plot") for namespace in namespaces)
    assert all(namespace.startswith(f"dialogue:{book['id']}:{character['id']}:") for namespace in namespaces)


# ---------------------------------------------------------------------------
# hybrid retrieval
# ---------------------------------------------------------------------------


async def test_chinese_retrieval_hits_relevant_chunk(settings, storage):
    book, character = _seed_book_and_character(storage)
    await ensure_book_index(storage, book["id"], character["id"], settings=settings)

    results = await retrieve(
        storage,
        "小兔子捡到了什么颜色的叶子？",
        book_id=book["id"],
        character_id=character["id"],
        settings=settings,
    )
    assert results, "retrieval returned nothing for an in-story question"
    assert any("枫叶" in chunk.text for chunk in results[:3])
    assert any(chunk.ref_type == "page" for chunk in results)
    scores = [chunk.score for chunk in results]
    assert scores == sorted(scores, reverse=True)
    assert has_evidence(results) is True

    relations = await retrieve(
        storage,
        "兔妈妈是小兔子的谁？",
        book_id=book["id"],
        character_id=character["id"],
        settings=settings,
    )
    assert any("兔妈妈" in chunk.text for chunk in relations[:2])


async def test_unrelated_query_reports_no_evidence(settings, storage):
    book, character = _seed_book_and_character(storage)
    await ensure_book_index(storage, book["id"], character["id"], settings=settings)

    results = await retrieve(
        storage,
        "请解释一下量子纠缠的原理",
        book_id=book["id"],
        character_id=character["id"],
        settings=settings,
    )
    assert has_evidence(results) is False


async def test_retrieval_respects_top_k(settings, storage):
    book, character = _seed_book_and_character(storage)
    await ensure_book_index(storage, book["id"], character["id"], settings=settings)
    results = await retrieve(
        storage,
        "小兔子",
        book_id=book["id"],
        character_id=character["id"],
        top_k=2,
        settings=settings,
    )
    assert len(results) <= 2


# ---------------------------------------------------------------------------
# rerank
# ---------------------------------------------------------------------------


async def test_rerank_falls_back_to_lexical_and_keeps_before_scores(settings):
    chunks = [
        RetrievedChunk(
            chunk_id="chunk_a",
            namespace="dialogue:bk:ch:plot",
            ref_type="page",
            ref_id="pg_1",
            text="兔妈妈在门口喊小兔子回家吃饭。",
            score=0.9,
            before_score=0.9,
        ),
        RetrievedChunk(
            chunk_id="chunk_b",
            namespace="dialogue:bk:ch:plot",
            ref_type="page",
            ref_id="pg_2",
            text="小兔子在树林里捡起一片红红的枫叶。",
            score=0.8,
            before_score=0.8,
        ),
    ]
    items = await rerank_candidates("枫叶", chunks, settings=settings)
    assert len(items) == 2
    assert items[0].chunk.chunk_id == "chunk_b"
    assert items[0].before_score == 0.8
    assert 0.0 <= items[0].score <= 1.0
    assert items[0].score > items[1].score


# ---------------------------------------------------------------------------
# faithfulness
# ---------------------------------------------------------------------------


async def test_faithfulness_report_shape_and_off_character_detection(settings, storage):
    book, character = _seed_book_and_character(storage)
    await ensure_book_index(storage, book["id"], character["id"], settings=settings)
    retrieved = await retrieve(
        storage,
        "你最喜欢秋天的什么呀？",
        book_id=book["id"],
        character_id=character["id"],
        settings=settings,
    )
    provider = get_provider(settings)

    report = await audit_reply(
        reply="我最喜欢故事里那一片红红的枫叶！哇，好漂亮呀！",
        character=character,
        retrieved=retrieved,
        llm=provider,
        settings=settings,
    )
    assert 0.0 <= report.score <= 1.0
    assert report.verdict in {"faithful", "minor_drift", "off_character"}
    assert report.judge in {"rule", "rule+llm"}
    assert report.checks
    assert {check.name for check in report.checks} >= {"人设一致", "上下文依据", "无编造实体", "无状态矛盾"}
    assert report.score >= settings.dialogue_faithfulness_threshold

    drifted = await audit_reply(
        reply="我叫小明，我来自火星，我会施展魔法。",
        character=character,
        retrieved=retrieved,
        llm=provider,
        settings=settings,
    )
    assert drifted.score < report.score
    assert drifted.verdict in {"minor_drift", "off_character"}
    assert drifted.unsupported_claims
