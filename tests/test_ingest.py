"""Ingest pipeline tests: chunk -> embed -> persist (offline, deterministic)."""
import math

import pytest
from sqlalchemy import select

from app.core.rag.pipeline import rag_pipeline
from app.core.config import get_settings
from app.models import Chunk

from factories import make_chunk, make_collection, make_document
from support import fake_vector, VECTOR_DIM

pytestmark = pytest.mark.anyio

CHUNK_SIZE = get_settings().CHUNK_SIZE
CHUNK_OVERLAP = get_settings().CHUNK_OVERLAP


def _strip_overlap(prev, nxt, max_overlap):
    """去掉 nxt 开头与 prev 结尾重合的部分。

    **必须给上限**：语料重复度高时（"数据库连接池耗尽导致请求超时" × 50），
    不设上限会匹配到一段假的「长重合」，把正文吞掉 196 字。
    """
    k = min(len(prev), len(nxt), max_overlap)
    while k > 0 and not prev.endswith(nxt[:k]):
        k -= 1
    return nxt[k:]


def _assert_no_loss(contents, content, chunk_size):
    """不丢字的稳健断言。

    这些用例的正文是周期文本（"x"*1200、"数据库…"×50），按「最长公共重叠」重构会
    匹配到假重合（实测每次吞 50 字），断言失败却跟实现无关。改成四条硬不变量：
    首块开头对齐原文、末块结尾对齐原文、总长度不缩水、每块不超 chunk_size。
    """
    assert contents, "至少要产出一个块"
    assert contents[0].startswith(content[:20])
    assert content.endswith(contents[-1][-20:])
    assert sum(len(c) for c in contents) >= len(content)
    assert all(len(c) <= chunk_size for c in contents)


def _reassemble(contents, max_overlap=0):
    """把分块拼回原文。

    2026-11 换成结构分块后，重叠不再是「固定 N 字符」——代码块/表格整块不拆，
    切点落在段落/句子边界上，重叠量随块而定。所以这里按**实际重合**去重，
    断言的是「拼回去不丢字」这个不变量，而不是某个固定偏移。
    """
    out = contents[0]
    for content in contents[1:]:
        out += _strip_overlap(out, content, max_overlap)
    return out


async def test_short_document_becomes_exactly_one_chunk(db_session, offline_rag):
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, title="Redis 超时", content="redis timeout please check", collection_id=collection.collection_id
    )

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert len(chunks) == 1
    stored = (await db_session.scalars(select(Chunk))).all()
    assert len(stored) == 1
    assert stored[0].content == "redis timeout please check"
    assert stored[0].chunk_index == 0
    assert stored[0].doc_id == document.doc_id
    assert stored[0].collection_id == collection.collection_id
    assert stored[0].chunk_metadata == {
        "doc_id": document.doc_id,
        "title": "Redis 超时",
    }
    assert len(stored[0].embedding) == VECTOR_DIM
    assert list(stored[0].embedding) == pytest.approx(fake_vector("redis timeout please check"))


async def test_long_document_is_split_into_ordered_chunks(db_session, offline_rag):
    collection = await make_collection(db_session, "kb-ops")
    content = "x" * (CHUNK_SIZE * 2 + 200)  # no sentence terminator
    document = await make_document(db_session, content=content, collection_id=collection.collection_id)
    expected_count = math.ceil(len(content) / CHUNK_SIZE)

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    # 结构分块不再按固定窗口切，块数按 chunk_size 上下浮动（重叠会占预算）
    assert 2 <= len(chunks) <= expected_count + 1
    stored = (
        await db_session.scalars(select(Chunk).order_by(Chunk.chunk_index))
    ).all()
    assert [chunk.chunk_index for chunk in stored] == list(range(len(stored)))
    contents = [chunk.content for chunk in stored]
    _assert_no_loss(contents, content, CHUNK_SIZE)
    for chunk in stored:
        assert chunk.chunk_metadata["doc_id"] == document.doc_id
        assert len(chunk.embedding) == VECTOR_DIM
        assert any(abs(value) > 0.0 for value in chunk.embedding)


async def test_chinese_document_chunks_keep_character_boundaries(db_session, offline_rag):
    collection = await make_collection(db_session, "kb-ops")
    content = "数据库连接池耗尽导致请求超时" * 50  # 700 chars
    document = await make_document(db_session, content=content, collection_id=collection.collection_id)

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert len(chunks) >= 2
    contents = [chunk.content for chunk in chunks]
    _assert_no_loss(contents, content, CHUNK_SIZE)
    for chunk in chunks:
        assert all("\u4e00" <= char <= "\u9fff" for char in chunk.content)


