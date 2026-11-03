"""Retrieval service tests against the real pgvector test database."""
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DBAPIError

from app.core.rag.retrieval import RetrievalService

from factories import make_chunk, make_collection, make_document
from support import cosine_similarity, fake_vector

pytestmark = pytest.mark.anyio

REDIS = "redis timeout cluster failover"
MYSQL = "mysql slow query index tuning"
KAFKA = "kafka consumer lag rebalance"


@pytest.fixture
async def corpus(db_session):
    ops = await make_collection(db_session, "kb-ops")
    dev = await make_collection(db_session, "kb-dev")
    incident = await make_document(
        db_session,
        title="Redis 集群超时",
        doc_type="incident",
        collection_id=ops.collection_id,
    )
    practice = await make_document(
        db_session,
        title="Kafka 消费积压处理",
        doc_type="best_practice",
        collection_id=dev.collection_id,
    )
    chunk_a = await make_chunk(db_session, incident, REDIS, chunk_index=0)
    chunk_b = await make_chunk(db_session, incident, MYSQL, chunk_index=1)
    chunk_c = await make_chunk(db_session, practice, KAFKA, chunk_index=0)
    return SimpleNamespace(
        ops=ops,
        dev=dev,
        incident=incident,
        practice=practice,
        chunk_a=chunk_a,
        chunk_b=chunk_b,
        chunk_c=chunk_c,
        session=db_session,
    )


async def test_search_orders_chunks_by_cosine_similarity(corpus):
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"), db=corpus.session
    )

    assert len(results) == 3
    expected = sorted(
        [REDIS, MYSQL, KAFKA],
        key=lambda text: -cosine_similarity(fake_vector("redis timeout"), fake_vector(text)),
    )
    assert [chunk.content for chunk in results] == expected
    assert results[0].content == REDIS
    assert results[0].doc_id == corpus.incident.doc_id


async def test_search_filters_by_collection(corpus):
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"),
        collection_ids=[corpus.dev.collection_id],
        db=corpus.session,
    )

    assert [chunk.content for chunk in results] == [KAFKA]
    assert results[0].collection_id == corpus.dev.collection_id


async def test_search_returns_empty_list_for_collection_without_chunks(corpus):
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"), collection_ids=[999_999], db=corpus.session
    )

    assert results == []


async def test_search_respects_top_k(corpus):
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"), top_k=2, db=corpus.session
    )

    assert len(results) == 2
    assert results[0].content == REDIS


async def test_search_filters_by_doc_type(corpus):
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("kafka lag"), doc_types=["best_practice"], db=corpus.session
    )

    assert [chunk.content for chunk in results] == [KAFKA]
    assert results[0].doc_id == corpus.practice.doc_id


async def test_search_with_unmatched_doc_type_returns_every_chunk(corpus):
    """Documents the CURRENT behaviour.

    BUG (see report): when ``doc_types`` matches no document the filter is
    silently dropped (``if doc_ids:``), so the caller gets every chunk in the
    database instead of an empty result — a cross-collection data leak for
    filtered queries.
    """
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"), doc_types=["guide"], db=corpus.session
    )

    assert len(results) == 3
    assert {chunk.content for chunk in results} == {REDIS, MYSQL, KAFKA}


async def test_search_by_document_orders_by_chunk_index(corpus):
    service = RetrievalService()

    chunks = await service.search_by_document(corpus.incident.doc_id, db=corpus.session)

    assert [chunk.content for chunk in chunks] == [REDIS, MYSQL]
    assert [chunk.chunk_index for chunk in chunks] == [0, 1]


async def test_search_by_document_returns_empty_for_unknown_document(corpus):
    service = RetrievalService()

    assert await service.search_by_document(999_999, db=corpus.session) == []


async def test_search_with_empty_query_vector_raises_db_error(corpus):
    """An empty embedding is not validated anywhere; pgvector rejects it."""
    service = RetrievalService()

    with pytest.raises(DBAPIError) as exc_info:
        await service.search_similar_chunks([], db=corpus.session)

    assert "vector must have at least 1 dimension" in str(exc_info.value)
