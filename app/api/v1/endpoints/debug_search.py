"""召回调试：只做向量检索，不调 LLM。

排查「为什么这条没被召回」时，最不该付的代价是每次试都跑一遍模型：
慢、花钱、而且答案对不对跟召回质量混在一起。

这个端点只回命中列表 + 余弦相似度（1 - 距离），调 top_k 前后对比一眼就能看出差别。
"""
from __future__ import annotations

import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.scope import collection_scope
# 用 embeddings_tencent：embeddings.py 依赖 openai SDK，本机没装（真正在用的是腾讯版）
from app.core.rag.embeddings_tencent import get_embedding_service
from app.core.rag.retrieval import EmbeddingDimensionError, get_retrieval_service
from app.db.session import get_async_db
from app.models import Document
from app.schemas import ResponseModel

router = APIRouter()


@router.get("/search", response_model=ResponseModel[dict])
async def debug_search(
    request: Request,
    q: str = Query(..., min_length=1, description="检索问题"),
    collection_id: Optional[int] = Query(None),
    doc_type: Optional[str] = Query(None),
    top_k: int = Query(10, ge=1, le=20),
    hybrid: bool = Query(True, description="混合检索（向量+关键词）；false 只看纯向量，用于对照"),
    rerank: Optional[bool] = Query(None, description="融合后是否 rerank（不传 = 用配置默认）"),
    mmr: Optional[bool] = Query(None, description="是否做 MMR 去冗余（不传 = 用配置默认，默认关闭）"),
    db: AsyncSession = Depends(get_async_db),
) -> Any:
    """只召回、不生成：返回每个命中块的相似度、命中来源与出处信息。

    `hybrid=false` 是刻意留的对照开关：排查「是不是关键词路把结果带偏了」时，
    两边的命中列表一比就清楚，不用改配置重启服务。
    """
    # 集合作用域：与问答一致，受限账号只能在自己被分配的集合里召回
    restrict, allowed = collection_scope(request)
    collection_ids = [collection_id] if collection_id else None
    if restrict:
        if not allowed:
            raise HTTPException(status_code=403, detail="当前账号未被分配任何知识库集合")
        if collection_ids:
            if collection_id not in allowed:
                raise HTTPException(status_code=403, detail="无权检索所选知识库集合")
        else:
            collection_ids = allowed

    started = time.perf_counter()
    try:
        vector = await get_embedding_service().embed_query(q)
        if hybrid:
            from app.core.rag.hybrid import hybrid_search
            fused = await hybrid_search(q, vector, collection_ids,
                                        [doc_type] if doc_type else None, top_k, db,
                                        rerank_enabled=rerank, mmr_enabled=mmr)
            hits = [(c, m.get("score") or 0.0) for c, m in fused]
            metas = {c.chunk_id: m for c, m in fused}
        else:
            hits = await get_retrieval_service().search_with_scores(
                vector,
                collection_ids=collection_ids,
                doc_types=[doc_type] if doc_type else None,
                top_k=top_k,
                db=db,
            )
            # 纯向量对照：分数按余弦相似度算，meta 里标明来源为 vector
            hits = [(c, round(max(0.0, 1.0 - dist), 4)) for c, dist in hits]
            metas = {c.chunk_id: {"score": sc, "via": "vector", "vector_sim": sc,
                                  "keyword_sim": None} for c, sc in hits}
    except EmbeddingDimensionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    doc_ids = {c.doc_id for c, _ in hits}
    titles: dict[int, str] = {}
    if doc_ids:
        rows = await db.execute(select(Document.doc_id, Document.title).where(Document.doc_id.in_(doc_ids)))
        titles = {r[0]: r[1] for r in rows.fetchall()}

    return ResponseModel(
        data={
            "question": q,
            "took_ms": round((time.perf_counter() - started) * 1000, 1),
            "top_k": top_k,
            "hybrid": hybrid,
            "rerank": rerank,
            "mmr": mmr,
            "hits": [
                {
                    "doc_id": chunk.doc_id,
                    "title": titles.get(chunk.doc_id, f"文档 {chunk.doc_id}"),
                    "collection_id": chunk.collection_id,
                    "chunk_index": chunk.chunk_index,
                    "score": round(float(score), 4),          # 展示分：向量相似度，或仅关键词命中时的 trigram 分
                    "via": (metas.get(chunk.chunk_id) or {}).get("via"),
                    "vector_sim": (metas.get(chunk.chunk_id) or {}).get("vector_sim"),
                    "keyword_sim": (metas.get(chunk.chunk_id) or {}).get("keyword_sim"),
                    "rrf_score": (metas.get(chunk.chunk_id) or {}).get("rrf_score"),
                    "rerank_score": (metas.get(chunk.chunk_id) or {}).get("rerank_score"),
                    "heading_path": (chunk.chunk_metadata or {}).get("heading_path"),
                    "chars": len(chunk.content or ""),
                    "preview": (chunk.content or "")[:160],
                }
                for chunk, score in hits
            ],
        },
        message=f"命中 {len(hits)} 条",
    )
