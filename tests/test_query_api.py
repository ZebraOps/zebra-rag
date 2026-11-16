"""HTTP tests for /api/query (RAG question answering), offline providers."""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import QueryHistory

from factories import make_chunk, make_collection, make_document
from support import FakeEmbeddingService, fake_vector

pytestmark = pytest.mark.anyio

REDIS = "redis timeout cluster failover"
MYSQL = "mysql slow query index tuning"
KAFKA = "kafka consumer lag rebalance"


@pytest.fixture
async def corpus(db_session):
    ops = await make_collection(db_session, "kb-ops")
    dev = await make_collection(db_session, "kb-dev")
    incident = await make_document(
        db_session, title="Redis 超时", doc_type="incident", collection_id=ops.collection_id
    )
    practice = await make_document(
        db_session,
        title="Kafka 积压",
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


async def test_query_returns_answer_sources_and_history(client, corpus, offline_rag):
    response = await client.post("/api/query", json={"question": "redis timeout"})

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    data = body["data"]

    prompt = offline_rag.llm.prompts[-1]
    assert prompt["question"] == "redis timeout"
    assert data["answer"] == f"FAKE_ANSWER[redis timeout]ctx_chars={len(prompt['context'])}"
    assert prompt["context"].startswith(f"[1] 《{corpus.incident.title}》")

    assert len(data["sources"]) == 3
    # 出处现在带文档标题（只有 doc_id 的「出处」得让人自己去库里查）
    # 2026-11 又加了 score / via / rerank_score / heading_path：断言关键字段即可，
    # 别把整个 dict 钉死 —— 每加一个诊断字段就要改一次测试。
    first = data["sources"][0]
    assert first["doc_id"] == corpus.incident.doc_id
    assert first["title"] == corpus.incident.title
    assert first["collection_id"] == corpus.incident.collection_id
    assert first["content"] == REDIS + "..."
    assert first["chunk_index"] == 0
    assert first["via"] in ("vector", "keyword", "both")
    assert isinstance(first["score"], float)
    assert data["sources"][1]["content"] == MYSQL + "..."
    assert data["sources"][2]["doc_id"] == corpus.practice.doc_id

    assert data["query_id"] == 1
    history = (await corpus.session.scalars(select(QueryHistory))).all()
    assert len(history) == 1
    assert history[0].query_text == "redis timeout"
    assert history[0].answer_text == data["answer"]
    assert history[0].user_id == 42
    assert history[0].source_docs == [
        corpus.incident.doc_id,
        corpus.incident.doc_id,
        corpus.practice.doc_id,
    ]


async def test_query_truncates_source_content_to_200_chars(client, db_session, offline_rag):
    collection = await make_collection(db_session, "kb-ops")
    long_text = "redis " + "z" * 400
    document = await make_document(db_session, collection_id=collection.collection_id)
    await make_chunk(db_session, document, long_text, chunk_index=0)

    response = await client.post("/api/query", json={"question": "redis"})

    source = response.json()["data"]["sources"][0]
    assert len(source["content"]) == 203
    assert source["content"] == long_text[:200] + "..."


async def test_query_with_no_matching_collection_returns_no_sources(
    client, corpus, offline_rag
):
    response = await client.post(
        "/api/query", json={"question": "redis timeout", "collection_ids": [999_999]}
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["sources"] == []
    # 2026-11 起：检索不到任何片段时直接拒答，不再把空上下文丢给模型
    assert data["refused"] is True
    assert "没有找到" in data["answer"] or "没有" in data["answer"]
    assert offline_rag.llm.prompts == []      # 一次模型调用都不该发生

    history = (await corpus.session.scalars(select(QueryHistory))).all()
    assert len(history) == 1
    assert history[0].source_docs == []


async def test_query_filters_results_by_collection(client, corpus, offline_rag):
    response = await client.post(
        "/api/query",
        json={"question": "kafka", "collection_ids": [corpus.dev.collection_id]},
    )

    assert response.status_code == 200
    sources = response.json()["data"]["sources"]
    assert [source["content"] for source in sources] == [KAFKA + "..."]
    assert sources[0]["doc_id"] == corpus.practice.doc_id


async def test_query_filters_results_by_doc_type(client, corpus, offline_rag):
    response = await client.post(
        "/api/query", json={"question": "redis", "doc_types": ["best_practice"]}
    )

    sources = response.json()["data"]["sources"]
    assert [source["doc_id"] for source in sources] == [corpus.practice.doc_id]


async def test_query_on_empty_knowledge_base_still_answers(client, offline_rag):
    """空知识库：接口仍然 200，但要明确拒答并说明原因（不再让模型硬编）。"""
    response = await client.post("/api/query", json={"question": "anything"})

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["sources"] == []
    assert data["refused"] is True
    assert "anything" in data["answer"]
    assert data["query_id"] == 1


async def test_query_top_k_limits_retrieval_and_sources(client, corpus, offline_rag):
    """G6 已修：top_k 必须一路传到检索，不能再永远按 settings.TOP_K=10 取。

    原实现 ``QueryRequest.top_k`` 校验（1..20）后就被丢掉，``RAGPipeline.query``
    既不接收也不转发，top_k=1 依旧返回 3 条来源、上下文里塞 3 篇文档。
    """
    response = await client.post(
        "/api/query", json={"question": "redis timeout", "top_k": 1}
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data["sources"]) == 1
    assert data["sources"][0]["content"] == REDIS + "..."
    # 只有 1 条进入 LLM 上下文
    ctx = offline_rag.llm.prompts[-1]["context"]
    assert ctx.startswith(f"[1] 《{corpus.incident.title}》")
    assert "[2]" not in ctx


async def test_query_top_k_two_keeps_two_sources(client, corpus, offline_rag):
    response = await client.post(
        "/api/query", json={"question": "redis timeout", "top_k": 2}
    )

    data = response.json()["data"]
    assert len(data["sources"]) == 2
    ctx = offline_rag.llm.prompts[-1]["context"]
    assert "[1]" in ctx and "[2]" in ctx and "[3]" not in ctx


async def test_query_rejects_empty_question(client):
    response = await client.post("/api/query", json={"question": ""})

    assert response.status_code == 422
    detail = response.json()["detail"][0]
    assert detail["loc"] == ["body", "question"]
    assert detail["type"] == "string_too_short"


async def test_query_rejects_missing_question(client):
    response = await client.post("/api/query", json={})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "question"]
    assert response.json()["detail"][0]["type"] == "missing"


@pytest.mark.parametrize("top_k", [0, 21, -1])
async def test_query_rejects_out_of_range_top_k(client, top_k):
    response = await client.post(
        "/api/query", json={"question": "redis", "top_k": top_k}
    )

    assert response.status_code == 422
    detail = response.json()["detail"][0]
    assert detail["loc"] == ["body", "top_k"]
    assert detail["type"] == "less_than_equal" or detail["type"] == "greater_than_equal"


async def test_query_rejects_wrong_payload_type(client):
    response = await client.post("/api/query", json={"question": 123})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "question"]


