"""
文档管理API端点
"""
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_

from app.api.v1.responses import error_response
from app.db.session import get_async_db
from app.models import Collection, Document, DocumentVersion
from app.api.v1.scope import collection_scope, ensure_collection_allowed, ensure_any_allowed
from app.core.rag.pipeline import rag_pipeline
from app.core.rag import versions
import logging

logger = logging.getLogger(__name__)
from app.schemas import (
    ResponseModel,
    PageResponseModel,
    PageData,
    DocumentCreate,
    DocumentUpdate,
    DocumentResponse
)

router = APIRouter()


@router.post("", response_model=ResponseModel[DocumentResponse])
async def create_document(
    request: Request,
    data: DocumentCreate,
    db: AsyncSession = Depends(get_async_db)
):
    """创建文档"""
    # 集合级作用域：只能往自己被分配的集合里写；未指定集合时，受限账号一律不许建
    ensure_collection_allowed(request, data.collection_id)
    # 从请求状态中获取用户ID
    user_id = request.state.user_id

    # collection_id 是外键，但不做预校验就直接 insert：传错 id 会抛
    # IntegrityError（ForeignKeyViolationError），用户看到的是 500。
    # 引用目标不存在属于调用方错误，明确回 404。
    if data.collection_id is not None:
        if await db.get(Collection, data.collection_id) is None:
            return error_response(404, "Collection not found")

    # 文档级去重：同一集合内 title + content 完全相同 = 同一条文档。
    #
    # 之前只在「换 embedding 模型」时回 409，重复 POST 会老老实实建两条：
    # 两条文档各自切块、各自嵌入，检索时同一段内容出现两次，
    # 既浪费 token 又让「引用来源」看起来像两家在说同一件事。
    dup_q = select(Document.doc_id).where(
        Document.title == data.title,
        Document.content == data.content,
    )
    if data.collection_id is None:
        dup_q = dup_q.where(Document.collection_id.is_(None))
    else:
        dup_q = dup_q.where(Document.collection_id == data.collection_id)
    dup = (await db.execute(dup_q.limit(1))).scalar_one_or_none()
    if dup is not None:
        return error_response(
            409, f"同一集合内已存在内容完全相同的文档（doc_id={dup}）；如需修改请走更新接口")

    # 创建文档对象
    doc = Document(
        title=data.title,
        content=data.content,
        doc_type=data.doc_type,
        status=data.status,
        severity=data.severity,
        affected_systems=data.affected_systems,
        tags=data.tags,
        org_id=data.org_id,
        author_id=int(user_id) if user_id else None,
        collection_id=data.collection_id
    )

    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    # 初始版本快照：之后每次改动都能回滚到这里
    try:
        await versions.snapshot(doc, db, source="create",
                                 actor=request.state.user_name if hasattr(request.state, "user_name") else None)
    except Exception as exc:                      # noqa: BLE001
        logger.warning("文档 %s 初始快照失败（不影响创建）：%s", doc.doc_id, exc)

    # 入库之后立刻分块 + 嵌入。
    # 之前这个接口只把文档存进库，process_document 从来没有被任何 API 调用过，
    # 结果就是：文档"创建成功"、chunks 表永远是 0 行、检索永远返回空。
    if doc.collection_id:
        try:
            await rag_pipeline.process_document(doc, collection_id=doc.collection_id, db=db)
            # 不再把 status 改成 "processed"：那个值不在 schema 枚举里（draft|published|archived），
            # 前端要专门为它写兼容分支，而且它还会覆盖用户创建时选的状态（选 draft 也被改成 processed）。
            # 处理成功与否由「有没有 chunks」和 failed 状态表达，status 只表达业务状态。
        except Exception as exc:                          # noqa: BLE001
            from app.core.rag.errors import EmbeddingModelMismatch
            if isinstance(exc, EmbeddingModelMismatch):
                # 文档已经建了、但入不了库：留一条 failed 记录让用户看得见，
                # 同时把原因以 409 抛出去（吞掉的话页面只显示「创建成功」，实际搜不到）
                doc.status = "failed"
                await db.commit()
                raise
            logger.error("文档 %s 分块失败: %s", doc.doc_id, exc)
            doc.status = "failed"
        await db.commit()
        await db.refresh(doc)

    return ResponseModel(data=DocumentResponse.model_validate(doc))