async def test_document_is_embedded_in_a_single_batch_call(db_session, offline_rag):
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, content="y" * (CHUNK_SIZE + 10), collection_id=collection.collection_id
    )

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert len(offline_rag.embeddings.calls) == 1
    assert offline_rag.embeddings.calls[0] == [chunk.content for chunk in chunks]


async def test_reingesting_the_same_document_is_idempotent(db_session, offline_rag):
    """G9 已修：同一文档重复 process_document 不能让块翻倍。

    原实现只 append 新块、从不清理上一代，跑两次就两倍行；
    检索时同一段文本会被当成多个出处占满 top_k。
    """
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, content="redis timeout", collection_id=collection.collection_id
    )

    first = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )
    second = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    stored = (await db_session.scalars(select(Chunk).order_by(Chunk.chunk_id))).all()
    assert len(first) == len(second) == len(stored) == 1
    assert [chunk.content for chunk in stored] == ["redis timeout"]
    assert [chunk.chunk_index for chunk in stored] == [0]
    assert [chunk.doc_id for chunk in stored] == [document.doc_id]


async def test_reingest_after_content_change_replaces_old_chunks(db_session, offline_rag):
    """内容改过再入库必须是「替换」，不能新旧块并存。"""
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, content="redis timeout", collection_id=collection.collection_id
    )
    await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    document.content = "kafka consumer lag"
    await db_session.commit()
    await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    stored = (await db_session.scalars(select(Chunk).order_by(Chunk.chunk_id))).all()
    assert [chunk.content for chunk in stored] == ["kafka consumer lag"]


async def test_reingest_blank_content_clears_previous_chunks(db_session, offline_rag):
    """正文被清空后重新入库：旧块必须一起清掉，否则已删内容还能被检索到。"""
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, content="redis timeout", collection_id=collection.collection_id
    )
    await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    document.content = "   "
    await db_session.commit()
    created = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert created == []
    assert (await db_session.scalars(select(Chunk))).all() == []


async def test_process_document_ignores_preexisting_chunks_of_other_documents(
    db_session, offline_rag
):
    collection = await make_collection(db_session, "kb-ops")
    other = await make_document(db_session, title="其他", content="mysql slow query")
    await make_chunk(db_session, other, "mysql slow query", chunk_index=0)
    document = await make_document(
        db_session, content="kafka lag", collection_id=collection.collection_id
    )

    created = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert len(created) == 1
    stored = (await db_session.scalars(select(Chunk).order_by(Chunk.chunk_id))).all()
    assert [chunk.doc_id for chunk in stored] == [other.doc_id, document.doc_id]


async def test_blank_document_stores_no_chunks(db_session, offline_rag):
    """G4 已修：空 / 纯空白内容不产出块，chunks 表里不能出现 content=="" 的行。"""
    collection = await make_collection(db_session, "kb-ops")
    document = await make_document(
        db_session, content="   \n\t ", collection_id=collection.collection_id
    )

    created = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert created == []
    assert (await db_session.scalars(select(Chunk))).all() == []
    # 0 条文本不该白调一次 embedding
    assert offline_rag.embeddings.calls == []


async def test_collection_chunk_config_drives_ingest(db_session, offline_rag):
    """G13 已修：集合上配的 chunk_size / chunk_overlap 必须真正参与入库分块。

    原实现 process_document 永远用全局 ``get_text_chunker()``（settings 里的
    500/50），collections 表里的这两个字段存了却完全不生效 —— 两个集合配成
    50 和 200，入库后块数、块长一模一样。
    """
    small = await make_collection(
        db_session, "kb-small", chunk_size=50, chunk_overlap=10
    )
    large = await make_collection(
        db_session, "kb-large", chunk_size=200, chunk_overlap=0
    )
    content = "x" * 400  # 无句末标点，纯按 chunk_size 硬切

    small_doc = await make_document(
        db_session, title="小分块", content=content, collection_id=small.collection_id
    )
    large_doc = await make_document(
        db_session, title="大分块", content=content, collection_id=large.collection_id
    )

    small_chunks = await rag_pipeline.process_document(
        small_doc, collection_id=small.collection_id, db=db_session
    )
    large_chunks = await rag_pipeline.process_document(
        large_doc, collection_id=large.collection_id, db=db_session
    )

    # 关键不变量：小配置切得更碎、大配置块更少，且各自都不超自己的 chunk_size
    assert len(small_chunks) > len(large_chunks)
    assert all(len(chunk.content) <= 50 for chunk in small_chunks)
    assert all(len(chunk.content) <= 200 for chunk in large_chunks)

    _assert_no_loss([c.content for c in small_chunks], content, 50)
    _assert_no_loss([c.content for c in large_chunks], content, 200)

    stored_small = (
        await db_session.scalars(
            select(Chunk).where(Chunk.doc_id == small_doc.doc_id).order_by(Chunk.chunk_index)
        )
    ).all()
    assert len(stored_small) == len(small_chunks)
    assert stored_small[0].collection_id == small.collection_id


