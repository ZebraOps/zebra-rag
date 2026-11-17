"""混合检索：向量 + 关键词，用 RRF 融合。

为什么需要：纯向量对**专有名词/错误码/版本号**很弱 —— `OOMKilled`、`zebra-api`、`5xx`、
`Seconds_Behind_Master` 这类词在 embedding 空间里几乎不占权重，问「137 是什么」和问
「OOMKilled 怎么排查」会召回完全不同的东西。工业界的做法是两路并行再融合。

关键词路选 pg_trgm 而不是 tsvector：Postgres 的中文全文检索需要 zhparser 之类的分词扩展
（本机没装，也不该为了一个检索功能引入镜像变更）；pg_trgm 用三字符切片，对中文子串匹配
天然有效，且只要 `CREATE EXTENSION pg_trgm`（PG 官方自带）。

融合用 RRF（Reciprocal Rank Fusion）：`score = Σ 1/(k + rank)`，k 取 60。
它只看排名不看原始分，所以不需要把余弦相似度和 trigram 相似度对齐到同一个量纲 ——
这正是两路分数不可比时最稳的做法。
"""
from __future__ import annotations

import logging
import re
from typing import List, Optional, Sequence

from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chunk, Document

log = logging.getLogger(__name__)

RRF_K = 60

# 关键词路只在 query 至少有这么多字符时启用：太短的词 trigram 匹配噪声极大
MIN_KEYWORD_LEN = 2


# 关键词路的停用词：这些字/词几乎出现在每块里，命中它们等于没命中
_STOP = {"的", "了", "和", "与", "或", "是", "在", "有", "怎么", "什么", "如何", "为什么",
         "the", "and", "for", "with", "how", "what", "is", "are", "to", "of", "in", "on"}
_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{1,}")
_CJK_RUN_RE = re.compile(r"[一-鿿]+")


def extract_terms(query: str) -> List[str]:
    """把问题拆成关键词：拉丁词按原样，中文取二元组（+ 整串，若不太长）。

    为什么中文取二元组：本机没有分词器（zhparser 未装），而中文单字命中率极低、整串又太长
    匹配不上 —— 二元组是「不改数据库、不加依赖」前提下最稳的折中。
    """
    terms: List[str] = []
    for w in _LATIN_RE.findall(query or ""):
        if w.lower() not in _STOP:
            terms.append(w)
    for run in _CJK_RUN_RE.findall(query or ""):
        if len(run) <= 2:
            terms.append(run)
        else:
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen, out = set(), []
    for t in terms:
        if t.lower() in _STOP or len(t) < 2 or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out[:12]                 # 词太多等于没有权重，12 个足够覆盖一个问句

async def keyword_search(
    query: str,
    collection_ids: Optional[List[int]],
    doc_types: Optional[List[str]],
    top_k: int,
    db: AsyncSession,
) -> List[Chunk]:
    """pg_trgm 关键词召回。扩展不存在时返回空列表（不让检索整个崩掉）。

    实现细节（踩过的坑）：
    - 用 `func.similarity(...)` 而不是 `text("... :q")` + `.params(q=...)`：
      text() 里的命名参数不在 Select 的参数命名空间里，会报
      `A value is required for bind parameter 'q'`。
    - 整个查询包在 `begin_nested()`（SAVEPOINT）里：一条失败语句会让事务进 aborted 状态，
      之后连向量路的结果都提交不了，表现为「检索 500 且连接池报错」。
    """
    q = (query or "").strip()
    if len(q) < MIN_KEYWORD_LEN:
        return []

    terms = extract_terms(q)
    if not terms:
        return []

    # 原来用 `content % q`（trgm 相似度阈值 0.3）：长块里出现一个 14 字符的专有名词，
    # 相似度只有 0.2 左右，直接被过滤 —— 等于关键词路永远不生效。改成按词条命中：
    # 命中词条数多的排前面，同样多再比整体相似度。
    phrase = Chunk.content.ilike(f"%{q}%")
    conds = [Chunk.content.ilike(f"%{t}%") for t in terms]
    hit_count = case(*[(Chunk.content.ilike(f"%{t}%"), 1) for t in terms], else_=0)
    for t in terms[1:]:
        hit_count = hit_count + case((Chunk.content.ilike(f"%{t}%"), 1), else_=0)
    sim = func.similarity(Chunk.content, q)

    # 强词条（长标识符）必须单独排序：它命中一次就等于「块里有这个东西」，
    # 而「处理」「怎么」这类词几乎每块都有。不单列一档的话，
    # 含 circuit_breaking_exception 的块会和一堆含「处理」的块同为 hit_count=1，
    # 再按 trigram 相似度排序就掉出 top_k（实测掉到第 13 名开外，最终排第 5）。
    strong_terms = [t for t in terms if len(t) >= 8 and t.isascii()]
    # 没有强词条时不要造一个恒假的 case 表达式：case() 只接受 (cond, value) 元组，
    # 传单个布尔表达式会直接 500（实测 query 里没有长标识符时就踩到）。
    strong_expr = None
    if strong_terms:
        strong_cond = or_(*[Chunk.content.ilike(f"%{t}%") for t in strong_terms])
        strong_expr = case((strong_cond, 1), else_=0)

    try:
        async with db.begin_nested():
            stmt = (
                select(Chunk)
                .where(or_(phrase, *conds))
                .order_by(
                    phrase.desc(),
                    *([strong_expr.desc()] if strong_expr is not None else []),
                    hit_count.desc(), sim.desc(), Chunk.chunk_id,
                )
                .limit(top_k)
            )
            # 归档文档不参与检索：归档意味着「留着备查，别再拿它回答」
            archived = select(Document.doc_id).where(Document.status == "archived")
            stmt = stmt.where(Chunk.doc_id.not_in(archived))
            if collection_ids:
                stmt = stmt.where(Chunk.collection_id.in_(collection_ids))
            if doc_types:
                sub = select(Document.doc_id).where(Document.doc_type.in_(doc_types))
                doc_ids = [r[0] for r in (await db.execute(sub)).fetchall()]
                if not doc_ids:
                    return []
                stmt = stmt.where(Chunk.doc_id.in_(doc_ids))
            rows = (await db.execute(stmt)).scalars().all()
        return list(rows)
    except Exception as exc:                     # noqa: BLE001
        log.warning("关键词检索不可用，本轮只用向量：%s", exc)
        return []


