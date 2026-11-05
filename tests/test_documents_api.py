"""HTTP tests for /api/documents (create / list / read / update / delete)."""
import warnings

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import SADeprecationWarning

from app.models import Document

from factories import make_collection, make_document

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


async def test_duplicate_document_is_accepted_twice(client, db_session):
    """Documents the CURRENT behaviour: no de-duplication on ingest.

    Same title + content creates two independent rows with different ids
    (see report: "重复文档处理" gap).
    """
    first = await _create_document(client, title="相同标题", content="相同内容")
    second = await _create_document(client, title="相同标题", content="相同内容")

    assert first.json()["data"]["doc_id"] == 1
    assert second.json()["data"]["doc_id"] == 2
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 2


async def test_document_seeded_by_other_test_is_not_visible(client, db_session):
    """Sanity check that tables are truncated between tests."""
    assert await db_session.scalar(select(func.count(Document.doc_id))) == 0
    response = await client.get("/api/documents")
    assert response.json()["data"]["total"] == 0