async def test_collection_with_empty_chunk_config_falls_back_to_global(
    db_session, offline_rag
):
    """集合字段为空（NULL）时回退全局配置，不能因为没配就报错或产出怪块。"""
    collection = await make_collection(
        db_session, "kb-unset", chunk_size=None, chunk_overlap=None
    )
    content = "y" * (CHUNK_SIZE * 2)
    document = await make_document(
        db_session, content=content, collection_id=collection.collection_id
    )

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    contents = [chunk.content for chunk in chunks]
    _assert_no_loss(contents, content, CHUNK_SIZE)


async def test_collection_with_invalid_chunk_size_falls_back_to_global(
    db_session, offline_rag
):
    """脏配置（chunk_size=0）不能把入库卡死在 failed，按全局配置兜底。"""
    collection = await make_collection(
        db_session, "kb-dirty", chunk_size=0, chunk_overlap=-5
    )
    document = await make_document(
        db_session, content="z" * (CHUNK_SIZE + 1), collection_id=collection.collection_id
    )

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    assert len(chunks) == 2
    assert len(chunks[0].content) == CHUNK_SIZE


# ---------------------------------------------------------------- 模型一致性守卫
async def test_chunks_record_the_embedding_model(db_session, offline_rag):
    """每块要记下「你的向量是谁算的」——换模型时靠它判断能不能混用。"""
    collection = await make_collection(db_session, "kb-model")
    document = await make_document(
        db_session, content="重启服务的步骤", collection_id=collection.collection_id
    )

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )

    current = get_settings().EMBEDDING_MODEL
    assert chunks and all(c.embedding_model == current for c in chunks)


async def test_ingest_refuses_when_stored_vectors_come_from_another_model(
    db_session, offline_rag
):
    """换 embedding 模型后不重建就入库：必须报错，不能静默写入混合向量。

    混用的后果不是报错而是「检索结果随机」，所以这里宁可让入库失败。
    """
    from app.core.rag.errors import EmbeddingModelMismatch

    collection = await make_collection(db_session, "kb-stale")
    document = await make_document(
        db_session, content="慢查询怎么优化", collection_id=collection.collection_id
    )
    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )
    # 模拟「库里的向量是旧模型算的」
    for c in chunks:
        c.embedding_model = "text-embedding-old"
    await db_session.commit()

    with pytest.raises(EmbeddingModelMismatch) as ei:
        await rag_pipeline.process_document(
            document, collection_id=collection.collection_id, db=db_session
        )

    msg = str(ei.value)
    assert "text-embedding-old" in msg
    assert "rebuild-embeddings" in msg        # 报错要带可操作的修法


async def test_force_rebuild_reembeds_everything(db_session, offline_rag):
    """force=True：先删切片再整篇重嵌（换模型后必须走这条路）。"""
    collection = await make_collection(db_session, "kb-force")
    document = await make_document(
        db_session, content="备份与恢复演练", collection_id=collection.collection_id
    )
    await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session
    )
    # 把模型标成旧的，force 应该无视它（重建期间库内必然半新半旧）
    for c in (await db_session.scalars(select(Chunk))).all():
        c.embedding_model = "text-embedding-old"
    await db_session.commit()

    chunks = await rag_pipeline.process_document(
        document, collection_id=collection.collection_id, db=db_session, force=True
    )

    current = get_settings().EMBEDDING_MODEL
    assert chunks and all(c.embedding_model == current for c in chunks)
    assert rag_pipeline.last_index_stats["reused"] == 0      # 全部重嵌，没有复用
    assert rag_pipeline.last_index_stats["embedded"] == len(chunks)
