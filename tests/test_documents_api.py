"""HTTP tests for /api/documents (create / list / read / update / delete)."""
import warnings

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SADeprecationWarning

from app.models import Chunk, Document

from factories import make_collection, make_document
from support import FakeEmbeddingService

pytestmark = pytest.mark.anyio


async def _create_document(client, **overrides):
    payload = {
        "title": "Redis 连接池耗尽",
        "content": "redis timeout cluster failover",
        "doc_type": "incident",
        "severity": "P1",
        "tags": ["redis", "超时"],
        "affected_systems": ["redis"],
    }
    payload.update(overrides)
    return await client.post("/api/documents", json=payload)


async def test_create_document_returns_persisted_row(client, db_session):
    response = await _create_document(client)

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    assert body["message"] == "Success"
    data = body["data"]
    assert data["doc_id"] == 1
    assert data["title"] == "Redis 连接池耗尽"
    assert data["content"] == "redis timeout cluster failover"
    assert data["doc_type"] == "incident"
    assert data["status"] == "draft"  # schema default
    assert data["severity"] == "P1"
    assert data["tags"] == ["redis", "超时"]
    assert data["affected_systems"] == ["redis"]
    assert data["author_id"] == 42  # X-User-Id header injected by the middleware
    assert data["version"] == 1
    assert data["collection_id"] is None

    stored = await db_session.scalar(select(Document).where(Document.doc_id == 1))
    assert stored.title == "Redis 连接池耗尽"
    assert stored.author_id == 42


async def test_create_document_without_user_header_stores_null_author(client):
    del client.headers["X-User-Id"]

    response = await _create_document(
        client, title="无作者文档", content="orphan", doc_type="guide"
    )

    assert response.status_code == 200
    assert response.json()["data"]["author_id"] is None


async def test_create_document_linked_to_collection(client, db_session):
    collection = await make_collection(db_session, "kb-ops")

    response = await _create_document(client, collection_id=collection.collection_id)

    assert response.status_code == 200
    assert response.json()["data"]["collection_id"] == collection.collection_id


async def test_create_document_validates_doc_type(client):
    response = await _create_document(client, doc_type="wiki")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail[0]["loc"] == ["body", "doc_type"]
    assert "string_pattern_mismatch" in detail[0]["type"]


async def test_create_document_validates_severity(client):
    response = await _create_document(client, severity="P9")

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "severity"]


async def test_create_document_requires_title_and_content(client):
    response = await client.post("/api/documents", json={"title": "only title"})

    assert response.status_code == 422
    missing = {tuple(item["loc"]) for item in response.json()["detail"]}
    assert ("body", "content") in missing
    assert ("body", "doc_type") in missing


async def test_create_document_with_unknown_collection_returns_404(
    client, raw_client, db_session
):
    """G7 已修：未知 collection_id 不再触发 FK IntegrityError（HTTP 500）。

    原来 POST /api/documents 直接把 data.collection_id 塞进 insert，
    documents_collection_id_fkey 违反后异常冒到框架层，客户端收到 500，
    还得自己去猜是「参数写错」还是「服务挂了」。
    """
    response = await _create_document(client, title="坏引用", collection_id=999_999)

    assert response.status_code == 404
    assert response.json() == {
        "code": 404,
        "message": "Collection not found",
        "data": None,
    }
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 0

    # 不重抛异常的客户端看到的状态码同样是 404，不能是 500
    raw = await _create_document(raw_client, title="坏引用", collection_id=999_999)
    assert raw.status_code == 404
    assert raw.json()["code"] == 404


async def test_update_document_with_unknown_collection_returns_404(client, db_session):
    """PUT 改挂集合时同样要校验，不能留一条 500 路径。"""
    created = (await _create_document(client)).json()["data"]

    response = await client.put(
        f"/api/documents/{created['doc_id']}", json={"collection_id": 999_999}
    )

    assert response.status_code == 404
    assert response.json()["message"] == "Collection not found"

    stored = await db_session.get(Document, created["doc_id"])
    await db_session.refresh(stored)
    assert stored.collection_id is None


async def test_get_document_by_id(client):
    created = (await _create_document(client)).json()["data"]

    response = await client.get(f"/api/documents/{created['doc_id']}")

    assert response.status_code == 200
    assert response.json()["data"] == created


async def test_get_missing_document_returns_real_404(client):
    """G11 已修：找不到必须是真实 HTTP 404，而不是 200 + body code:404。

    信封结构不变（code/message/data），只是状态码和 body.code 都是 404，
    这样网关、MCP 和前端的 4xx 分支才会正确触发。
    """
    response = await client.get("/api/documents/424242")

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Document not found", "data": None}


