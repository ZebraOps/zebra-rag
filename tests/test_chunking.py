"""结构分块器的单元测试（不碰 DB / 网络）。

断言的契约（2026-11 重构为 StructureChunker 之后）：

1. 空 / 纯空白正文 → 0 块；
2. 每块长度 ≤ chunk_size（《标题路径》前缀也吃预算）；
3. 顺序与 chunk_index 一致，**不丢字**（允许不超过 chunk_overlap 的重复）；
4. 有标题时 metadata 带 heading_path / heading；没有标题**不塞空键**；
5. 代码块、表格整块不拆；
6. 只有标题、没有正文的父标题小节不产块。

历史包袱：2026-11 之前的断言全是「按固定窗口切」的几何断言（起点 0/40/80、
长度必须恰好 [50,50,40]），换结构分块后这些数字不再成立，且它们本来也没守住
任何业务不变量。现在断言的是「不丢字 / 不超长 / 结构不破」。
"""
import pytest

from app.core.rag.chunking import TextChunker


def _merge(contents, max_overlap):
    """按「不超过 max_overlap 的真实重合」把分块拼回原文。

    必须给上限：语料重复度高时（"超时"×50），无限定重合会匹配到一段假的长重合，
    把正文吞掉一大截（实测吞掉 196 字）。
    """
    out = contents[0]
    for content in contents[1:]:
        k = min(len(out), len(content), max_overlap)
        while k > 0 and not out.endswith(content[:k]):
            k -= 1
        out += content[k:]
    return out


def test_blank_text_yields_no_chunks():
    assert TextChunker(chunk_size=50, chunk_overlap=5).chunk_text("   \n\t ") == []
    assert TextChunker().chunk_text("") == []
    assert TextChunker().chunk_text("\n\n\n") == []


def test_short_text_returns_exactly_one_chunk():
    chunks = TextChunker(chunk_size=100, chunk_overlap=10).chunk_text(
        "MySQL 主从延迟排查", metadata={"doc_id": 7}
    )

    assert len(chunks) == 1
    assert chunks[0] == {
        "content": "MySQL 主从延迟排查",
        "chunk_index": 0,
        "metadata": {"doc_id": 7},
    }


def test_short_text_without_metadata_gets_empty_dict():
    chunks = TextChunker(chunk_size=100, chunk_overlap=10).chunk_text("redis timeout")

    assert len(chunks) == 1
    assert chunks[0]["metadata"] == {}


def test_paragraph_breaks_are_preserved():
    """空行是结构信息，不能拍平：拍平之后「步骤」和「注意」会粘成一坨。"""
    chunks = TextChunker(chunk_size=500, chunk_overlap=0).chunk_text(
        "第一段\n\n第二段"
    )

    assert len(chunks) == 1
    assert "第一段" in chunks[0]["content"] and "第二段" in chunks[0]["content"]
    assert "\n\n" in chunks[0]["content"]


def test_chunk_never_exceeds_chunk_size():
    """G3 的原始意图仍然守：单块长度必须 ≤ chunk_size（前缀也吃预算）。"""
    text = "A" * (500 * 3)
    for size in (60, 120, 500):
        contents = [c["content"] for c in TextChunker(chunk_size=size, chunk_overlap=0).chunk_text(text)]
        assert contents, "不该产出 0 块"
        assert all(len(c) <= size for c in contents), (size, [len(c) for c in contents])


def test_long_text_is_split_and_reassembles_to_original():
    # 用**非周期**文本：周期文本（如 "abcdefghij"×12）会让「去重叠」误判出假重合，
    # 断言失败却跟实现无关（踩过一次）。
    text = "".join(chr(0x4E00 + i) for i in range(120))
    contents = [
        c["content"] for c in TextChunker(chunk_size=50, chunk_overlap=10).chunk_text(text)
    ]

    assert len(contents) > 1
    assert all(len(c) <= 50 for c in contents)
    assert _merge(contents, 10) == text


def test_chinese_text_is_cut_on_character_boundaries():
    text = "数据库连接池耗尽导致请求超时" * 8
    chunks = TextChunker(chunk_size=50, chunk_overlap=10).chunk_text(text)
    contents = [c["content"] for c in chunks]

    assert len(contents) > 1
    assert _merge(contents, 10) == text
    for content in contents:
        assert "\ufffd" not in content            # 没有切坏的码位
        assert all("\u4e00" <= ch <= "\u9fff" for ch in content)


def test_every_chunk_carries_the_same_metadata():
    metadata = {"doc_id": 3, "title": "SOP"}
    chunks = TextChunker(chunk_size=20, chunk_overlap=5).chunk_text("x" * 55, metadata=metadata)

    assert len(chunks) > 1
    assert all(chunk["metadata"] == metadata for chunk in chunks)


