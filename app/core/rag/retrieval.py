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
        db: AsyncSession = None
    ) -> List[Chunk]:
        """
        向量相似度检索

        Args:
            query_embedding: 查询向量
            collection_ids: 集合ID过滤（可选）
            doc_types: 文档类型过滤（可选）
            top_k: 返回数量
            db: 数据库会话

        Returns:
            相似分块列表
        """
        if top_k is None:
            top_k = self.top_k

        # 空查询向量直接返回空结果。原来会拼出 "[]"::vector 交给 pgvector，
        # 报 "vector must have at least 1 dimension" 冒成 500；
        # 检索不到东西不是服务端错误，调用方应当拿到空列表走「无命中」分支。
        if not query_embedding:
            return []

        # G16：非空但维度不对的向量以前原样拼进 SQL，pgvector 报
        # "expected 1536 dimensions, not 2"，异常一路冒到框架层变 500。
        # 维度不符是调用方给错了向量，抛业务异常由入口转成 400 信封。
        if len(query_embedding) != self.embedding_dim:
            raise EmbeddingDimensionError(self.embedding_dim, len(query_embedding))

        # 构建查询
        query = select(Chunk)

        # 添加过滤条件
        if collection_ids:
            query = query.where(Chunk.collection_id.in_(collection_ids))

        # 如果需要按文档类型过滤，需要先查询文档表
        if doc_types:
            doc_query = select(Document.doc_id).where(Document.doc_type.in_(doc_types))
            result = await db.execute(doc_query)
            doc_ids = [row[0] for row in result.fetchall()]
            # 没有匹配的文档类型时必须返回空结果。
            # 原写法 if doc_ids: 在没命中时把过滤条件整个丢掉，等于「按类型筛选」变成「不筛选」，
            # 用户问 A 类文档却拿到整个知识库的分块 —— 跨库泄漏。
            if not doc_ids:
                return []
            query = query.where(Chunk.doc_id.in_(doc_ids))

        # 向量相似度计算（pgvector）
        # 使用余弦相似度
        vector_str = "[" + ",".join(str(v) for v in query_embedding) + "]"

        # 按相似度排序并限制数量
        query = query.order_by(
            text(f"embedding <=> '{vector_str}'::vector")
        ).limit(top_k)

        result = await db.execute(query)
        chunks = result.scalars().all()

        # 重复抑制：同一文档里出现完全相同的文本，只保留最相似的那一条。
        # 历史上被重复入库过的文档会留下成倍的相同块，检索时同一段文本会
        # 当成多个「出处」塞进上下文、挤掉别的块。不同文档的同文块不合并 ——
        # 那是两个独立出处，合并会悄悄少掉一个来源。
        unique_chunks = []
        seen = set()
        for chunk in chunks:
            key = (chunk.doc_id, chunk.content)
            if key in seen:
                continue
            seen.add(key)
            unique_chunks.append(chunk)

        return unique_chunks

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