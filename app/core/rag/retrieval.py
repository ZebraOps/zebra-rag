"""
向量检索服务
使用pgvector进行向量相似度搜索
"""
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text

from app.models import Chunk, Document
from app.core.config import get_settings


class EmbeddingDimensionError(ValueError):
    """查询向量维度与库里的 embedding 维度不一致

    属于调用方参数错误，不是服务端故障：检索入口抛这个异常，
    API 层转成 400 + ``{code,message,data}`` 信封，而不是让 pgvector
    的报错冒成 500。
    """

    def __init__(self, expected: int, actual: int):
        self.expected = expected
        self.actual = actual
        super().__init__(f"查询向量维度不一致：期望 {expected} 维，实际 {actual} 维")


class RetrievalService:
    """向量检索服务"""

    def __init__(self):
        settings = get_settings()
        self.top_k = settings.TOP_K
        # 维度以 chunks.embedding 的列定义（pgvector Vector(1536)）为准：
        # 不另设一份配置，避免「配置写了 1024、表还是 1536」这种双源漂移。
        self.embedding_dim = Chunk.__table__.c.embedding.type.dim

    async def search_similar_chunks(
        self,
        query_embedding: List[float],
        collection_ids: Optional[List[int]] = None,
        doc_types: Optional[List[str]] = None,
        top_k: int = None,
        db: AsyncSession = None,
    ) -> List[Chunk]:
        """向量相似度检索（只要 chunk，不含分数；要分数用 search_with_scores）。"""
        return await self._search(query_embedding, collection_ids, doc_types, top_k, db, with_scores=False)  # type: ignore[return-value]

    async def search_with_scores(
        self,
        query_embedding: List[float],
        collection_ids: Optional[List[int]] = None,
        doc_types: Optional[List[str]] = None,
        top_k: int = None,
        db: AsyncSession = None,
    ) -> List[tuple[Chunk, float]]:
        """同 search_similar_chunks，但把**余弦距离**一起返回。

        pgvector 的 `<=>` 是余弦距离（越小越像），相似度 = 1 - 距离。
        调试界面的「为什么这条没召回」和「分数长什么样」都要靠这个数；
        没有分数时只能凭感觉调 top_k。
        """
        hits = await self._search(query_embedding, collection_ids, doc_types, top_k, db, with_scores=True)
        return hits  # type: ignore[return-value]


    async def _search(
        self,
        query_embedding: List[float],
        collection_ids: Optional[List[int]],
        doc_types: Optional[List[str]],
        top_k: Optional[int],
        db: AsyncSession,
        with_scores: bool = False,
    ):
        if top_k is None:
            top_k = self.top_k
        if not query_embedding:
            return []
        if len(query_embedding) != self.embedding_dim:
            raise EmbeddingDimensionError(self.embedding_dim, len(query_embedding))

        vector_str = "[" + ",".join(str(v) for v in query_embedding) + "]"
        distance = text(f"embedding <=> '{vector_str}'::vector")
        # 不要给 text() 加 .label()：SQLAlchemy 2.0 对 TextClause 抛 NotImplementedError。
        # 多选一列原始表达式即可，结果行按位置取 row[1]。
        query = select(Chunk, distance) if with_scores else select(Chunk)

        # 归档文档不参与检索（与 hybrid 保持一致：两条检索路径的过滤条件必须一样，
        # 否则同一份语料在两路上得到不同结论）
        archived = select(Document.doc_id).where(Document.status == "archived")
        query = query.where(Chunk.doc_id.not_in(archived))
        if collection_ids:
            query = query.where(Chunk.collection_id.in_(collection_ids))
        if doc_types:
            doc_query = select(Document.doc_id).where(Document.doc_type.in_(doc_types))
            result = await db.execute(doc_query)
            doc_ids = [row[0] for row in result.fetchall()]
            if not doc_ids:
                return []
            query = query.where(Chunk.doc_id.in_(doc_ids))

        # 排序必须带确定性二次键：同分（同一份 SOP 的多个版本）时 PostgreSQL 返回顺序不稳定，
        # 同一个问题两次可能拿到不同排名，评测数字就会来回跳（实测同一个用例 MRR 在 1.0 / 0.938 之间漂）
        query = query.order_by(distance, Chunk.chunk_id).limit(top_k)
        result = await db.execute(query)
        rows = result.all()

        # 同一文档里的完全重复块只留最相似的一条（不同文档的同文块是两个出处，不合并）
        seen = set()
        out = []
        for row in rows:
            chunk, dist = (row[0], float(row[1])) if with_scores else (row[0], 0.0)
            key = (chunk.doc_id, chunk.content)
            if key in seen:
                continue
            seen.add(key)
            out.append((chunk, dist) if with_scores else chunk)
        return out


    async def search_by_document(
        self,
        doc_id: int,
        db: AsyncSession
    ) -> List[Chunk]:
        """
        查询文档的所有分块

        Args:
            doc_id: 文档ID
            db: 数据库会话

        Returns:
            分块列表
        """
        query = select(Chunk).where(Chunk.doc_id == doc_id).order_by(Chunk.chunk_index)
        result = await db.execute(query)
        return result.scalars().all()


# 全局检索服务实例（延迟初始化）
_retrieval_service: Optional[RetrievalService] = None


def get_retrieval_service() -> RetrievalService:
    """获取检索服务单例"""
    global _retrieval_service
    if _retrieval_service is None:
        _retrieval_service = RetrievalService()
    return _retrieval_service