@router.get("", response_model=PageResponseModel[DocumentResponse])
async def list_documents(
    request: Request,
    q: Optional[str] = Query(None, description="关键字：标题或正文包含"),
    doc_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    collection_id: Optional[int] = Query(None),
    org_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_db)
):
    """获取文档列表（支持过滤）"""
    # 构建过滤条件（统计与分页共用，避免把 select 对象当 FROM 塞进 count）
    conditions = []
    if q:
        # 关键字搜索：标题或正文包含即可。
        # 数据量大到几千条时应该换 pg_trgm + GIN 索引，现在 ILIKE 够用。
        kw = f"%{q.strip()}%"
        conditions.append(or_(Document.title.ilike(kw), Document.content.ilike(kw)))
    if doc_type:
        conditions.append(Document.doc_type == doc_type)
    if status:
        conditions.append(Document.status == status)
    if severity:
        conditions.append(Document.severity == severity)
    if collection_id:
        conditions.append(Document.collection_id == collection_id)
    if org_id:
        conditions.append(Document.org_id == org_id)

    # 集合级作用域：受限账号只能看到被分配集合里的文档，
    # 未归属任何集合（collection_id 为空）的文档对受限账号不可见。
    ensure_any_allowed(request)
    restrict, allowed = collection_scope(request)
    if restrict:
        if collection_id is not None and collection_id not in allowed:
            raise HTTPException(status_code=403, detail="无权访问该知识库集合（当前账号未被分配该集合）")
        if collection_id is None:
            conditions.append(Document.collection_id.in_(allowed))

    # 统计总数
    # 原写法 select(func.count()).select_from(query) 把 SELECT 当 FROM 用，
    # SQLAlchemy 发 SADeprecationWarning 且 2.1 会移除；直接以 Document 为 FROM。
    count_query = select(func.count(Document.doc_id)).where(*conditions)
    total = await db.scalar(count_query)

    # 分页
    query = (
        select(Document)
        .where(*conditions)
        .order_by(Document.ctime.desc())
        .offset((page - 1) * size)
        .limit(size)
    )

    result = await db.execute(query)
    documents = result.scalars().all()

    return PageResponseModel(
        data=PageData(
            total=total or 0,
            records=[DocumentResponse.model_validate(doc) for doc in documents]
        )
    )


