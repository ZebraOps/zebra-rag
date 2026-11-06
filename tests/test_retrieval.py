"""Retrieval service tests against the real pgvector test database."""
from types import SimpleNamespace

import pytest

from app.core.rag.retrieval import EmbeddingDimensionError, RetrievalService

from factories import make_chunk, make_collection, make_document
from support import VECTOR_DIM, cosine_similarity, fake_vector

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


async def test_search_with_unmatched_doc_type_returns_nothing(corpus):
    """G5 已修：类型过滤没命中文档时必须返回空，而不是返回全库分块。

    原实现 ``if doc_ids: query = query.where(...)`` —— 没命中时把过滤条件整个丢掉，
    等于「按类型筛选」退化成「不筛选」，调用方拿到的是整个知识库的内容（跨库泄漏）。
    """
    service = RetrievalService()

    results = await service.search_similar_chunks(
        fake_vector("redis timeout"), doc_types=["guide"], db=corpus.session
    )

    assert results == []


async def test_search_by_document_orders_by_chunk_index(corpus):
    service = RetrievalService()

    chunks = await service.search_by_document(corpus.incident.doc_id, db=corpus.session)

    assert [chunk.content for chunk in chunks] == [REDIS, MYSQL]
    assert [chunk.chunk_index for chunk in chunks] == [0, 1]


async def test_search_by_document_returns_empty_for_unknown_document(corpus):
    service = RetrievalService()

    assert await service.search_by_document(999_999, db=corpus.session) == []


async def test_search_with_empty_query_vector_returns_nothing(corpus):
    """G10 已修：空向量不再拼成 ``[]::vector`` 让 pgvector 报错冒 500。

    检索不到东西属于「无命中」，返回空列表即可；调用方（query 接口）会带着
    空上下文继续回答，HTTP 状态码保持 200。
    """
    service = RetrievalService()

    assert await service.search_similar_chunks([], db=corpus.session) == []


@pytest.mark.parametrize("dim", [2, 1, VECTOR_DIM - 1, VECTOR_DIM + 1])
async def test_search_rejects_vector_with_wrong_dimension(corpus, dim):
    """G16 已修：维度不对的向量必须是业务错误，不能交给 pgvector 变 500。

    原实现只挡了空数组，``[0.1, 0.2]`` 会拼成 ``'[0.1,0.2]'::vector``，
    pgvector 抛 "expected 1536 dimensions, not 2"，异常冒到框架层就是 500。
    """
    service = RetrievalService()

    with pytest.raises(EmbeddingDimensionError) as excinfo:
        await service.search_similar_chunks([0.5] * dim, db=corpus.session)

    assert excinfo.value.expected == VECTOR_DIM
    assert excinfo.value.actual == dim
    assert f"期望 {VECTOR_DIM} 维" in str(excinfo.value)
    assert f"实际 {dim} 维" in str(excinfo.value)


async def test_search_accepts_exact_dimension_vector(corpus):
    """维度正确时照常检索（校验不能误伤正常向量）。"""
    results = await RetrievalService().search_similar_chunks(
        fake_vector("redis timeout"), db=corpus.session
    )

    assert len(results) == 3



async def test_search_suppresses_duplicate_chunks_of_same_document(corpus):
    """G12 已修：同一文档里内容完全相同的重复块只返回一条。

    历史数据里被重复 process_document 过的文档会留下成倍的相同块，
    检索时同一段文本会被当成多个「出处」占满名额。
    """
    await make_chunk(corpus.session, corpus.incident, REDIS, chunk_index=2)

    results = await RetrievalService().search_similar_chunks(
        fake_vector("redis timeout"), db=corpus.session
    )

    assert [chunk.content for chunk in results].count(REDIS) == 1
    assert len(results) == 3


async def test_search_keeps_same_text_from_different_documents(corpus):
    """不同文档的同文块是两个独立出处，不能合并掉。"""
    other = await make_document(
        corpus.session,
        title="另一篇 Redis 案例",
        doc_type="guide",
        collection_id=corpus.ops.collection_id,
    )
    await make_chunk(corpus.session, other, REDIS, chunk_index=0)

    results = await RetrievalService().search_similar_chunks(
        fake_vector("redis timeout"), db=corpus.session
    )

    assert [chunk.content for chunk in results].count(REDIS) == 2
    assert {chunk.doc_id for chunk in results if chunk.content == REDIS} == {
        corpus.incident.doc_id,
        other.doc_id,
    }
