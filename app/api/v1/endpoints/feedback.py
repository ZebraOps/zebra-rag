"""问答反馈：把「用户觉得答得对不对」变成可复用的评测资产。

为什么不做成一个简单的点赞表：评测集是这套 RAG 唯一的质量标尺，而手写用例覆盖不到
真实提问方式。用户点一次 👎，就产生一条「真实问题 + 系统当时的回答 + 当时引用的文档」，
这条记录本身就能变成一条评测用例（问题已知、期望文档已知）。

所以设计成两步：
1. POST /query/{query_id}/feedback —— 只落评分，轻量、可反复点；
2. GET  /query/feedback/cases  —— 把差评（含好评）转成 eval 用例 JSON，直接喂给 kb-eval.py。

刻意不做的事：不自动把 👎 写进评测集。差评可能是文档缺失、也可能是用户问错了，
自动入集会污染 Recall 指标；必须有人在导出时看一眼。
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_async_db
from app.models import Document, QueryHistory
from app.schemas.response import ResponseModel

router = APIRouter()


class FeedbackIn(BaseModel):
    # 1 = 有用，-1 = 不有用。不设中间值：三档评分用户分不清，也让统计变模糊。
    rating: int = Field(..., ge=-1, le=1)
    comment: Optional[str] = Field(None, max_length=500)


@router.post("/{query_id}/feedback", response_model=ResponseModel[dict])
async def submit_feedback(query_id: int, body: FeedbackIn, db: AsyncSession = Depends(get_async_db)):
    row = (await db.execute(select(QueryHistory).where(QueryHistory.query_id == query_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"问答记录 {query_id} 不存在")
    row.rating = body.rating
    row.feedback = body.comment
    await db.commit()
    return ResponseModel(data={"query_id": query_id, "rating": body.rating})


@router.get("/feedback/cases", response_model=ResponseModel[List[dict]])
async def feedback_cases(
    rating: int = Query(-1, description="1=好评 -1=差评 0=全部"),
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_async_db),
):
    """把反馈记录导出成评测用例（直接可粘进 kb-eval 的用例集）。

    期望文档取「当时引用过的文档标题」——它是系统给出的答案依据，
    导出时由人来判断「这个依据对不对」，所以只给候选，不写成既定事实。
    """
    stmt = select(QueryHistory).where(QueryHistory.rating.is_not(None),
                                     func.coalesce(QueryHistory.is_test, False).is_(False))
    if rating in (1, -1):
        stmt = stmt.where(QueryHistory.rating == rating)
    stmt = stmt.order_by(desc(QueryHistory.query_id)).limit(limit)
    rows = (await db.execute(stmt)).scalars().all()

    out = []
    for r in rows:
        doc_ids = [d for d in (r.source_docs or []) if isinstance(d, int)]
        titles = []
        if doc_ids:
            docs = (await db.execute(select(Document).where(Document.doc_id.in_(doc_ids)))).scalars().all()
            by_id = {d.doc_id: d for d in docs}
            titles = [by_id[i].title for i in doc_ids if i in by_id and by_id[i].title]
        out.append({
            "query_id": r.query_id,
            "question": r.query_text,
            "answer": r.answer_text,
            "rating": r.rating,
            "comment": r.feedback,
            "expect_docs": titles,
            "tokens": {"prompt": r.prompt_tokens, "completion": r.completion_tokens},
            "asked_at": r.ctime.isoformat() if r.ctime else None,
        })
    return ResponseModel(data=out)


@router.get("/feedback/stats", response_model=ResponseModel[dict])
async def feedback_stats(db: AsyncSession = Depends(get_async_db)):
    """好评率 + 未评价数：判断「反馈」这件事本身有没有人用。"""
    all_rows = (await db.execute(select(QueryHistory.rating).where(
        func.coalesce(QueryHistory.is_test, False).is_(False)))).scalars().all()
    rated = [r for r in all_rows if r is not None]
    good = sum(1 for r in rated if r == 1)
    bad = sum(1 for r in rated if r == -1)
    tokens = (await db.execute(
        select(QueryHistory.total_tokens).where(QueryHistory.total_tokens.is_not(None),
                                                    func.coalesce(QueryHistory.is_test, False).is_(False))
    )).scalars().all()
    return ResponseModel(data={
        "total_queries": len(all_rows),
        "rated": len(rated),
        "up": good,
        "down": bad,
        "up_rate": round(good / len(rated), 3) if rated else None,
        "tokens_total": sum(tokens),
        "tokens_avg": round(sum(tokens) / len(tokens)) if tokens else None,
    })
