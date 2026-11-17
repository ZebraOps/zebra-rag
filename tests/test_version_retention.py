"""文档版本保留策略：只留最近 N 个快照。

为什么必须有裁剪：`document_versions` 存全量正文，一篇 3KB 的 SOP 改 200 次就是 600KB，
而且没人会翻第 200 版。留着只让备份变大、恢复变慢。
保留的是「最新 N 个」不是「最早 N 个」——回滚要找的是最近的状态。
"""
import pytest
from sqlalchemy import select

from app.models import DocumentVersion

from factories import make_collection, make_document

pytestmark = pytest.mark.anyio


async def test_snapshot_prunes_to_keep_setting(db_session, monkeypatch):
    from app.core.config import get_settings
    from app.core.rag import versions

    monkeypatch.setattr(get_settings(), "VERSION_KEEP", 3)

    coll = await make_collection(db_session, "kb-ver")
    doc = await make_document(db_session, title="版本裁剪", collection_id=coll.collection_id)

    for i in range(6):
        doc.content = f"第 {i} 版正文"
        await versions.snapshot(doc, db_session, source="update")

    rows = (await db_session.execute(
        select(DocumentVersion).where(DocumentVersion.doc_id == doc.doc_id)
        .order_by(DocumentVersion.version)
    )).scalars().all()

    assert len(rows) == 3, [r.version for r in rows]
    # 保留的必须是最新的三个（v4/v5/v6），而不是最早的三个
    assert [r.version for r in rows] == [4, 5, 6]
    assert rows[-1].content == "第 5 版正文"


async def test_keep_zero_disables_pruning(db_session, monkeypatch):
    from app.core.config import get_settings
    from app.core.rag import versions

    monkeypatch.setattr(get_settings(), "VERSION_KEEP", 0)

    coll = await make_collection(db_session, "kb-ver2")
    doc = await make_document(db_session, title="不裁剪", collection_id=coll.collection_id)

    for i in range(4):
        doc.content = f"v{i}"
        await versions.snapshot(doc, db_session, source="update")

    rows = (await db_session.execute(
        select(DocumentVersion).where(DocumentVersion.doc_id == doc.doc_id)
    )).scalars().all()
    assert len(rows) == 4
