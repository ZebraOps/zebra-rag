"""把 RAG 领域异常翻译成明确的 HTTP 响应。

为什么需要：`EmbeddingModelMismatch` 这类错误如果没人接，FastAPI 会返回 500 + 一段栈，
用户看到的是"服务器错误"，而真实情况是"你换了 embedding 模型但没重建"——两者该做的
动作完全不同。这里统一转成 409（冲突：当前状态与请求不兼容）+ 可操作的提示。
"""
from __future__ import annotations

import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.rag.errors import EmbeddingModelMismatch

logger = logging.getLogger(__name__)


async def embedding_model_mismatch_handler(request: Request, exc: EmbeddingModelMismatch):
    logger.warning("拒绝入库：%s %s — %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=409,
        content={
            "code": 409,
            "message": str(exc),
            "data": {
                "stored_models": exc.stored,
                "current_model": exc.current,
                "doc_id": exc.doc_id,
                "fix": "python deploy/scripts/rebuild-embeddings.py --apply",
            },
        },
    )
