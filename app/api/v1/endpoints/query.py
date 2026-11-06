"""
RAG查询API端点
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.responses import error_response
from app.db.session import get_async_db
from app.schemas import ResponseModel, QueryRequest, QueryResponse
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
    # 获取用户ID
    user_id = request.state.user_id

    # 调用RAG管道
    # 检索向量维度不对（例如自建客户端直接传了个 2 维数组）属于调用方参数错误：
    # 以前 pgvector 的报错冒成 500，现在显式回 400 + 统一信封。
    try:
        result = await rag_pipeline.query(
            question=data.question,
            collection_ids=data.collection_ids,
            doc_types=data.doc_types,
            user_id=int(user_id) if user_id else None,
            top_k=data.top_k,
            db=db
        )
    except EmbeddingDimensionError as exc:
        return error_response(400, str(exc))

    return ResponseModel(
        data=QueryResponse(
            answer=result["answer"],
            sources=result["sources"],
            query_id=result["query_id"]
        )
    )
