"""
集合管理API端点
"""
import logging
from typing import Optional
from fastapi import BackgroundTasks, HTTPException, APIRouter, Depends, Request, Query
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
logger = logging.getLogger(__name__)

# 自动重切的安全上限：PUT 里不该藏一个可能跑半小时的重嵌入任务。
# 超过这个数就只改配置、回一条 skipped_reason，让调用方显式走 /rechunk。
RECHUNK_DOC_LIMIT = int(__import__("os").getenv("ZEBRA_RECHUNK_DOC_LIMIT", "200"))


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
    background: BackgroundTasks,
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
    # 分块参数变了就必须重切：collections.chunk_size 只存在表里，
    # 已经入库的块是按旧阈值切的。不重切的话，用户改完看不到任何变化，
    # 还会以为「分块大小调了、检索变准了」—— 这是典型的静默无效。
    rechunk_fields = {"chunk_size", "chunk_overlap", "embedding_model"}
    need_rechunk = any(
        f in update_data and update_data[f] != getattr(collection, f)
        for f in rechunk_fields
    )
    for field, value in update_data.items():
        setattr(collection, field, value)

    await db.commit()
    await db.refresh(collection)

    if need_rechunk:
        # 重切要逐篇重新嵌入（实测约 4 秒/篇），同步跑必然把请求拖到超时。
        # 这里改成后台任务立即返回「已排队」，调用方用 GET /collections 的文档数
        # 或 POST /rechunk 的返回确认收敛。
        background.add_task(_rechunk_in_background, collection.collection_id)
        logger.warning("集合 %s 分块参数变更，已排队重切", collection_id)
        resp = CollectionResponse.model_validate(collection)
        resp.rechunked = {"queued": True,
                          "hint": "重切在后台执行；用 POST /collections/{id}/rechunk 可查看进度结果"}
        return ResponseModel(data=resp)

    return ResponseModel(data=CollectionResponse.model_validate(collection))


async def _rechunk_in_background(collection_id: int) -> None:
    """后台重切：自己开一个 session，失败只记日志（不影响已经返回的 PUT）。"""
    from app.db.session import AsyncSessionLocal
    try:
        async with AsyncSessionLocal() as session:
            collection = (await session.execute(
                select(Collection).where(Collection.collection_id == collection_id)
            )).scalar_one_or_none()
            if collection is None:
                return
            stats = await _rechunk_collection(collection, session)
            logger.warning("集合 %s 后台重切完成：%s", collection_id, stats)
    except Exception as exc:                       # noqa: BLE001
        logger.error("集合 %s 后台重切失败：%s", collection_id, exc)


async def _rechunk_collection(collection: Collection, db: AsyncSession) -> dict:
    """按集合当前的 chunk_size / overlap / embedding_model 重切它的全部文档。

    只对文档数在 REHUNK_DOC_LIMIT 以内的集合自动执行：重切要重新嵌入，
    文档多了是一次上千次 API 调用，不该藏在一个 PUT 里默默跑半小时。
    超限时不动数据，并通过 stats 里的 skipped_reason 告诉调用方去走 /rechunk 端点。
    """
    from app.core.rag.pipeline import rag_pipeline

    total = await db.scalar(
        select(func.count(Document.doc_id)).where(
            Document.collection_id == collection.collection_id)
    ) or 0
    if total > RECHUNK_DOC_LIMIT:
        return {"documents": total, "rechunked": 0,
                "skipped_reason": f"文档数 {total} 超过自动重切上限 {RECHUNK_DOC_LIMIT}，"
                                  f"请调用 POST /collections/{collection.collection_id}/rechunk"}

    rows = (await db.execute(
        select(Document).where(Document.collection_id == collection.collection_id)
    )).scalars().all()
    ok = 0
    for doc in rows:
        try:
            await rag_pipeline.process_document(doc, collection.collection_id, db, force=True)
            ok += 1
        except Exception as exc:                       # noqa: BLE001
            logger.warning("重切文档 %s 失败：%s", doc.doc_id, exc)
    return {"documents": total, "rechunked": ok, "skipped_reason": ""}


@router.post("/{collection_id}/rechunk", response_model=ResponseModel)
async def rechunk_collection(
    collection_id: int,
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_async_db)
):
    """手动重切整个集合（改分块参数后文档太多、自动重切被跳过时用）"""
    ensure_collection_allowed(request, collection_id)
    collection = (await db.execute(
        select(Collection).where(Collection.collection_id == collection_id)
    )).scalar_one_or_none()
    if not collection:
        return error_response(404, "Collection not found")

    background.add_task(_rechunk_in_background, collection_id)
    return ResponseModel(data={"queued": True}, message="重切已排队，进度见服务日志")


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