async def test_list_documents_filters_and_counts(client, db_session):
    await _create_document(client, title="A", doc_type="incident", status="published")
    await _create_document(client, title="B", doc_type="incident", status="draft")
    await _create_document(client, title="C", doc_type="sop", status="published")

    all_docs = await client.get("/api/documents")
    incidents = await client.get("/api/documents", params={"doc_type": "incident"})
    published = await client.get("/api/documents", params={"status": "published"})
    combined = await client.get(
        "/api/documents", params={"doc_type": "incident", "status": "published"}
    )

    assert all_docs.json()["data"]["total"] == 3
    assert [doc["title"] for doc in all_docs.json()["data"]["records"]] == ["C", "B", "A"]

    assert incidents.json()["data"]["total"] == 2
    assert {doc["title"] for doc in incidents.json()["data"]["records"]} == {"A", "B"}

    assert published.json()["data"]["total"] == 2
    assert {doc["title"] for doc in published.json()["data"]["records"]} == {"A", "C"}

    assert combined.json()["data"]["total"] == 1
    assert combined.json()["data"]["records"][0]["title"] == "A"


async def test_list_documents_filters_by_collection(client, db_session):
    collection = await make_collection(db_session, "kb-ops")
    await _create_document(client, title="in-kb", collection_id=collection.collection_id)
    await _create_document(client, title="no-kb")

    response = await client.get(
        "/api/documents", params={"collection_id": collection.collection_id}
    )

    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["records"][0]["title"] == "in-kb"


async def test_list_documents_paginates(client):
    for index in range(3):
        await _create_document(client, title=f"doc-{index}")

    page_one = await client.get("/api/documents", params={"page": 1, "size": 2})
    page_two = await client.get("/api/documents", params={"page": 2, "size": 2})

    assert len(page_one.json()["data"]["records"]) == 2
    assert len(page_two.json()["data"]["records"]) == 1
    assert page_one.json()["data"]["total"] == 3
    first_ids = {doc["doc_id"] for doc in page_one.json()["data"]["records"]}
    second_ids = {doc["doc_id"] for doc in page_two.json()["data"]["records"]}
    assert first_ids.isdisjoint(second_ids)


async def test_list_documents_raises_no_deprecation_warning(client):
    """G12 已修：统计不再用 ``select(func.count()).select_from(query)``。

    把 SELECT 当 FROM 用会触发 SADeprecationWarning（SQLAlchemy 2.1 移除），
    日志里每查一次列表就刷一条，掩盖真正的告警。
    """
    await _create_document(client, title="A")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        response = await client.get("/api/documents")

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 1
    sad_warnings = [
        item for item in caught if issubclass(item.category, SADeprecationWarning)
    ]
    assert sad_warnings == []


async def test_list_documents_rejects_invalid_pagination(client):
    bad_page = await client.get("/api/documents", params={"page": 0})
    bad_size = await client.get("/api/documents", params={"size": 101})

    assert bad_page.status_code == 422
    assert bad_page.json()["detail"][0]["loc"] == ["query", "page"]
    assert bad_size.status_code == 422
    assert bad_size.json()["detail"][0]["loc"] == ["query", "size"]


async def test_update_document_bumps_version(client):
    created = (await _create_document(client)).json()["data"]

    response = await client.put(
        f"/api/documents/{created['doc_id']}",
        json={"title": "Redis 连接池耗尽（已修复）", "status": "published"},
    )

    assert response.status_code == 200
    updated = response.json()["data"]
    assert updated["title"] == "Redis 连接池耗尽（已修复）"
    assert updated["status"] == "published"
    assert updated["version"] == 2
    assert updated["content"] == created["content"]  # untouched fields preserved
    assert updated["doc_id"] == created["doc_id"]


async def test_update_missing_document_returns_real_404(client):
    response = await client.put("/api/documents/424242", json={"title": "ghost"})

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Document not found", "data": None}


async def test_update_document_rejects_invalid_doc_type(client):
    created = (await _create_document(client)).json()["data"]

    response = await client.put(
        f"/api/documents/{created['doc_id']}", json={"doc_type": "nope"}
    )

    assert response.status_code == 422


async def test_delete_document_removes_row(client, db_session):
    created = (await _create_document(client)).json()["data"]

    response = await client.delete(f"/api/documents/{created['doc_id']}")
    after = await client.get(f"/api/documents/{created['doc_id']}")

    assert response.status_code == 200
    assert response.json() == {
        "code": 200,
        "message": "Document deleted successfully",
        "data": None,
    }
    assert after.json()["code"] == 404
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 0


async def test_delete_missing_document_returns_real_404(client):
    response = await client.delete("/api/documents/424242")

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Document not found", "data": None}


async def test_duplicate_document_is_rejected(client, db_session):
    """N9 已修：同集合内 title + content 完全相同 → 409，不再建第二条。

    以前是「老老实实建两条」：两条各自切块、各自嵌入，检索时同一段内容出现两次，
    既费 token 又让引用来源看起来像两家在说同一件事。
    """
    first = await _create_document(client, title="相同标题", content="相同内容")
    assert first.status_code == 200

    second = await _create_document(client, title="相同标题", content="相同内容")
    assert second.status_code == 409
    assert "已存在内容完全相同的文档" in second.json()["message"]
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 1