async def test_query_stores_one_history_row_per_request(client, corpus, offline_rag):
    await client.post("/api/query", json={"question": "first"})
    await client.post("/api/query", json={"question": "second"})

    history = (
        await corpus.session.scalars(select(QueryHistory).order_by(QueryHistory.query_id))
    ).all()
    assert [row.query_text for row in history] == ["first", "second"]
    assert [row.query_id for row in history] == [1, 2]


class _WrongDimensionEmbedding(FakeEmbeddingService):
    """只把 query 向量做坏：模拟外部客户端喂了 2 维向量。"""

    async def embed_query(self, query):
        return [0.1, 0.2]


async def test_query_with_wrong_embedding_dimension_returns_400(
    client, raw_client, corpus, monkeypatch
):
    """G16 已修：检索向量维度不对必须回 400 信封，不能 500。

    原实现只挡了空数组，2 维向量被拼进 ``::vector`` 后由 pgvector 报错，
    ``/api/query`` 直接 500（requests 调用方还得靠状态码猜是不是服务挂了）。
    """
    from app.core.rag import pipeline as pipeline_module

    monkeypatch.setattr(
        pipeline_module, "get_embedding_service", lambda: _WrongDimensionEmbedding()
    )
    payload = {"question": "redis timeout"}

    response = await client.post("/api/query", json=payload)

    assert response.status_code == 400
    assert response.json() == {
        "code": 400,
        "message": "查询向量维度不一致：期望 1536 维，实际 2 维",
        "data": None,
    }

    # 不重抛异常的客户端看到的同样不是 500
    raw = await raw_client.post("/api/query", json=payload)
    assert raw.status_code == 400
    assert raw.json()["code"] == 400