async def keyword_sims(query: str, chunk_ids: List[int], db: AsyncSession) -> dict[int, float]:
    """取这批块的 trigram 相似度（只用于展示，取不到就算了）。"""
    if not chunk_ids:
        return {}
    try:
        async with db.begin_nested():
            sim = func.similarity(Chunk.content, query)
            rows = (await db.execute(
                select(Chunk.chunk_id, sim).where(Chunk.chunk_id.in_(chunk_ids))
            )).all()
        return {r[0]: float(r[1]) for r in rows}
    except Exception:                            # noqa: BLE001
        return {}


def _as_floats(vec) -> List[float]:
    """pgvector 的列取回来可能是 list / numpy array，统一成 float 列表。"""
    try:
        return [float(x) for x in vec]
    except TypeError:
        return []


def _cos(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def mmr_select(
    items: List[tuple[Chunk, dict]],
    embeddings: dict[int, List[float]],
    top_k: int,
    lam: float = 0.7,
) -> List[tuple[Chunk, dict]]:
    """MMR：在相关性和多样性之间取平衡，避免 top_k 被同一篇文档的相邻块占满。

    score = λ·relevance − (1−λ)·max_sim(已选)
    relevance 用 rerank 分（有的话），否则用向量相似度；两者都是 0~1。
    """
    if top_k <= 0 or not items:
        return items[:top_k]
    selected: List[tuple[Chunk, dict]] = []
    pool = list(items)
    while pool and len(selected) < top_k:
        best_idx, best_score = 0, -1e9
        for i, (chunk, meta) in enumerate(pool):
            rel = meta.get("rerank_score")
            if rel is None:
                rel = meta.get("score") or 0.0
            sim = 0.0
            if selected:
                mine = embeddings.get(chunk.chunk_id) or []
                sim = max((_cos(mine, embeddings.get(c.chunk_id) or []) for c, _ in selected), default=0.0)
            score = lam * float(rel) - (1 - lam) * sim
            if score > best_score:
                best_idx, best_score = i, score
        selected.append(pool.pop(best_idx))
    return selected

def rrf_fuse(
    vector_hits: Sequence[Chunk],
    keyword_hits: Sequence[Chunk],
    top_k: int,
    keywords: Sequence[str] = (),
) -> tuple[List[Chunk], dict[int, dict]]:
    """RRF 融合两路结果，返回 (排好序的块, 每块的命中来源信息)。

    来源信息给调试页用：一眼看出某条是「向量找到的」「关键词找到的」还是两者都命中 ——
    这决定了下一步该调 embedding、调 trigram 阈值，还是补语料。
    """
    scores: dict[int, float] = {}
    by_id: dict[int, Chunk] = {}
    info: dict[int, dict] = {}

    for rank, chunk in enumerate(vector_hits, 1):
        cid = chunk.chunk_id
        by_id[cid] = chunk
        scores[cid] = scores.get(cid, 0.0) + 1.0 / (RRF_K + rank)
        info.setdefault(cid, {"vector_rank": None, "keyword_rank": None})
        info[cid]["vector_rank"] = rank

    for rank, chunk in enumerate(keyword_hits, 1):
        cid = chunk.chunk_id
        by_id.setdefault(cid, chunk)
        # 关键词路加权：命中长标识符（circuit_breaking_exception 这种）时它比向量准得多。
        # 不加权会出现「两路各排第 1 → 分数相同 → 被 chunk_id 决定先后」，
        # 实测 circuit_breaking_exception 因此掉到第 5 名。
        strong = any(len(t) >= 8 and t.isascii() and t.lower() in (chunk.content or "").lower()
                     for t in keywords)
        weight = 1.6 if strong else 1.0
        scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + rank)
        info.setdefault(cid, {"vector_rank": None, "keyword_rank": None})
        info[cid]["keyword_rank"] = rank

    # 分数相同（例如两路都排第 1）时按 chunk_id 稳定排序，避免评测数字抖动
    # 平手规则要显式写出来：两路都命中的块优先，其次关键词强命中，最后按 chunk_id 稳定排序。
    # 只按 (-score, chunk_id) 排会让「关键词独家命中」输给「向量独家命中」——那是错的取向。
    def _tie(cid: int) -> tuple:
        meta = info.get(cid) or {}
        both = bool(meta.get("vector_rank") and meta.get("keyword_rank"))
        return (0 if both else 1, 0 if meta.get("keyword_rank") else 1, cid)

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], _tie(kv[0])))[:top_k]
    out: List[Chunk] = []
    out_info: dict[int, dict] = {}
    for cid, score in ordered:
        out.append(by_id[cid])
        meta = dict(info.get(cid) or {})
        meta["rrf_score"] = round(score, 6)
        meta["via"] = (
            "both" if meta.get("vector_rank") and meta.get("keyword_rank")
            else "vector" if meta.get("vector_rank")
            else "keyword"
        )
        out_info[cid] = meta
    return out, out_info