@router.get("/{doc_id}", response_model=ResponseModel[DocumentResponse])
async def get_document(
    doc_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """获取文档详情"""
    # 集合级作用域：文档所属集合不在授权范围内一律 403
    #（先查文档再判，因为要先知道它属于哪个集合）
    query = select(Document).where(Document.doc_id == doc_id)
    result = await db.execute(query)
    doc = result.scalar_one_or_none()

    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    return ResponseModel(data=DocumentResponse.model_validate(doc))


@router.put("/{doc_id}", response_model=ResponseModel[DocumentResponse])
async def update_document(
    doc_id: int,
    data: DocumentUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """更新文档"""

    # 归档必须真的让它检索不到：RAG 的检索只看 chunks，不看 documents.status，
    # 集合级作用域：文档所属集合不在授权范围内一律 403
    #（先查文档再判，因为要先知道它属于哪个集合）
    query = select(Document).where(Document.doc_id == doc_id)
    result = await db.execute(query)
    doc = result.scalar_one_or_none()

    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    # 首次改动前先给「旧内容」补一份快照（backfill）：
    # 否则第一个版本存的是改动后的内容，旧内容从此消失 —— 版本历史等于没有起点。
    # 这批文档是功能上线前建的，没有历史版本，所以要在这里补。
    try:
        has_any = (await db.execute(
            select(DocumentVersion).where(DocumentVersion.doc_id == doc_id).limit(1)
        )).scalars().first()
        if not has_any:
            await versions.snapshot(doc, db, source="backfill",
                                     actor=request.state.user_name if hasattr(request.state, "user_name") else None)
    except Exception as exc:                      # noqa: BLE001
        logger.warning("文档 %s 补初始快照失败（不影响更新）：%s", doc_id, exc)

    # 更新字段
    update_data = data.model_dump(exclude_unset=True)

    # 归档必须真的让它检索不到：检索只看 chunks，不看 documents.status。
    # 所以归档 = 删掉它的切片（内容还在，恢复发布时可以重新 process）。
    if update_data.get("status") == "archived":
        from sqlalchemy import delete as sa_delete
        from app.models import Chunk
        await db.execute(sa_delete(Chunk).where(Chunk.doc_id == doc_id))

    # 正文是否真的变了（G14）。content 没变就完全不动块 —— 只改标题/标签的
    # PUT 不该白白重跑一遍 embedding。
    content_changed = (
        "content" in update_data and update_data["content"] != doc.content
    )

    # 改成另一个集合时同样要校验存在性，否则 commit 阶段抛 FK 错误变 500
    new_collection_id = update_data.get("collection_id")
    if new_collection_id is not None:
        if await db.get(Collection, new_collection_id) is None:
            return error_response(404, "Collection not found")
        # 把文档移进一个自己没权限的集合 = 越权写入（之后搜不到、也改不回来），必须拦
        ensure_collection_allowed(request, new_collection_id)

    # G17：换集合时 chunks.collection_id 必须跟着变。
    # 检索按 chunks.collection_id 过滤，只改 documents 会让这篇文档：旧集合里还能搜到、
    # 新集合里搜不到 —— 数据看着对、行为全错。
    collection_changed = (
        new_collection_id is not None and new_collection_id != doc.collection_id
    )

    for field, value in update_data.items():
        setattr(doc, field, value)

    # 版本号+1
    doc.version += 1

    await db.commit()
    await db.refresh(doc)

    # G14：content 变了必须重跑分块 + 嵌入。原来只改 documents.content，
    # chunks 表里还是改之前的旧正文，检索命中后拼进 LLM 上下文的是过期内容。
    # 复用 process_document 的幂等替换（先嵌入、再删旧块、再写新块）：
    # 嵌入失败时旧块原样保留，不会出现「改个正文把一篇文档的块删空」。
    if content_changed and doc.collection_id:
        try:
            await rag_pipeline.process_document(
                doc, collection_id=doc.collection_id, db=db
            )
        except Exception as exc:                          # noqa: BLE001
            # 模型不一致是「环境变了」，不是「这篇文档坏了」：必须原样抛给调用方（409），
            # 否则前端只看到「已保存」，而正文已经改了、向量还是旧的 —— 检索静默错。
            from app.core.rag.errors import EmbeddingModelMismatch
            if isinstance(exc, EmbeddingModelMismatch):
                await db.rollback()
                raise
            logger.error("文档 %s 内容变更后重新分块失败: %s", doc.doc_id, exc)
            # 兜住「旧块已删、新块没写进去」的中间态（例如 commit 阶段失败）：回滚后
            # 旧块继续可检索。rollback 会让本会话里所有对象过期，重新取一次再序列化，
            # 否则 model_validate 触发 async 懒加载报 MissingGreenlet。
            await db.rollback()
            fresh = await db.get(Document, doc_id)
            return ResponseModel(
                message="Document updated but re-indexing failed",
                data=DocumentResponse.model_validate(fresh) if fresh else None,
            )

    # 更新后存快照：记下「谁在什么时候把这条 SOP 改成什么样」
    try:
        await versions.snapshot(doc, db, source="update",
                                 actor=request.state.user_name if hasattr(request.state, "user_name") else None)
    except Exception as exc:                      # noqa: BLE001
        logger.warning("文档 %s 更新快照失败（不影响更新）：%s", doc.doc_id, exc)

    # 只改集合、正文没动：向量本身没变，不需要重跑 embedding，改归属即可
    if collection_changed and not content_changed:
        from sqlalchemy import update as sa_update
        from app.models import Chunk
        await db.execute(
            sa_update(Chunk).where(Chunk.doc_id == doc_id).values(collection_id=doc.collection_id)
        )
        await db.commit()

    return ResponseModel(data=DocumentResponse.model_validate(doc))


@router.delete("/{doc_id}", response_model=ResponseModel)
async def delete_document(
    doc_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db)
):
    """删除文档"""
    query = select(Document).where(Document.doc_id == doc_id)
    result = await db.execute(query)
    doc = result.scalar_one_or_none()

    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    await db.delete(doc)
    await db.commit()

    return ResponseModel(message="Document deleted successfully")


@router.post("/{doc_id}/process", response_model=ResponseModel[dict])
async def process_document(
    doc_id: int,
    request: Request,
    force: bool = Query(False, description="强制全量重嵌（换 embedding 模型后用）"),
    db: AsyncSession = Depends(get_async_db),
):
    """把文档重新切片并生成向量。发布时调用它，才是「发布即可检索」。

    两种模式：
    - 默认：**增量**——内容没变的块直接复用已有向量，只嵌变化的（改一节只付一次嵌入）。
    - `force=true`：先删该文档全部切片再整篇重嵌。换 embedding 模型后必须用它，
      否则增量逻辑会认为「内容没变」而跳过，向量仍是旧模型的。

    这里**不要**无条件删 chunk：早期版本在这一层删了再重建，等于每次 process 都全量重嵌，
    pipeline 里的增量复用一次都没生效过（日志里「复用 N」永远是 0）。
    """
    query = select(Document).where(Document.doc_id == doc_id)
    doc = (await db.execute(query)).scalar_one_or_none()
    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    from app.core.rag.pipeline import rag_pipeline

    try:
        chunks = await rag_pipeline.process_document(doc, doc.collection_id, db, force=force)
    except Exception as exc:
        # 模型不一致这类错误要保留原状态（文档本身没问题，是环境变了）
        from app.core.rag.errors import EmbeddingModelMismatch
        if not isinstance(exc, EmbeddingModelMismatch):
            doc.status = "draft"
            await db.commit()
            return error_response(502, f"切片入库失败：{exc}")
        raise

    # 不动 status：切片是否成功由返回的 chunks 数表达，status 只表达业务状态
    # （draft / published / archived / failed）。原来写 "processed" 会让前端拿到
    # schema 之外的值，列表页还得专门兜底。
    await db.commit()
    stats = getattr(rag_pipeline, "last_index_stats", {}) or {}
    detail = ""
    if stats:
        detail = f"（复用 {stats.get('reused', 0)}，新嵌入 {stats.get('embedded', 0)}，删除 {stats.get('removed', 0)}）"
    return ResponseModel(
        data={"doc_id": doc_id, "chunks": len(chunks), "force": force, **stats},
        message=f"已重建 {len(chunks)} 个切片{detail}",
    )

@router.get("/{doc_id}/versions", response_model=ResponseModel[list])
async def list_document_versions(
    doc_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """版本列表（不含正文，列表页不需要几百 KB 的正文）。"""
    doc = await db.get(Document, doc_id)
    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    rows = (await db.execute(
        select(DocumentVersion)
        .where(DocumentVersion.doc_id == doc_id)
        .order_by(DocumentVersion.version.desc())
    )).scalars().all()
    return ResponseModel(data=[
        {
            "version": v.version,
            "source": v.source,
            "change_note": v.change_note,
            "title": v.title,
            "status": v.status,
            "collection_id": v.collection_id,
            "chars": len(v.content or ""),
            "created_by": v.created_by,
            "created_at": v.created_at.isoformat() if v.created_at else None,
        }
        for v in rows
    ])


@router.get("/{doc_id}/versions/{version}", response_model=ResponseModel[dict])
async def get_document_version(
    doc_id: int,
    version: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """某个版本的完整内容（用于对比/查看历史）。"""
    doc = await db.get(Document, doc_id)
    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    row = (await db.execute(
        select(DocumentVersion).where(
            DocumentVersion.doc_id == doc_id, DocumentVersion.version == version
        )
    )).scalars().first()
    if not row:
        return error_response(404, f"版本 {version} 不存在")
    return ResponseModel(data={
        "version": row.version,
        "title": row.title,
        "content": row.content,
        "doc_type": row.doc_type,
        "status": row.status,
        "severity": row.severity,
        "tags": row.tags,
        "collection_id": row.collection_id,
        "source": row.source,
        "change_note": row.change_note,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    })


@router.post("/{doc_id}/versions/{version}/restore", response_model=ResponseModel[DocumentResponse])
async def restore_document_version(
    doc_id: int,
    version: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """回滚到某个版本：把快照写回文档，并重新切片，最后再存一份「恢复」快照。"""
    doc = await db.get(Document, doc_id)
    if not doc:
        return error_response(404, "Document not found")
    ensure_collection_allowed(request, doc.collection_id)

    row = (await db.execute(
        select(DocumentVersion).where(
            DocumentVersion.doc_id == doc_id, DocumentVersion.version == version
        )
    )).scalars().first()
    if not row:
        return error_response(404, f"版本 {version} 不存在")
    if row.collection_id is not None:
        ensure_collection_allowed(request, row.collection_id)

    for field in ("title", "content", "doc_type", "status", "severity",
                  "affected_systems", "tags", "collection_id"):
        setattr(doc, field, getattr(row, field))
    doc.version = (doc.version or 0) + 1
    await db.commit()
    await db.refresh(doc)

    if doc.collection_id:
        try:
            await rag_pipeline.process_document(doc, collection_id=doc.collection_id, db=db)
        except Exception as exc:                  # noqa: BLE001
            logger.error("回滚后重新切片失败: %s", exc)

    await versions.snapshot(doc, db, source="restore",
                             actor=request.state.user_name if hasattr(request.state, "user_name") else None)
    return ResponseModel(message=f"已回滚到 v{version}", data=DocumentResponse.model_validate(doc))
