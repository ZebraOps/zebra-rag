"""
集合管理API端点
"""
from typing import Optional
from fastapi import HTTPException, APIRouter, Depends, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete

from app.api.v1.responses import error_response
from app.api.v1.scope import collection_scope, ensure_collection_allowed, ensure_any_allowed
from app.db.session import get_async_db
from app.models import Chunk, Collection, Document
from app.schemas import (
    ResponseModel,
    PageResponseModel,
    PageData,
    CollectionCreate,
    CollectionUpdate,
    CollectionResponse
)

router = APIRouter()


@router.post("", response_model=ResponseModel[CollectionResponse])
async def create_collection(
    request: Request,
    data: CollectionCreate,
    db: AsyncSession = Depends(get_async_db)
):
    """创建知识集合"""
    # 只能由不限集合的账号新建：否则建出来的集合不在任何授权里，创建者自己也看不见
    restrict, _ = collection_scope(request)
    if restrict:
        raise HTTPException(status_code=403, detail="无权新建知识库集合（该账号仅被分配到部分集合）")
    user_id = request.state.user_id

    collection = Collection(
        name=data.name,
        description=data.description,
        embedding_model=data.embedding_model,
        chunk_size=data.chunk_size,
        chunk_overlap=data.chunk_overlap,
        created_by=int(user_id) if user_id else None
    )

    db.add(collection)
    await db.commit()
    await db.refresh(collection)

    return ResponseModel(data=CollectionResponse.model_validate(collection))


@router.get("", response_model=PageResponseModel[CollectionResponse])
async def list_collections(
    request: Request,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_db)
):
    """获取集合列表"""
    # 集合级作用域：受限账号只看得到被分配的集合；一个都没有则直接 403（不是回空列表）
    ensure_any_allowed(request)
    restrict, allowed = collection_scope(request)

    conditions = []
    if restrict:
        conditions.append(Collection.collection_id.in_(allowed))

    count_query = select(func.count(Collection.collection_id)).where(*conditions)
    total = await db.scalar(count_query)

    query = (
        select(Collection)
        .where(*conditions)
        .order_by(Collection.ctime.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    result = await db.execute(query)
    collections = result.scalars().all()

    return PageResponseModel(
        data=PageData(
            total=total or 0,
            records=[CollectionResponse.model_validate(col) for col in collections]
        )
    )


@router.get("/{collection_id}", response_model=ResponseModel[CollectionResponse])
async def get_collection(
    collection_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """获取集合详情"""
    # 集合级作用域：不属于自己的集合一律 403
    ensure_collection_allowed(request, collection_id)
    query = select(Collection).where(Collection.collection_id == collection_id)
    result = await db.execute(query)
    collection = result.scalar_one_or_none()

    if not collection:
        return error_response(404, "Collection not found")

    return ResponseModel(data=CollectionResponse.model_validate(collection))


@router.put("/{collection_id}", response_model=ResponseModel[CollectionResponse])
async def update_collection(
    collection_id: int,
    data: CollectionUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """更新集合配置"""
    # 集合级作用域：不属于自己的集合一律 403
    ensure_collection_allowed(request, collection_id)
    query = select(Collection).where(Collection.collection_id == collection_id)
    result = await db.execute(query)
    collection = result.scalar_one_or_none()

    if not collection:
        return error_response(404, "Collection not found")

    # 更新字段
    update_data = data.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(collection, field, value)

    await db.commit()
    await db.refresh(collection)

    return ResponseModel(data=CollectionResponse.model_validate(collection))


@router.delete("/{collection_id}", response_model=ResponseModel)
async def delete_collection(
    collection_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """删除集合（级联删除其下的文档与分块）

    原来直接 ``db.delete(collection)``：``Collection.documents`` 关系的默认级联
    是「把外键置空」，而 ``chunks.collection_id`` 根本不是外键 —— 结果文档变成
    没有知识库的孤儿，块还指着一个已经不存在的 ID，按集合过滤永远匹配不上。
    这里在同一个事务里先清块、再清文档、最后删集合，并回传删除统计。
    """
    # 集合级作用域：不属于自己的集合一律 403
    ensure_collection_allowed(request, collection_id)
    query = select(Collection).where(Collection.collection_id == collection_id)
    result = await db.execute(query)
    collection = result.scalar_one_or_none()

    if not collection:
        return error_response(404, "Collection not found")

    # 1. 先删块：按 collection_id 命中（正常数据），再按 doc_id 兜底
    #    （历史数据里块和文档的 collection_id 可能已经不一致）
    chunk_result = await db.execute(
        delete(Chunk).where(Chunk.collection_id == collection_id)
    )
    deleted_chunks = chunk_result.rowcount or 0

    doc_ids = select(Document.doc_id).where(Document.collection_id == collection_id)
    orphan_result = await db.execute(
        delete(Chunk).where(Chunk.doc_id.in_(doc_ids))
    )
    deleted_chunks += orphan_result.rowcount or 0

    # 2. 删文档（Document.chunks 声明了 delete-orphan，这里已无块可级联）
    doc_result = await db.execute(
        delete(Document).where(Document.collection_id == collection_id)
    )
    deleted_documents = doc_result.rowcount or 0

    # 3. 最后删集合
    await db.delete(collection)
    await db.commit()

    return ResponseModel(
        message="Collection deleted successfully",
        data={
            "deleted_documents": deleted_documents,
            "deleted_chunks": deleted_chunks,
        },
    )