async def hybrid_search(
    query: str,
    query_embedding: List[float],
    collection_ids: Optional[List[int]],
    doc_types: Optional[List[str]],
    top_k: int,
    db: AsyncSession,
    rerank_enabled: Optional[bool] = None,   # None = 用配置（rag.rerank.enabled）
    mmr_enabled: Optional[bool] = None,     # None = 用配置默认（默认关闭）
) -> List[tuple[Chunk, dict]]:
    """向量 + 关键词 → RRF。每块带 vector_sim / keyword_sim / via / rrf_score。

    为什么召回两倍候选：融合是把两路排名合起来重新排序，两路各取 top_k 时，
    某条只在其中一路排第 8 也可能融合后排到第 2 —— 候选太少就体现不出融合的价值。
    """
    from app.core.rag.retrieval import get_retrieval_service

    cand = max(top_k * 2, top_k + 5)
    vec_pairs = await get_retrieval_service().search_with_scores(
        query_embedding, collection_ids=collection_ids, doc_types=doc_types, top_k=cand, db=db
    )
    vector_hits = [c for c, _ in vec_pairs]
    vec_sim = {c.chunk_id: max(0.0, 1.0 - float(dist)) for c, dist in vec_pairs}

    kw_hits = await keyword_search(query, collection_ids, doc_types, cand, db)
    kw_sim = await keyword_sims(query, [c.chunk_id for c in kw_hits], db)
    terms = extract_terms(query)
    # 命中词条数比 trigram 分数更说明问题：问「LOGICAL_CLOCK 怎么配」时，
    # 含这两个词条的块 trigram 相似度可能只有 0.2，但命中数是实打实的 2。
    matched = {c.chunk_id: sum(1 for t in terms if t.lower() in (c.content or "").lower()) for c in kw_hits}
    # 「强词条」：长度 >= 8 的拉丁标识符（CONCURRENTLY / LOGICAL_CLOCK / slave_parallel_workers）。
    # 单独命中一个就够了 —— 这种词不会碰巧出现，它不是「零散字重合」。
    strong = {
        c.chunk_id: any(len(t) >= 8 and t.isascii() and t.lower() in (c.content or "").lower()
                        for t in terms)
        for c in kw_hits
    }

    # 融合多取一些候选喂给 rerank：rerank 的价值就在于「把排在第 8、但真正相关的那条提上来」，
    # 只给它 top_k 条等于让它只能微调
    cand_n = max(top_k, min(20, top_k * 3)) if rerank_enabled else top_k
    fused, info = rrf_fuse(vector_hits, kw_hits, cand_n, keywords=terms)
    # 拒答门控要用「向量看过的最好分数」，不能用融合后的第一名分数：
    # 融合之后第一名常常是关键词命中的块（trigram 分只有 0.1~0.3），
    # 拿它比 0.45 的阈值会把本来能答的问题判成「没有相关资料」（实测误拒率从 12.5% 涨到 18.8%）。
    max_vector_sim = max(vec_sim.values(), default=0.0)
    out: List[tuple[Chunk, dict]] = []
    for chunk in fused:
        meta = dict(info.get(chunk.chunk_id) or {})
        v = vec_sim.get(chunk.chunk_id)
        k = kw_sim.get(chunk.chunk_id)
        meta["vector_sim"] = None if v is None else round(v, 4)
        meta["keyword_sim"] = None if k is None else round(k, 4)
        meta["matched_terms"] = matched.get(chunk.chunk_id, 0)
        meta["strong_term"] = bool(strong.get(chunk.chunk_id))
        meta["max_matched_terms"] = 0     # 下面统一覆盖成全查询最大值
        # 展示/阈值用的相似度：向量分优先（它和阈值 0.45 是同一量纲），
        # 只有关键词命中的块用 trigram 分顶替（同样 0~1，但分布不同，会在调试页标明）
        meta["score"] = round(v, 4) if v is not None else round(k or 0.0, 4)
        out.append((chunk, meta))
        meta["max_vector_sim"] = round(max_vector_sim, 4)
    # rerank：直接对已经组装好的 out 重排（早期版本在这里重建 fused，
    # 结果 rerank 分和顺序都被后面的 return 丢掉了 —— 调用方看到的完全没变）。
    # 失败就保持融合顺序：rerank 是增强，不是前置条件。
    if rerank_enabled is None:
        from app.core.config import get_settings as _cfg
        rerank_enabled = bool(getattr(_cfg(), "RERANK_ENABLED", True))
    if rerank_enabled and out:
        from app.core.config import get_settings
        from app.core.rag.rerank import rerank as _rerank
        st = get_settings()
        ordered = await _rerank(
            query, [c for c, _ in out], api_key=st.OPENAI_API_KEY,
            model=getattr(st, "RERANK_MODEL", "gte-rerank-v2"),
        )
        if ordered:
            score_by_id = {c.chunk_id: sc for c, sc in ordered}
            for chunk, meta in out:
                if chunk.chunk_id in score_by_id:
                    meta["rerank_score"] = round(score_by_id[chunk.chunk_id], 4)
            # 没被打分的（理论上不该有）排到最后，保持相对顺序
            # 注意：这里**不能**截到 top_k —— MMR 只能在候选集里挑，
            # 候选只剩 5 条时它再怎么去冗余也换不出别的文档（实测文档覆盖数完全没变）。
            out = sorted(out, key=lambda pair: -score_by_id.get(pair[0].chunk_id, -1.0))

    # MMR 去冗余：同一篇文档的相邻块常常一起被召回，四个位置讲的是同一件事。
    # 在 rerank 之后做（rerank 只管单条相关性，不管彼此重复），只对候选集取子集。
    if mmr_enabled is None:
        from app.core.config import get_settings as _cfg
        mmr_enabled = bool(getattr(_cfg(), "MMR_ENABLED", False))
    if mmr_enabled and len(out) > 1:
        from app.core.config import get_settings as _gs
        st = _gs()
        try:
            ids = [c.chunk_id for c, _ in out]
            rows = (await db.execute(
                select(Chunk.chunk_id, Chunk.embedding).where(Chunk.chunk_id.in_(ids))
            )).all()
            embs = {r[0]: _as_floats(r[1]) for r in rows}
            before = len(out)
            out = mmr_select(out, embs, top_k, lam=float(getattr(st, "MMR_LAMBDA", 0.7)))
            log.info("MMR：候选 %s → 保留 %s（λ=%s）", before, len(out),
                     getattr(st, "MMR_LAMBDA", 0.7))
        except Exception as exc:                 # noqa: BLE001
            log.warning("MMR 计算失败，保留原顺序：%s", exc)

    out = out[:top_k]
    max_terms = max(matched.values(), default=0)
    any_strong = any(strong.values())
    for _, meta in out:
        meta["max_matched_terms"] = max_terms
        meta["any_strong_term"] = any_strong
    return out
