"""检索质量看板：按天汇总，用来回答「这个知识库到底答得好不好」。

三类信号，缺一不可：
1. **拒答率** —— 涨了说明语料覆盖不足，或者问题问法超出语料；
2. **top1 相似度均值** —— 掉说明「勉强召回」，答案质量会跟着掉但拒答率还没动（更早的预警）；
3. **端到端耗时** —— 涨了先看是不是 rerank/模型变慢，而不是先怀疑数据库。

为什么不接 Prometheus：这套栈在本机跑，指标量级是「每天几十次提问」，
按天聚合一次 SQL 就能出结论；引一个时序库只增加一个故障点。
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_async_db
from app.models import QueryHistory
from app.schemas.response import ResponseModel

router = APIRouter()


@router.get("/daily", response_model=ResponseModel[List[dict]])
async def daily_metrics(
    days: int = Query(14, ge=1, le=90),
    db: AsyncSession = Depends(get_async_db),
):
    """按天聚合：问答量 / 拒答率 / top1 均值 / 命中数均值 / 耗时 p50、p95 / token。"""
    sql = text("""
        SELECT to_char(date_trunc('day', ctime), 'YYYY-MM-DD') AS day,
               count(*) AS queries,
               count(*) FILTER (WHERE refused) AS refused,
               round(avg(top_score) FILTER (WHERE NOT refused)::numeric, 3) AS avg_top_score,
               round(avg(hit_count)::numeric, 1) AS avg_hits,
               percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50_ms,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms,
               coalesce(sum(total_tokens), 0) AS tokens,
               count(*) FILTER (WHERE rating = 1) AS up,
               count(*) FILTER (WHERE rating = -1) AS down
        FROM query_history
        WHERE ctime >= now() - make_interval(days => :days)
          AND coalesce(is_test, false) = false
        GROUP BY 1 ORDER BY 1 DESC
    """)
    rows = (await db.execute(sql, {"days": days})).mappings().all()

    out = []
    for r in rows:
        q = int(r["queries"] or 0)
        out.append({
            "day": r["day"],
            "queries": q,
            "refused": int(r["refused"] or 0),
            "refused_rate": round(int(r["refused"] or 0) / q, 3) if q else None,
            "avg_top_score": float(r["avg_top_score"]) if r["avg_top_score"] is not None else None,
            "avg_hits": float(r["avg_hits"]) if r["avg_hits"] is not None else None,
            "p50_ms": int(r["p50_ms"]) if r["p50_ms"] is not None else None,
            "p95_ms": int(r["p95_ms"]) if r["p95_ms"] is not None else None,
            "tokens": int(r["tokens"] or 0),
            "up": int(r["up"] or 0),
            "down": int(r["down"] or 0),
        })
    return ResponseModel(data=out)


@router.get("/summary", response_model=ResponseModel[dict])
async def summary_metrics(
    days: int = Query(7, ge=1, le=90),
    db: AsyncSession = Depends(get_async_db),
):
    """近 N 天 vs 前 N 天：只给一个数没法判断好坏，必须有基线。

    环比是这套看板真正的价值——「拒答率 18%」本身不带信息，
    「从 6% 涨到 18%」才说明出事了。
    """
    sql = text("""
        SELECT count(*) AS queries,
               count(*) FILTER (WHERE refused) AS refused,
               avg(top_score) FILTER (WHERE NOT refused) AS avg_top,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95
        FROM query_history
        WHERE ctime >= now() - make_interval(days => :from_d)
          AND ctime <  now() - make_interval(days => :to_d)
          AND coalesce(is_test, false) = false
    """)

    def _agg(row):
        if not row or not row["queries"]:
            return {"queries": 0, "refused_rate": None, "avg_top_score": None, "p95_ms": None}
        return {
            "queries": int(row["queries"]),
            "refused_rate": round(int(row["refused"] or 0) / int(row["queries"]), 3),
            "avg_top_score": round(float(row["avg_top"]), 3) if row["avg_top"] is not None else None,
            "p95_ms": int(row["p95"]) if row["p95"] is not None else None,
        }

    cur = _agg((await db.execute(sql, {"from_d": days, "to_d": 0})).mappings().first())
    prev = _agg((await db.execute(sql, {"from_d": days * 2, "to_d": days})).mappings().first())

    def _delta(a, b):
        return round(a - b, 3) if (a is not None and b is not None) else None

    total = (await db.execute(select(func.count()).select_from(QueryHistory))).scalar() or 0
    return ResponseModel(data={
        "window_days": days,
        "current": cur,
        "previous": prev,
        "delta": {
            "refused_rate": _delta(cur["refused_rate"], prev["refused_rate"]),
            "avg_top_score": _delta(cur["avg_top_score"], prev["avg_top_score"]),
            "p95_ms": (cur["p95_ms"] - prev["p95_ms"]) if (cur["p95_ms"] and prev["p95_ms"]) else None,
        },
        "total_rows": int(total),
    })
