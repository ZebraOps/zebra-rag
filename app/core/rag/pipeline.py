"""
RAG管道编排
整合嵌入、检索、LLM生成
"""
from typing import List, Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Document, QueryHistory
from app.core.rag.embeddings_tencent import get_embedding_service
from app.core.rag.chunking import get_text_chunker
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
        chunks_data = get_text_chunker().chunk_text(
            document.content,
            metadata={"doc_id": document.doc_id, "title": document.title}
        )

        # 空内容 / 纯空白内容不产出任何块：既不能把 content=="" 的空块写进库，
        # 也没必要为 0 条文本白调一次 embedding 接口。
        if not chunks_data:
            return []

        # 2. 批量嵌入
        texts = [chunk["content"] for chunk in chunks_data]
        embeddings = await get_embedding_service().embed_batch(texts)

        # 3. 存储分块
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
        chunks = await get_retrieval_service().search_similar_chunks(
            query_embedding,
            collection_ids=collection_ids,
            doc_types=doc_types,
            top_k=top_k,
            db=db
        )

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