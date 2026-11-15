"""
RAG管道编排
整合嵌入、检索、LLM生成
"""
from typing import List, Optional
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Collection, Document, QueryHistory
from app.core.rag.embeddings_tencent import get_embedding_service
from app.core.rag.chunking import TextChunker, get_text_chunker
from app.core.rag.retrieval import get_retrieval_service
from app.core.rag.llm_client import get_llm_client
from app.core.config import get_settings


class RAGPipeline:
    """RAG管道"""

    async def process_document(
        self,
        document: Document,
        collection_id: int,
        db: AsyncSession
    ) -> List[Chunk]:
        """
        处理文档：分块 + 嵌入 + 存储

        Args:
            document: 文档对象
            collection_id: 集合ID
            db: 数据库会话

        Returns:
            分块列表
        """
        # 1. 文本分块
        # G13：集合上配的 chunk_size / chunk_overlap 必须参与入库分块。
        # 原来永远走 get_text_chunker()（全局 settings），collections 表里那两个
        # 字段存了等于没存 —— 两个集合配不同大小，产出的块完全一样。
        chunker = await self._get_chunker(collection_id or document.collection_id, db)
        chunks_data = chunker.chunk_text(
            document.content,
            metadata={"doc_id": document.doc_id, "title": document.title}
        )

        # 空内容 / 纯空白内容不产出任何块：既不能把 content=="" 的空块写进库，
        # 也没必要为 0 条文本白调一次 embedding 接口。内容被清空的文档，
        # 上一代的块同样要清掉，否则被删掉的正文还留在检索结果里。
        if not chunks_data:
            await db.execute(delete(Chunk).where(Chunk.doc_id == document.doc_id))
            await db.commit()
            return []

        # 2. 批量嵌入
        # 先嵌入再删除旧块：embedding 失败时抛异常回滚，不能出现「旧块删了、
        # 新块没写进去」——那等于一次失败的重新入库把知识库清空。
        texts = [chunk["content"] for chunk in chunks_data]
        embeddings = await get_embedding_service().embed_batch(texts)

        # 3. 幂等替换：先删这篇文档上一代的块，再插入新块。
        # 原来只追加，同一文档第一次入库后再跑一次块就翻倍，检索时同一段
        # 文本出现两次、白占 top_k 名额。删除与插入在同一个事务（commit 之前）。
        await db.execute(delete(Chunk).where(Chunk.doc_id == document.doc_id))

        # 4. 存储分块
        chunks = []
        for i, chunk_data in enumerate(chunks_data):
            chunk = Chunk(
                doc_id=document.doc_id,
                collection_id=collection_id,
                content=chunk_data["content"],
                chunk_index=chunk_data["chunk_index"],
                embedding=embeddings[i],
                chunk_metadata=chunk_data["metadata"]
            )
            db.add(chunk)
            chunks.append(chunk)

        await db.commit()

        # 刷新以获取ID
        for chunk in chunks:
            await db.refresh(chunk)

        return chunks

    async def _get_chunker(
        self,
        collection_id: Optional[int],
        db: AsyncSession
    ) -> TextChunker:
        """按文档所属集合的分块配置构造分块器

        ``collections.chunk_size`` / ``chunk_overlap`` 里为空（NULL）或非法
        （<=0 / <0）的字段回退到全局配置，逐字段回退：只配了 chunk_size 的集合
        仍然能继承全局的 overlap。

        Args:
            collection_id: 集合ID（可为 None）
            db: 数据库会话

        Returns:
            TextChunker 实例
        """
        if not collection_id:
            return get_text_chunker()

        collection = await db.get(Collection, collection_id)
        if collection is None:
            # 集合被并发删掉 / 传了不存在的 id：按全局配置兜底，不因为配置缺失中断入库
            return get_text_chunker()

        chunk_size = collection.chunk_size
        chunk_overlap = collection.chunk_overlap

        # 0 / 负数无法构造合法分块器：chunk_size=0 会死循环，overlap<0 没意义，
        # 都当成「没配」回退全局，而不是让一条脏配置把整篇文档卡死在 failed。
        if chunk_size is None or chunk_size < 1:
            chunk_size = None
        if chunk_overlap is None or chunk_overlap < 0:
            chunk_overlap = None

        if chunk_size is None and chunk_overlap is None:
            return get_text_chunker()

        return TextChunker(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    async def query(
        self,
        question: str,
        collection_ids: Optional[List[int]] = None,
        doc_types: Optional[List[str]] = None,
        user_id: Optional[int] = None,
        top_k: Optional[int] = None,
        db: AsyncSession = None
    ) -> dict:
        """
        RAG问答查询

        Args:
            question: 用户问题
            collection_ids: 集合ID过滤
            doc_types: 文档类型过滤
            user_id: 用户ID
            top_k: 检索返回数量（不传则用配置里的 TOP_K）
            db: 数据库会话

        Returns:
            {
                "answer": 答案文本,
                "sources": 来源文档列表,
                "query_id": 查询历史ID
            }
        """
        settings = get_settings()

        # top_k 从 API 传进来就用它，没传才退回配置默认值。
        # 原来 QueryRequest.top_k 在校验（1..20）之后被整个丢掉，永远按
        # settings.TOP_K=10 检索 —— top_k=1 也返回 10 条。
        if top_k is None:
            top_k = settings.TOP_K

        # 1. 问题嵌入
        query_embedding = await get_embedding_service().embed_query(question)

        # 2. 向量检索
        # 带分数的检索：出处要能显示「有多像」，否则调 top_k 只能凭感觉
        hits = await get_retrieval_service().search_with_scores(
            query_embedding,
            collection_ids=collection_ids,
            doc_types=doc_types,
            top_k=top_k,
            db=db
        )
        chunks = [c for c, _ in hits]
        score_by_chunk = {c.chunk_id: max(0.0, 1.0 - dist) for c, dist in hits}

        # 3. 上下文组装
        context = self._assemble_context(chunks)

        # 批量取来源文档标题（只查命中的这几篇），让「出处」能点回去
        # sources 与检索结果保持一致（最多 top_k 条），不再写死 3 条：
        # top_k=1 时只该给 1 条出处，top_k=5 时不该被砍到 3 条。
        source_chunks = chunks[:top_k]
        doc_ids = {c.doc_id for c in source_chunks}
        doc_titles: dict[int, str] = {}
        if doc_ids:
            rows = await db.execute(
                select(Document.doc_id, Document.title).where(Document.doc_id.in_(doc_ids))
            )
            doc_titles = {row[0]: row[1] for row in rows.fetchall()}

        # 4. 调用LLM生成答案
        answer = await get_llm_client().generate_answer(question, context)

        # 5. 保存查询历史
        query_history = QueryHistory(
            user_id=user_id,
            query_text=question,
            answer_text=answer,
            source_docs=[chunk.doc_id for chunk in chunks[:5]]
        )
        db.add(query_history)
        await db.commit()
        await db.refresh(query_history)

        return {
            "answer": answer,
            # 出处要能点回去：带上文档标题，前端/MCP 直接把标题摆出来，
            # 只有 doc_id 的「出处」等于让人自己去库里查。
            "sources": [
                {
                    "doc_id": chunk.doc_id,
                    "title": doc_titles.get(chunk.doc_id, f"文档 {chunk.doc_id}"),
                    "collection_id": chunk.collection_id,
                    "content": chunk.content[:200] + "...",
                    "chunk_index": chunk.chunk_index,
                    "score": round(score_by_chunk.get(chunk.chunk_id, 0.0), 4),
                }
                for chunk in source_chunks
            ],
            "query_id": query_history.query_id
        }

    def _assemble_context(self, chunks: List[Chunk]) -> str:
        """
        组装上下文文本

        Args:
            chunks: 分块列表

        Returns:
            组装后的上下文
        """
        context_parts = []

        for i, chunk in enumerate(chunks):
            context_parts.append(f"[文档{i + 1}]\n{chunk.content}\n")

        return "\n".join(context_parts)


# 全局RAG管道实例
rag_pipeline = RAGPipeline()