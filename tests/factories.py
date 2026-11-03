"""ORM factories used to seed the test database."""
from typing import Optional

from app.models import Chunk, Collection, Document

from support import fake_vector


async def make_collection(session, name="kb-default", **kwargs) -> Collection:
    collection = Collection(
        name=name,
        description=kwargs.pop("description", f"{name} description"),
        embedding_model=kwargs.pop("embedding_model", "text-embedding-3-small"),
        chunk_size=kwargs.pop("chunk_size", 500),
        chunk_overlap=kwargs.pop("chunk_overlap", 50),
        org_id=kwargs.pop("org_id", 1),
        created_by=kwargs.pop("created_by", 42),
        **kwargs,
    )
    session.add(collection)
    await session.commit()
    await session.refresh(collection)
    return collection


async def make_document(
    session,
    *,
    title="Redis 连接超时",
    content="redis timeout cluster failover",
    doc_type="incident",
    status="published",
    collection_id: Optional[int] = None,
    **kwargs,
) -> Document:
    document = Document(
        title=title,
        content=content,
        doc_type=doc_type,
        status=status,
        severity=kwargs.pop("severity", "P1"),
        affected_systems=kwargs.pop("affected_systems", ["redis"]),
        tags=kwargs.pop("tags", ["性能"]),
        org_id=kwargs.pop("org_id", 1),
        author_id=kwargs.pop("author_id", 42),
        collection_id=collection_id,
        **kwargs,
    )
    session.add(document)
    await session.commit()
    await session.refresh(document)
    return document


async def make_chunk(
    session,
    document: Document,
    text: str,
    *,
    chunk_index: int = 0,
    collection_id: Optional[int] = None,
    embedding=None,
    metadata=None,
) -> Chunk:
    chunk = Chunk(
        doc_id=document.doc_id,
        collection_id=document.collection_id if collection_id is None else collection_id,
        content=text,
        chunk_index=chunk_index,
        embedding=fake_vector(text) if embedding is None else embedding,
        chunk_metadata=metadata if metadata is not None else {"doc_id": document.doc_id},
    )
    session.add(chunk)
    await session.commit()
    await session.refresh(chunk)
    return chunk
