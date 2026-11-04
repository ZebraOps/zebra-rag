"""Unit tests for app.core.rag.chunking.TextChunker (no DB, no network)."""
import pytest

from app.core.rag.chunking import TextChunker


def _reassemble(contents, overlap):
    """按 overlap 把分块拼回原文（G1 修好后分块之间会共享字符）。"""
    out = contents[0]
    for content in contents[1:]:
        out += content[overlap:]
    return out


def test_short_text_returns_exactly_one_chunk():
    chunker = TextChunker(chunk_size=100, chunk_overlap=10)

    chunks = chunker.chunk_text("MySQL 主从延迟排查", metadata={"doc_id": 7})

    assert len(chunks) == 1
    assert chunks[0] == {
        "content": "MySQL 主从延迟排查",
        "chunk_index": 0,
        "metadata": {"doc_id": 7},
    }


def test_short_text_without_metadata_gets_empty_dict():
    chunker = TextChunker(chunk_size=100, chunk_overlap=10)

    chunks = chunker.chunk_text("redis timeout")

    assert len(chunks) == 1
    assert chunks[0]["metadata"] == {}


def test_whitespace_is_normalised_before_chunking():
    chunker = TextChunker(chunk_size=100, chunk_overlap=10)

    chunks = chunker.chunk_text("kafka   consumer\n\nlag\ttoo  high")

    assert chunks[0]["content"] == "kafka consumer lag too high"


def test_long_text_is_split_and_reassembles_to_original():
    text = "abcdefghij" * 12  # 120 chars, no sentence terminator
    chunker = TextChunker(chunk_size=50, chunk_overlap=10)

    contents = [chunk["content"] for chunk in chunker.chunk_text(text)]

    # 120 字符 / 每块 50 / 重叠 10 → 起点 0、40、80，长度 50/50/40
    assert [len(c) for c in contents] == [50, 50, 40]
    assert _reassemble(contents, 10) == text


def test_chinese_text_is_cut_on_character_boundaries():
    text = "数据库连接池耗尽导致请求超时" * 8  # 14 chars * 8 = 112 chars
    chunker = TextChunker(chunk_size=50, chunk_overlap=10)

    contents = [chunk["content"] for chunk in chunker.chunk_text(text)]

    assert [len(c) for c in contents] == [50, 50, 32]
    assert contents == [text[0:50], text[40:90], text[80:112]]
    assert _reassemble(contents, 10) == text
    # no replacement characters / broken code points
    for content in contents:
        assert "\ufffd" not in content
        assert all("\u4e00" <= char <= "\u9fff" for char in content)


def test_every_chunk_carries_the_same_metadata():
    chunker = TextChunker(chunk_size=20, chunk_overlap=5)
    metadata = {"doc_id": 3, "title": "SOP"}

    chunks = chunker.chunk_text("x" * 55, metadata=metadata)

    assert len(chunks) == 4
    assert all(chunk["metadata"] == metadata for chunk in chunks)


def test_chunk_overlap_is_applied():
    """G1 已修：相邻分块必须共享 overlap 个字符。

    原实现 ``start = end - overlap`` 后面紧跟 ``if start < end: start = end``，
    因为 overlap > 0 时条件恒真，重叠每次都被抹掉 —— 配置项存在但完全无效。
    """
    text = "".join(chr(ord("a") + i % 26) for i in range(60))
    chunker = TextChunker(chunk_size=20, chunk_overlap=5)

    contents = [chunk["content"] for chunk in chunker.chunk_text(text)]

    assert len(contents) == 4
    assert contents[0] == text[0:20]
    for prev, nxt in zip(contents, contents[1:]):
        assert nxt.startswith(prev[-5:]), f"相邻分块没有共享 5 个字符：{prev!r} / {nxt!r}"


def test_chunk_overlap_larger_than_chunk_size_does_not_loop_forever():
    """overlap >= chunk_size 时的保护：必须仍然推进，不能死循环。"""
    text = "".join(chr(ord("a") + i % 26) for i in range(60))
    chunker = TextChunker(chunk_size=10, chunk_overlap=20)

    contents = [chunk["content"] for chunk in chunker.chunk_text(text)]

    assert len(contents) >= 2
    assert "".join(contents) != ""


def test_zero_overlap_constructor_argument_is_replaced_by_default():
    """Documents the CURRENT behaviour.

    BUG (see report): ``chunk_overlap or settings.CHUNK_OVERLAP`` treats 0 as
    "not provided", so an explicit ``chunk_overlap=0`` silently becomes the
    default (50).
    """
    chunker = TextChunker(chunk_size=20, chunk_overlap=0)

    assert chunker.chunk_overlap == 50


def test_sentence_boundary_search_can_exceed_chunk_size():
    """Documents the CURRENT behaviour.

    BUG (see report): the boundary lookup only searches *forward* (up to 50
    chars) from ``start + chunk_size``, so a single chunk can be up to
    chunk_size + 50 characters long.
    """
    text = "A" * 10 + "B" * 12 + "。"
    chunker = TextChunker(chunk_size=10, chunk_overlap=5)

    chunks = chunker.chunk_text(text)

    assert len(chunks) == 1
    assert chunks[0]["content"] == text
    assert len(chunks[0]["content"]) == 23 > chunker.chunk_size


def test_blank_text_yields_one_empty_chunk():
    """Documents the CURRENT behaviour.

    BUG (see report): whitespace-only/empty content produces a single chunk
    with ``content == ""`` instead of zero chunks.
    """
    chunker = TextChunker(chunk_size=50, chunk_overlap=5)

    chunks = chunker.chunk_text("   \n\t ")

    assert len(chunks) == 1
    assert chunks[0]["content"] == ""
    assert chunks[0]["chunk_index"] == 0


def test_markdown_sections_are_split_by_heading():
    markdown = "# 概述\n短内容\n## 详情\n" + "细节。" * 15
    chunker = TextChunker(chunk_size=30, chunk_overlap=5)

    chunks = chunker.chunk_markdown(markdown)

    assert chunks[0]["content"] == "# 概述\n短内容"
    assert chunks[0]["metadata"] == {"section": "概述"}
    assert chunks[0]["chunk_index"] == 0
    assert [chunk["chunk_index"] for chunk in chunks] == list(range(len(chunks)))
    assert [chunk["metadata"]["section"] for chunk in chunks][1:] == ["详情"] * (
        len(chunks) - 1
    )
    # the long section was split into several chunks
    assert len(chunks) >= 2
    long_section = _reassemble([chunk["content"] for chunk in chunks[1:]], 5)
    # chunk_text collapses whitespace, so the heading newline becomes a space
    assert long_section == "## 详情 " + "细节。" * 15


def test_markdown_without_heading_uses_placeholder_section():
    chunker = TextChunker(chunk_size=100, chunk_overlap=5)

    chunks = chunker.chunk_markdown("没有任何标题的内容")

    assert len(chunks) == 1
    assert chunks[0]["metadata"] == {"section": "未命名章节"}