async def test_same_document_in_different_collection_is_allowed(client, db_session):
    """去重按集合隔离：不同知识库里放同一篇文档是合法的"""
    c1 = await client.post("/api/collections", json={"name": "集合A", "embedding_model": "m", "chunk_size": 500, "chunk_overlap": 50})
    c2 = await client.post("/api/collections", json={"name": "集合B", "embedding_model": "m", "chunk_size": 500, "chunk_overlap": 50})
    id1 = c1.json()["data"]["collection_id"]
    id2 = c2.json()["data"]["collection_id"]

    a = await _create_document(client, title="跨集合", content="同一段内容", collection_id=id1)
    b = await _create_document(client, title="跨集合", content="同一段内容", collection_id=id2)
    assert a.status_code == 200 and b.status_code == 200
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 2


async def test_document_seeded_by_other_test_is_not_visible(client, db_session):
    """Sanity check that tables are truncated between tests."""
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 0
    response = await client.get("/api/documents")
    assert response.json()["data"]["total"] == 0


async def _chunks_of(session, doc_id):
    return (
        await session.scalars(
            select(Chunk).where(Chunk.doc_id == doc_id).order_by(Chunk.chunk_index)
        )
    ).all()


async def test_update_content_rechunks_document(client, db_session, offline_rag):
    """G14 已修：PUT 改 content 要重跑分块，块必须跟着新正文变。

    原实现只写 documents.content，chunks 表里仍是旧文本：接口回「更新成功」，
    检索命中后拼给 LLM 的却是改之前的内容。
    """
    collection = await make_collection(db_session, "kb-ops", chunk_size=50, chunk_overlap=0)
    created = (
        await _create_document(
            client,
            content="redis timeout",
            collection_id=collection.collection_id,
        )
    ).json()["data"]
    assert [chunk.content for chunk in await _chunks_of(db_session, created["doc_id"])] == [
        "redis timeout"
    ]

    response = await client.put(
        f"/api/documents/{created['doc_id']}", json={"content": "kafka " + "b" * 90}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Success"
    assert body["data"]["content"] == "kafka " + "b" * 90
    # 集合 chunk_size=50 → 96 字符切两块；旧内容的块必须已经不在了
    chunks = await _chunks_of(db_session, created["doc_id"])
    assert [len(chunk.content) for chunk in chunks] == [50, 46]
    assert "".join(chunk.content for chunk in chunks) == "kafka " + "b" * 90
    assert all("redis" not in chunk.content for chunk in chunks)
    assert [chunk.chunk_index for chunk in chunks] == [0, 1]


async def test_update_without_content_change_keeps_chunks(client, db_session, offline_rag):
    """只改标题/状态的 PUT 不该动块（也不该白跑一遍 embedding）。"""
    collection = await make_collection(db_session, "kb-ops")
    created = (
        await _create_document(client, collection_id=collection.collection_id)
    ).json()["data"]
    before = [(chunk.chunk_id, chunk.content) for chunk in await _chunks_of(db_session, created["doc_id"])]
    assert before

    response = await client.put(
        f"/api/documents/{created['doc_id']}",
        json={"title": "新标题", "content": created["content"]},
    )

    assert response.status_code == 200
    after = [(chunk.chunk_id, chunk.content) for chunk in await _chunks_of(db_session, created["doc_id"])]
    assert after == before
    # 只有创建时那一次 embedding 调用
    assert len(offline_rag.embeddings.calls) == 1


async def test_update_content_to_empty_string_clears_chunks(client, db_session, offline_rag):
    """正文被清空时旧块必须一起清掉，否则已删内容还能被检索到。"""
    collection = await make_collection(db_session, "kb-ops")
    created = (
        await _create_document(client, collection_id=collection.collection_id)
    ).json()["data"]
    assert len(await _chunks_of(db_session, created["doc_id"])) == 1

    response = await client.put(
        f"/api/documents/{created['doc_id']}", json={"content": ""}
    )

    assert response.status_code == 200
    assert response.json()["data"]["content"] == ""
    assert await _chunks_of(db_session, created["doc_id"]) == []


async def test_update_content_keeps_old_chunks_when_embedding_fails(
    client, db_session, offline_rag, monkeypatch
):
    """嵌入失败时旧块必须原样保留：一次失败的重建不能把知识库清空。"""

    class _BrokenEmbedding(FakeEmbeddingService):
        async def embed_batch(self, texts, batch_size=None):
            raise RuntimeError("embedding service down")

    from app.core.rag import pipeline as pipeline_module

    collection = await make_collection(db_session, "kb-ops")
    created = (
        await _create_document(client, collection_id=collection.collection_id)
    ).json()["data"]
    before = [(chunk.chunk_id, chunk.content) for chunk in await _chunks_of(db_session, created["doc_id"])]
    assert before

    monkeypatch.setattr(
        pipeline_module, "get_embedding_service", lambda: _BrokenEmbedding()
    )
    response = await client.put(
        f"/api/documents/{created['doc_id']}", json={"content": "kafka consumer lag"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Document updated but re-indexing failed"
    assert body["data"]["content"] == "kafka consumer lag"
    # 旧块还在（内容过期但可检索），没有变成空表
    after = [(chunk.chunk_id, chunk.content) for chunk in await _chunks_of(db_session, created["doc_id"])]
    assert after == before
