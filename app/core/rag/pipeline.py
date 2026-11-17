"""
RAG管道编排
整合嵌入、检索、LLM生成
"""
import hashlib
import logging
import time
from typing import List, Optional
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Collection, Document, QueryHistory
from app.core.rag.embeddings_tencent import get_embedding_service
from app.core.rag.chunking import TextChunker, get_text_chunker
from app.core.rag.retrieval import get_retrieval_service
from app.core.rag.llm_client import get_llm_client
from app.core.rag.errors import EmbeddingModelMismatch
from app.core.config import get_settings

logger = logging.getLogger(__name__)

# 关键词命中的最低可信度：trigram 相似度 0.15 大致等于「块里覆盖了查询的多数词条」，
# 低于它就是零散字重合（只命中「怎么」「的」这类），不该进上下文。
KEYWORD_MIN_SIM = 0.15


class RAGPipeline:
    """RAG管道"""

    async def process_document(
        self,
        document: Document,
        collection_id: int,
        db: AsyncSession,
        force: bool = False,
    ) -> List[Chunk]:
        """
        处理文档：分块 + 嵌入 + 存储

        Args:
            document: 文档对象
            collection_id: 集合ID
            db: 数据库会话
            force: 强制重建——先删掉这篇文档现有切片，再整篇重新嵌入。
                   换 embedding 模型后必须用它（否则增量复用会认为「内容没变」而跳过，
                   向量还是旧模型的，检索照样不准）。force 会跳过模型一致性校验，
                   因为重建期间库里必然是「半新半旧」；重建完用 /health 的
                   embedding_consistent 确认收敛。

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

        # 强制重建：先清空本篇切片，后面的「增量复用」自然全部落空 → 整篇重嵌
        if force:
            await db.execute(delete(Chunk).where(Chunk.doc_id == document.doc_id))
            await db.commit()
            logger.warning("文档 %s 强制重建：已删除旧切片，整篇重新嵌入（库内暂时半新半旧）",
                           document.doc_id)

        # 2. 增量索引：只对「内容变了的新块」调 embedding
        # 原实现每次重新入库都把整篇重嵌一遍：改一个错字也要重嵌全部块，
        # 文档一多既慢又费钱（embedding 是按 token 计费），而且块 id 全变，
        # 之前引用过某块的回答/审计记录就对不上了。
        new_texts = [c["content"] for c in chunks_data]
        existing = (await db.execute(
            select(Chunk).where(Chunk.doc_id == document.doc_id)
        )).scalars().all()

        # 换 embedding 模型必须先重建：新旧向量不在同一空间，混在一起检索不会报错，
        # 只会让结果变成随机。这里直接拦下——宁可入库失败，也不能写进去。
        #
        # 查的是**全库**而不是本篇：只要库里有别的文档还是旧模型的向量，此刻检索就已经不准了，
        # 再往里塞新模型的块只会让「半新半旧」更难收拾。
        current_model = get_settings().EMBEDDING_MODEL
        stale_models: set[str] = set()
        if not force:                 # force = 正在全量重建，库内必然半新半旧，不必校验
            stale_models = set((await db.execute(
                select(Chunk.embedding_model).where(
                    Chunk.embedding_model.isnot(None),
                    Chunk.embedding_model != current_model,
                ).distinct()
            )).scalars().all())
        if stale_models:
            mine = {c.embedding_model for c in existing
                    if c.embedding_model and c.embedding_model != current_model}
            raise EmbeddingModelMismatch(
                doc_id=document.doc_id if mine else None,
                stored=list(stale_models), current=current_model,
            )
        # 按内容建**队列**而不是 dict：同一篇里可以有两块内容完全相同
        # （长文里重复的「x」段落、模板化的命令块），用 dict 会把第二块当成
        # 「已复用」直接丢掉 —— 实测 "x"*1200 切出 3 块只入库 2 块，正文少了 200 字。
        from collections import defaultdict, deque
        pool: dict[str, deque] = defaultdict(deque)
        for c in existing:
            pool[c.content].append(c)

        to_embed: list[str] = []
        wanted: dict[str, int] = defaultdict(int)
        for t in new_texts:
            wanted[t] += 1
        for t, need in wanted.items():
            have = len(pool.get(t, ()))
            if need > have:
                to_embed.extend([t] * (need - have))
        reused = len(new_texts) - len(to_embed)

        embeddings: dict[str, list] = {}
        if to_embed:
            vecs = await get_embedding_service().embed_batch(to_embed)
            # to_embed 里可能同一个文本出现多次（need > have 的差量），按序取
            for text, vec in zip(to_embed, vecs):
                embeddings[text] = vec

        # 3. 同步块：保留内容未变的（复用 id 与向量），插入新增的，删掉消失的
        keep_ids = set()
        chunks = []
        for i, chunk_data in enumerate(chunks_data):
            text = chunk_data["content"]
            reusable = pool.get(text)
            if reusable:
                chunk = reusable.popleft()
                keep_ids.add(chunk.chunk_id)
                # 位置和元数据可能变（前面插了段落），要跟着更新
                chunk.chunk_index = i
                chunk.chunk_metadata = chunk_data["metadata"]
                chunk.collection_id = collection_id
                chunk.embedding_model = chunk.embedding_model or current_model
                db.add(chunk)
                chunks.append(chunk)
            else:
                chunk = Chunk(
                    doc_id=document.doc_id,
                    collection_id=collection_id,
                    content=text,
                    chunk_index=i,
                    embedding=embeddings[text],
                    embedding_model=current_model,
                    chunk_metadata=chunk_data["metadata"],
                )
                db.add(chunk)
                chunks.append(chunk)

        stale = [c.chunk_id for c in existing if c.chunk_id not in keep_ids]
        if stale:
            await db.execute(delete(Chunk).where(Chunk.chunk_id.in_(stale)))

        await db.commit()

        for chunk in chunks:
            await db.refresh(chunk)

        logger.info(
            "文档 %s 增量索引：共 %d 块，复用 %d，新嵌入 %d，删除 %d",
            document.doc_id, len(chunks_data), reused, len(to_embed), len(stale),
        )
        self.last_index_stats = {
            "chunks": len(chunks_data), "reused": reused,
            "embedded": len(to_embed), "removed": len(stale),
        }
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
        min_score: Optional[float] = None,
        hybrid: Optional[bool] = None,
        rerank: Optional[bool] = None,
        mmr: Optional[bool] = None,
        return_context: bool = False,
        db: AsyncSession = None,
        is_test: bool = False,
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
        t_start = time.perf_counter()

        # top_k 从 API 传进来就用它，没传才退回配置默认值。
        # 原来 QueryRequest.top_k 在校验（1..20）之后被整个丢掉，永远按
        # settings.TOP_K=10 检索 —— top_k=1 也返回 10 条。
        if top_k is None:
            top_k = settings.TOP_K

        # 1. 问题嵌入
        query_embedding = await get_embedding_service().embed_query(question)

        # 2. 向量检索
        # 带分数的检索：出处要能显示「有多像」，否则调 top_k 只能凭感觉
        use_hybrid = getattr(settings, "HYBRID_ENABLED", True) if hybrid is None else hybrid
        if use_hybrid:
            # 混合检索：向量路靠语义，关键词路靠字面（OOMKilled / 5xx / zebra-api 这种词
            # 在 embedding 里几乎没有权重），两路 RRF 融合
            from app.core.rag.hybrid import hybrid_search
            use_rerank = getattr(settings, "RERANK_ENABLED", True) if rerank is None else rerank
            use_mmr = getattr(settings, "MMR_ENABLED", True) if mmr is None else mmr
            fused = await hybrid_search(question, query_embedding, collection_ids, doc_types,
                                        top_k, db, rerank_enabled=use_rerank,
                                        mmr_enabled=use_mmr)
            hits = [(c, 1.0 - float(m.get("score") or 0.0)) for c, m in fused]
            score_by_chunk = {c.chunk_id: float(m.get("score") or 0.0) for c, m in fused}
            hit_via = {c.chunk_id: m.get("via") for c, m in fused}
            # 拒答门控另算：融合后第一名往往是关键词命中块（trigram 分低），
            # 拿它比阈值会把该答的问题判成拒答。是否「有相关内容」由向量分决定。
            gate_score = max((float(m.get("max_vector_sim") or 0.0) for _, m in fused), default=0.0)
            # 字面证据：命中 ≥2 个查询词条就认为「有相关内容」。
            # 只靠向量分会把「LOGICAL_CLOCK 怎么配」判成无关（向量分 0.31 < 0.45），
            # 而块里明明写着这两个词 —— 那是检索没命中，不是知识库没有。
            gate_terms = max((int(m.get("max_matched_terms") or 0) for _, m in fused), default=0)
            meta_by_chunk = {c.chunk_id: m for c, m in fused}
        else:
            hits = await get_retrieval_service().search_with_scores(
                query_embedding,
                collection_ids=collection_ids,
                doc_types=doc_types,
                top_k=top_k,
                db=db
            )
            score_by_chunk = {c.chunk_id: max(0.0, 1.0 - dist) for c, dist in hits}
            hit_via = {}
            gate_score = max((sc for sc in score_by_chunk.values()), default=0.0)
            gate_terms = 0
            meta_by_chunk = {}

        # 2.5 阈值过滤 + 内容去重
        # 没有阈值时，「今天天气怎么样」也会拿到 0.37 的片段被当成资料硬答 ——
        # 假引用比不回答更坏（SRE 照着幻觉步骤操作会出事）。
        # 实测 v4 embedding：相关问题 0.55~0.60，无关问题 0.14~0.37，默认阈值取 0.45。
        # 调用方可覆盖（评测/调参用）；不传就用服务端配置
        if min_score is None:
            min_score = float(getattr(settings, "MIN_SCORE", 0.45) or 0.0)
        kept: List[tuple] = []
        seen_hashes: set[str] = set()
        for c, dist in hits:
            sc = max(0.0, 1.0 - dist)
            ok = sc >= min_score
            if not ok:
                # 混合检索下关键词命中的块向量分可能很低（trigram 0.15~0.35），
                # 但它字面上确实含查询里的专有名词 —— 这类块要留下，否则关键词路白做。
                m = meta_by_chunk.get(c.chunk_id) or {}
                ok = (float(m.get("keyword_sim") or 0.0) >= KEYWORD_MIN_SIM
                      # 命中 >=2 个词条，或命中了长标识符（CONCURRENTLY / LOGICAL_CLOCK 这类）
                      or int(m.get("matched_terms") or 0) >= 2
                      or bool(m.get("strong_term")))
            if not ok:
                continue
            # 同一份 SOP 的 v1/v2/v3 内容几乎一样：不去重就有 3 个名额被同一段占掉
            h = hashlib.md5(c.content.strip().encode("utf-8")).hexdigest()
            if h in seen_hashes:
                continue
            seen_hashes.add(h)
            kept.append((c, sc))

        # 拒答条件只看 kept：块级规则里已经含「向量达标 或 命中 ≥2 个词条」，
        # 能进 kept 就说明有证据；kept 为空才拒答（避免拿空上下文去问模型）
        if not kept:
            best = max(gate_score, max(score_by_chunk.values(), default=0.0))
            answer = (
                f"知识库里没有找到与「{question}」相关的内容。"
                f"最相关片段的相似度只有 {best:.0%}（阈值 {min_score:.0%}）。"
                "为避免给出不可靠的操作步骤，这里不生成答案：请补充相关文档，或换一种问法。"
            )
            history = QueryHistory(
                user_id=user_id,
                query_text=question,
                answer_text=answer,
                source_docs=[],
                refused=True,
                is_test=is_test,
                top_score=round(float(best), 4),
                hit_count=0,
                latency_ms=int((time.perf_counter() - t_start) * 1000),
            )
            db.add(history)
            await db.commit()
            await db.refresh(history)
            return {
                "answer": answer,
                "sources": [],
                "refused": True,
                "context": "",
                "best_score": round(best, 4),
                "query_id": history.query_id
            }

        chunks = [c for c, _ in kept]

        # 3. 先取标题，再把「《标题》+ 编号」一起给模型 ——
        # 它才能写出「重启前先确认没有执行中的任务 [1]」这种能对上出处的句子
        source_chunks = chunks[:top_k]   # 已按阈值过滤、已去重
        doc_ids = {c.doc_id for c in source_chunks}
        doc_titles: dict[int, str] = {}
        if doc_ids:
            rows = await db.execute(
                select(Document.doc_id, Document.title).where(Document.doc_id.in_(doc_ids))
            )
            doc_titles = {row[0]: row[1] for row in rows.fetchall()}

        # 3.1 上下文组装（编号与 sources 顺序一致，答案里的 [1][2] 才点得回去）
        context = self._assemble_context(chunks, doc_titles)

        sources_payload = [
            {
                "doc_id": chunk.doc_id,
                "title": doc_titles.get(chunk.doc_id, f"文档 {chunk.doc_id}"),
                "collection_id": chunk.collection_id,
                "content": chunk.content[:200] + "...",
                "chunk_index": chunk.chunk_index,
                "score": round(score_by_chunk.get(chunk.chunk_id, 0.0), 4),
                # vector / keyword / both：判断「这条是靠语义还是靠字面命中的」
                "via": hit_via.get(chunk.chunk_id),
                # 块属于文档的哪一节（结构分块写进 metadata），出处能指出「在文档的哪一段」
                "heading_path": (chunk.chunk_metadata or {}).get("heading_path"),
                # cross-encoder 相关性分（0~1）：和向量分不是同一量纲，只做参考
                "rerank_score": (meta_by_chunk.get(chunk.chunk_id) or {}).get("rerank_score"),
            }
            for chunk in source_chunks
        ]

        # 流式端点先要「资料 + 出处」，生成交给它自己逐字推：
        # 把检索与生成拆开，两条路径共用同一套检索/阈值/拒答逻辑，避免两份口径。
        if return_context:
            return {
                "refused": False,
                "context": context,
                "sources": sources_payload,
                "question": question,
                "user_id": user_id,
            }

        # 4. 调用LLM生成答案
        llm = get_llm_client()
        answer = await llm.generate_answer(question, context)
        usage = dict(getattr(llm, "last_usage", {}) or {})

        # 5. 保存查询历史（带 token 用量：不含这个字段时费用只能靠字数估）
        query_history = QueryHistory(
            user_id=user_id,
            query_text=question,
            answer_text=answer,
            source_docs=[chunk.doc_id for chunk in chunks[:5]],
            # 质量看板靠这四列：没有它们，只能知道「有人问」，不知道「答得好不好」
            refused=False,
            is_test=is_test,
            top_score=round(float(kept[0][1]), 4) if kept else None,
            hit_count=len(kept),
            latency_ms=int((time.perf_counter() - t_start) * 1000),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            model_name=(usage.get("model") or "")[:64] or None,
        )
        db.add(query_history)
        await db.commit()
        await db.refresh(query_history)

        return {
            "answer": answer,
            # 出处要能点回去：带上文档标题，前端/MCP 直接把标题摆出来，
            # 只有 doc_id 的「出处」等于让人自己去库里查。
            "sources": sources_payload,
            "refused": False,
            "query_id": query_history.query_id
        }

    def _assemble_context(self, chunks: List[Chunk], titles: dict[int, str] | None = None) -> str:
        """
        组装上下文文本

        Args:
            chunks: 分块列表

        Returns:
            组装后的上下文
        """
        context_parts = []
        titles = titles or {}

        for i, chunk in enumerate(chunks):
            title = titles.get(chunk.doc_id) or f"文档 {chunk.doc_id}"
            context_parts.append(f"[{i + 1}] 《{title}》\n{chunk.content}\n")

        return "\n".join(context_parts)


# 全局RAG管道实例
rag_pipeline = RAGPipeline()