"""HTTP tests for /api/collections (knowledge base CRUD)."""
import pytest
from sqlalchemy import func, select

from app.models import Collection

from factories import make_chunk, make_collection, make_document

pytestmark = pytest.mark.anyio


async def test_create_collection_applies_schema_defaults(client):
    response = await client.post(
        "/api/collections", json={"name": "kb-ops", "description": "运维知识库"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    data = body["data"]
    assert data["collection_id"] == 1
    assert data["name"] == "kb-ops"
    assert data["description"] == "运维知识库"
    assert data["embedding_model"] == "text-embedding-3-small"
    assert data["chunk_size"] == 500
    assert data["chunk_overlap"] == 50
    assert data["created_by"] == 42
    assert data["org_id"] is None


async def test_create_collection_with_custom_rag_settings(client, db_session):
    response = await client.post(
        "/api/collections",
        json={
            "name": "kb-dev",
            "embedding_model": "glm-5",
            "chunk_size": 200,
            "chunk_overlap": 20,
        },
    )

    assert response.status_code == 200
    stored = await db_session.scalar(select(Collection).where(Collection.name == "kb-dev"))
    assert (stored.chunk_size, stored.chunk_overlap) == (200, 20)
    assert stored.embedding_model == "glm-5"


async def test_create_collection_requires_name(client):
    response = await client.post("/api/collections", json={"description": "no name"})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "name"]


async def test_create_collection_rejects_overlong_name(client):
    response = await client.post("/api/collections", json={"name": "x" * 101})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "name"]


async def test_list_collections_reports_total(client, db_session):
    await make_collection(db_session, "kb-a")
    await make_collection(db_session, "kb-b")
    await make_collection(db_session, "kb-c")

    response = await client.get("/api/collections", params={"page": 1, "size": 2})

    body = response.json()
    assert body["data"]["total"] == 3
    assert len(body["data"]["records"]) == 2


async def test_list_collections_rejects_bad_size(client):
    response = await client.get("/api/collections", params={"size": 0})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "size"]


async def test_get_collection_detail(client, db_session):
    collection = await make_collection(db_session, "kb-ops")

    response = await client.get(f"/api/collections/{collection.collection_id}")

    assert response.status_code == 200
    assert response.json()["data"]["collection_id"] == collection.collection_id
    assert response.json()["data"]["name"] == "kb-ops"


async def test_get_unknown_collection_returns_real_404(client):
    """G11 已修：未知 id 返回真实 HTTP 404，信封结构不变。"""
    response = await client.get("/api/collections/424242")

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Collection not found", "data": None}


async def test_update_collection_persists_changes(client, db_session):
    collection = await make_collection(db_session, "kb-ops")

    response = await client.put(
        f"/api/collections/{collection.collection_id}",
        json={"chunk_size": 256, "description": "调整后"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["chunk_size"] == 256
    assert data["description"] == "调整后"
    assert data["chunk_overlap"] == 50  # untouched
    refreshed = await db_session.get(Collection, collection.collection_id)
    await db_session.refresh(refreshed)
    assert refreshed.chunk_size == 256


async def test_update_unknown_collection_returns_real_404(client):
    response = await client.put("/api/collections/424242", json={"chunk_size": 10})

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Collection not found", "data": None}


async def test_delete_collection_removes_row(client, db_session):
    collection = await make_collection(db_session, "kb-ops")

    response = await client.delete(f"/api/collections/{collection.collection_id}")
    after = await client.get(f"/api/collections/{collection.collection_id}")

    assert response.status_code == 200
    assert response.json()["message"] == "Collection deleted successfully"
    assert after.json()["code"] == 404
    assert await db_session.scalar(select(func.count(Collection.collection_id))) == 0


async def test_delete_unknown_collection_returns_real_404(client):
    response = await client.delete("/api/collections/424242")

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "Collection not found", "data": None}


async def test_delete_collection_silently_orphans_documents(client, db_session):
    """Documents the CURRENT behaviour.

    BUG (see report): deleting a non-empty knowledge base does not fail and
    does not cascade.  SQLAlchemy's default "nullify" behaviour blanks
    ``documents.collection_id`` while ``chunks.collection_id`` keeps pointing at
    the deleted collection, so the documents survive with no knowledge base and
    chunks keep a dangling collection id (collection filters stop matching).
    """
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(db_session, collection_id=collection.collection_id)
    chunk = await make_chunk(db_session, document, "redis timeout")
    collection_id = collection.collection_id

    response = await client.delete(f"/api/collections/{collection_id}")

    assert response.status_code == 200
    assert response.json()["message"] == "Collection deleted successfully"

    db_session.expire_all()
    await db_session.refresh(document)
    await db_session.refresh(chunk)
    assert await db_session.get(Collection, collection_id) is None
    assert document.collection_id is None  # silently orphaned
    assert chunk.collection_id == collection_id  # dangling reference
