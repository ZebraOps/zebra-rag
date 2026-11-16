"""
RAG查询API端点
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.responses import error_response
from app.db.session import get_async_db
from app.schemas import ResponseModel, QueryRequest, QueryResponse
from app.api.v1.feature_gate import require_rag_enabled
from app.api.v1.scope import collection_scope
from app.core.rag.pipeline import rag_pipeline
from app.core.rag.retrieval import EmbeddingDimensionError

router = APIRouter()


@router.post("", response_model=ResponseModel[QueryResponse])
async def rag_query(
    request: Request,
    data: QueryRequest,
    db: AsyncSession = Depends(get_async_db)
):
    """
    RAG问答端点

    实现步骤：
    1. 问题嵌入向量化
    2. 向量相似度检索
    3. 上下文组装
    4. LLM生成答案
    5. 保存查询历史
    """
    # 功能开关：关掉知识库后，问答入口直接 503（页面藏起来不等于关掉，MCP/curl 还会调）
    require_rag_enabled()

    # 集合级作用域：检索只能落在自己被分配的集合里。
    # 请求指定的 collection_ids 与授权取交集；交集为空就直接 403，
    # 不能静默返回空答案——那会让人以为「知识库里没有相关内容」。
    restrict, allowed = collection_scope(request)
    effective_collections = data.collection_ids
    if restrict:
        if not allowed:
            raise HTTPException(status_code=403, detail="当前账号未被分配任何知识库集合")
        if data.collection_ids:
            effective_collections = [c for c in data.collection_ids if c in allowed]
            if not effective_collections:
                raise HTTPException(status_code=403, detail="无权检索所选知识库集合")
        else:
            effective_collections = allowed

    # 获取用户ID
    user_id = request.state.user_id

    # 调用RAG管道
    # 检索向量维度不对（例如自建客户端直接传了个 2 维数组）属于调用方参数错误：
    # 以前 pgvector 的报错冒成 500，现在显式回 400 + 统一信封。
    try:
        result = await rag_pipeline.query(
            question=data.question,
            collection_ids=effective_collections,
            doc_types=data.doc_types,
            user_id=int(user_id) if user_id else None,
            top_k=data.top_k,
            min_score=data.min_score,
            hybrid=data.hybrid,
            rerank=data.rerank,
            db=db
        )
    except EmbeddingDimensionError as exc:
        return error_response(400, str(exc))

    return ResponseModel(
        data=QueryResponse(
            answer=result["answer"],
            sources=result["sources"],
            # 拒答要能被识别：前端显示成「没有相关资料」提示，MCP/小马也不该把它当答案转述
            refused=bool(result.get("refused")),
            best_score=result.get("best_score"),
            query_id=result["query_id"]
        )
    )
