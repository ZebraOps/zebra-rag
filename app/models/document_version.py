"""文档版本快照。

为什么要有：SOP 是被反复修订的文档，改错一次就可能让值班人照着错的步骤操作。
之前只有「当前内容」，改了就覆盖，既不能回滚，也看不出「这条 SOP 什么时候、被谁改成这样」。

每次写入（创建/更新/恢复）存一份完整快照，而不是存 diff：
- 单篇 SOP 才几 KB，全量快照的存储成本可以忽略；
- diff 在「跨多字段、跨段落」的场景下重建容易出错，回滚时出错代价远高于存快照。
"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func, UniqueConstraint
from sqlalchemy import JSON

from app.db.session import Base


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("doc_id", "version", name="uq_doc_version"),)

    id = Column(Integer, primary_key=True)
    doc_id = Column(Integer, ForeignKey("documents.doc_id", ondelete="CASCADE"), index=True, nullable=False)
    version = Column(Integer, nullable=False)

    title = Column(String(200))
    content = Column(Text)
    doc_type = Column(String(20))
    status = Column(String(10))
    severity = Column(String(10))
    affected_systems = Column(JSON)
    tags = Column(JSON)
    collection_id = Column(Integer)

    # 这份快照是怎么来的：create / update / restore / process
    source = Column(String(20), default="update")
    # 改了什么（人读的一句话），例如「正文 1200→1500 字；集合 1→3」
    change_note = Column(Text)
    created_by = Column(String(100))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
