"""质量看板 + 归档过滤 + 状态不被改写：三条「上线后才看得出来的事」。

这三个用例都对应真实踩过的坑：
1. 拒答率只在「有答案」时才记录 → 看板上永远 0，最该看的信号丢了；
2. 归档只在删 chunks 时生效 → 直接改 status 的路径（SQL/迁移）会漏；
3. process 结束后把 status 改成 "processed" → 覆盖用户选的状态，且是 schema 外的值。
"""
import pytest
from sqlalchemy import select

from app.models import Document, QueryHistory

from factories import make_chunk, make_collection, make_document
from support import fake_vector

pytestmark = pytest.mark.anyio


async def test_metrics_daily_counts_refused_and_skips_them_in_top_score(db_session):
    """拒答数要单独计，且不能污染 top1 均值（否则同一个问题被算两次）。"""
    from datetime import datetime, timedelta

    now = datetime.utcnow()
    db_session.add_all([
        QueryHistory(query_text="有答案的问题", answer_text="a", refused=False,
                     top_score=0.8, hit_count=3, latency_ms=1200, ctime=now),
        QueryHistory(query_text="拒答的问题", answer_text="没资料", refused=True,
                     top_score=0.2, hit_count=0, latency_ms=400, ctime=now),
    ])
    await db_session.commit()

    from app.api.v1.endpoints import metrics
    resp = await metrics.daily_metrics(days=2, db=db_session)
    rows = resp.data
    today = [r for r in rows if r["queries"] >= 2]
    assert today, rows
    row = today[0]
    assert row["queries"] == 2
    assert row["refused"] == 1
    assert row["refused_rate"] == 0.5
    # top1 只取「答了」的那条：0.8，而不是 (0.8+0.2)/2=0.5
    assert row["avg_top_score"] == 0.8
    _ = timedelta  # 保持导入语义清晰（时间窗由 days 参数控制）


async def test_archived_document_is_not_retrievable(db_session):
    """status=archived 的文档即使 chunks 还在，也不能被检索到。"""
    coll = await make_collection(db_session, "kb-archive")
    live = await make_document(db_session, title="活文档", collection_id=coll.collection_id)
    dead = await make_document(db_session, title="归档文档", collection_id=coll.collection_id)
    dead.status = "archived"
    await make_chunk(db_session, live, "zebraarchive 重启步骤", chunk_index=0)
    # 故意保留归档文档的切片：模拟「直接改 status 而没删 chunks」的路径
    await make_chunk(db_session, dead, "zebraarchive 重启步骤", chunk_index=0)
    await db_session.commit()

    from app.core.rag.hybrid import hybrid_search
    hits = await hybrid_search("zebraarchive 重启步骤", fake_vector("zebraarchive"),
                              None, None, 5, db_session, rerank_enabled=False, mmr_enabled=False)
    titles = {c.doc_id for c, _ in hits}
    assert live.doc_id in titles
    assert dead.doc_id not in titles


async def test_process_keeps_business_status(db_session, offline_rag):
    """建文档后跑一遍切片，status 必须还是用户选的值，不能被改成 processed。"""
    from app.core.rag.pipeline import rag_pipeline

    coll = await make_collection(db_session, "kb-status")
    doc = await make_document(db_session, title="状态验证", collection_id=coll.collection_id,
                              status="draft")
    await db_session.commit()

    await rag_pipeline.process_document(doc, collection_id=coll.collection_id, db=db_session)
    await db_session.commit()

    fresh = (await db_session.execute(select(Document).where(Document.doc_id == doc.doc_id))).scalar_one()
    assert fresh.status == "draft"
    assert fresh.status != "processed"


async def test_metrics_excludes_test_traffic(db_session):
    """自测流量不能进看板：否则跑一次冒烟就把拒答率推到 38%，第二天推给用户的是假告警。"""
    from datetime import datetime

    now = datetime.utcnow()
    db_session.add_all([
        QueryHistory(query_text="真实问题", answer_text="a", refused=False, is_test=False,
                     top_score=0.8, hit_count=2, latency_ms=1500, ctime=now),
        QueryHistory(query_text="zzz", answer_text="拒答", refused=True, is_test=True,
                     top_score=0.1, hit_count=0, latency_ms=300, ctime=now),
    ])
    await db_session.commit()

    from app.api.v1.endpoints import metrics
    rows = (await metrics.daily_metrics(days=2, db=db_session)).data
    today = [r for r in rows if r["day"] == now.strftime("%Y-%m-%d")]
    assert today, rows
    assert today[0]["queries"] == 1          # 只算那一条真实问题
    assert today[0]["refused"] == 0
