"""文档版本快照与回滚。

存全量快照而不是 diff：单篇 SOP 只有几 KB，存储成本可忽略；diff 在跨字段、跨段落
的场景下重建容易错，而回滚出错的代价远高于多存几份快照。
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import delete, desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Document, DocumentVersion

log = logging.getLogger(__name__)


def _diff_note(old: Optional[DocumentVersion], doc: Document) -> str:
    """人读的一句话：只说变了什么，不刷一遍全文。"""
    if old is None:
        return "初始版本"
    bits: list[str] = []
    if (old.title or "") != (doc.title or ""):
        bits.append(f"标题「{old.title}」→「{doc.title}」")
    old_len, new_len = len(old.content or ""), len(doc.content or "")
    if (old.content or "") != (doc.content or ""):
        bits.append(f"正文 {old_len}→{new_len} 字")
    if old.collection_id != doc.collection_id:
        bits.append(f"集合 {old.collection_id}→{doc.collection_id}")
    for field, label in (("doc_type", "类型"), ("status", "状态"),
                         ("severity", "级别"), ("tags", "标签")):
        if getattr(old, field) != getattr(doc, field):
            bits.append(f"{label} {getattr(old, field)}→{getattr(doc, field)}")
    return "；".join(bits) or "无字段变化"


async def snapshot(
    doc: Document,
    db: AsyncSession,
    source: str = "update",
    actor: Optional[str] = None,
) -> DocumentVersion:
    """给文档当前状态存一份快照，版本号 = max(version)+1。"""
    row = (await db.execute(
        select(DocumentVersion)
        .where(DocumentVersion.doc_id == doc.doc_id)
        .order_by(desc(DocumentVersion.version))
        .limit(1)
    )).scalars().first()

    v = DocumentVersion(
        doc_id=doc.doc_id,
        version=(row.version + 1) if row else 1,
        title=doc.title,
        content=doc.content,
        doc_type=doc.doc_type,
        status=doc.status,
        severity=doc.severity,
        affected_systems=doc.affected_systems,
        tags=doc.tags,
        collection_id=doc.collection_id,
        source=source,
        change_note=_diff_note(row, doc),
        created_by=actor or "system",
    )
    db.add(v)
    await db.commit()
    await db.refresh(v)
    log.info("文档 %s 快照 v%s（%s）：%s", doc.doc_id, v.version, source, v.change_note)

    await _prune(doc.doc_id, db, v.version)
    return v


async def _prune(doc_id: int, db: AsyncSession, latest: int) -> None:
    """只保留最近 N 个版本（配置 rag.version_keep，默认 20）。

    为什么必须裁：`document_versions` 存的是全量快照，长期高频改一篇长文档会让库无限长胖，
    而且没人会去翻第 200 版——留着只增加备份体积与恢复时间。
    裁的时候保留「最新 N 个」，不是「最早的 N 个」：回滚要找的是最近的状态。
    """
    from app.core.config import get_settings

    keep = int(getattr(get_settings(), "VERSION_KEEP", 20) or 0)
    if keep <= 0 or latest <= keep:
        return
    cutoff = latest - keep          # 保留 version > cutoff 的
    await db.execute(
        delete(DocumentVersion).where(
            DocumentVersion.doc_id == doc_id,
            DocumentVersion.version <= cutoff,
        )
    )
    await db.commit()
    log.info("文档 %s 版本裁剪：保留 v%s 起最近 %s 个", doc_id, cutoff + 1, keep)