def test_overlap_never_exceeds_configured_value():
    text = "".join(f"步骤{i}。" for i in range(120))
    contents = [
        c["content"] for c in TextChunker(chunk_size=120, chunk_overlap=10).chunk_text(text)
    ]

    for prev, nxt in zip(contents, contents[1:]):
        shared = 0
        for k in range(min(len(prev), len(nxt)), 0, -1):
            if prev.endswith(nxt[:k]):
                shared = k
                break
        assert shared <= 10, f"重叠 {shared} 超过配置的 10：{prev[-20:]!r} / {nxt[:20]!r}"


def test_explicit_zero_overlap_is_respected():
    """G2 已修：显式 chunk_overlap=0 必须生效，不能被默认值顶掉。"""
    chunker = TextChunker(chunk_size=20, chunk_overlap=0)

    assert chunker.chunk_overlap == 0

    contents = [
        c["content"] for c in chunker.chunk_text("".join(chr(ord("a") + i % 26) for i in range(50)))
    ]
    assert "".join(contents) == "".join(chr(ord("a") + i % 26) for i in range(50))


def test_explicit_chunk_size_is_respected_and_invalid_rejected():
    assert TextChunker(chunk_size=15).chunk_size == 15
    with pytest.raises(ValueError):
        TextChunker(chunk_size=0)
    with pytest.raises(ValueError):
        TextChunker(chunk_overlap=-1)


def test_overlap_larger_than_chunk_size_does_not_loop_forever():
    """overlap >= chunk_size：必须仍然推进，不能死循环。"""
    contents = [
        c["content"]
        for c in TextChunker(chunk_size=10, chunk_overlap=20).chunk_text(
            "".join(chr(ord("a") + i % 26) for i in range(60))
        )
    ]

    assert len(contents) >= 2
    assert "".join(contents) != ""


def test_markdown_heading_becomes_heading_path():
    chunks = TextChunker(chunk_size=200).chunk_text("# A\n\n## B\n正文内容\n")

    assert len(chunks) == 1
    assert chunks[0]["metadata"]["heading_path"] == "A > B"
    assert chunks[0]["metadata"]["heading"] == "B"
    # 前缀参与嵌入：查「B 的正文」时标题本身就能命中
    assert chunks[0]["content"].startswith("《A > B》")


def test_markdown_without_heading_has_no_heading_keys():
    """老实现塞 {"section": "未命名章节"}，新实现不塞空键 —— 空字符串会被当成「有章节」。"""
    chunks = TextChunker(chunk_size=100, chunk_overlap=5).chunk_text("没有任何标题的内容")

    assert len(chunks) == 1
    assert "heading_path" not in chunks[0]["metadata"]
    assert "heading" not in chunks[0]["metadata"]
    assert not chunks[0]["content"].startswith("《")


def test_heading_only_section_produces_no_chunk():
    """父标题小节全是标题行：嵌出来什么都代表不了，只会白占召回名额。"""
    chunks = TextChunker(chunk_size=200).chunk_text("# 一级标题\n\n## 二级标题\n")

    assert chunks == []


def test_code_block_is_kept_whole():
    text = (
        "# 重启步骤\n\n"
        "```bash\nkubectl rollout restart deploy/zebra-api -n zebra\nkubectl get pods -n zebra\n```\n\n"
        "执行完看 Pod 是否 Ready。\n"
    )
    chunks = TextChunker(chunk_size=60, chunk_overlap=0).chunk_text(text)

    code_chunks = [c for c in chunks if "kubectl rollout restart" in c["content"]]
    assert len(code_chunks) == 1
    # 整块保留：开头的 ``` 和结尾的 ``` 在同一块里
    assert code_chunks[0]["content"].count("```") == 2


def test_table_is_kept_whole():
    text = "# 参数\n\n| 参数 | 默认 |\n|---|---|\n| timeout | 30s |\n| retries | 3 |\n"
    chunks = TextChunker(chunk_size=40, chunk_overlap=0).chunk_text(text)

    table_chunks = [c for c in chunks if "| timeout |" in c["content"]]
    assert len(table_chunks) == 1
    assert "| retries |" in table_chunks[0]["content"]


def test_markdown_alias_still_works():
    """chunk_markdown 是旧接口，pipeline / 外部脚本还在用。"""
    chunks = TextChunker(chunk_size=200).chunk_markdown("# A\n\n正文\n")

    assert len(chunks) == 1
    assert chunks[0]["metadata"]["heading_path"] == "A"
