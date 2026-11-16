"""
文本分块策略：按文档结构切，而不是按字符数一刀切。

为什么重写：原来的做法先把全文 `re.sub(r'\\s+', ' ', text)` 拍平，再按字符窗口硬切 ——
Markdown 的标题层级、段落、代码块、表格全丢了。后果：
- 一条操作步骤被从中间切断，检索命中后半段却没有前提；
- YAML / shell 代码块被切成两半，模型拿到半截命令；
- 块里没有「这属于哪一节」的信息，问「执行步骤」和问「验证方式」召回的是同一段。

现在的规则（按优先级）：
1. 代码块（``` / ~~~）和表格（`|` 开头的连续行）是**原子单元**，绝不切开；
2. 先按 Markdown 标题切成小节，小节内按空行切段落；
3. 段落仍超长才按句子打包，块之间带 ``chunk_overlap`` 的句子级重叠；
4. 每块前面加「标题路径」前缀（`重启服务 SOP > 执行步骤`），并写进 metadata。
   前缀参与嵌入，等于给这块加了主题标签 —— 查「重启步骤」时标题就能命中。
"""
from __future__ import annotations

import re
from typing import List, Optional

from app.core.config import get_settings

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])\s*")


def _normalize(text: str) -> str:
    """只做不破坏结构的归一化：统一换行、去行尾空白、压缩连续空行。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _is_table_line(line: str) -> bool:
    return line.lstrip().startswith("|")


class StructureChunker:
    """按 Markdown 结构分块；没有标题的纯文本退化为「段落优先」的分块。"""

    def __init__(self, chunk_size: Optional[int] = None, chunk_overlap: Optional[int] = None):
        settings = get_settings()
        # 必须用 is None 判断：0 是合法取值（「不要重叠」）
        self.chunk_size = settings.CHUNK_SIZE if chunk_size is None else chunk_size
        self.chunk_overlap = settings.CHUNK_OVERLAP if chunk_overlap is None else chunk_overlap
        if self.chunk_size < 1:
            raise ValueError("chunk_size 必须 >= 1")
        if self.chunk_overlap < 0:
            raise ValueError("chunk_overlap 不能为负数")

    # ---------------- 对外 ----------------
    def chunk_text(self, text: str, metadata: Optional[dict] = None) -> List[dict]:
        base_meta = dict(metadata or {})
        text = _normalize(text)
        if not text:
            # 空内容必须产出 0 块：写一块空内容进去会白占 top_k，还会把空白拼进上下文
            return []

        sections = self._split_sections(text)
        chunks: List[dict] = []
        for heading_path, body in sections:
            for piece in self._pack(body, heading_path):
                chunks.append({
                    "content": piece["content"],
                    "chunk_index": len(chunks),
                    "metadata": {
                        **base_meta,
                        "heading_path": heading_path,
                        "heading": heading_path.split(" > ")[-1] if heading_path else "",
                    },
                })
        return chunks

    def chunk_markdown(self, markdown_text: str) -> List[dict]:
        """兼容旧接口：Markdown 走同一套结构分块。"""
        return self.chunk_text(markdown_text)

    # ---------------- 结构解析 ----------------
    def _split_sections(self, text: str) -> List[tuple[str, List[str]]]:
        """按标题切小节，返回 [(标题路径, 行列表)]。

        代码块内的 `# 注释` 不是标题 —— 所以在围栏打开期间不识别标题。
        """
        sections: List[tuple[str, List[str]]] = []
        stack: List[tuple[int, str]] = []          # (level, title)
        buf: List[str] = []
        in_fence = False

        def flush() -> None:
            nonlocal buf
            if any(line.strip() for line in buf):
                sections.append((" > ".join(t for _, t in stack), buf))
            buf = []

        for line in text.split("\n"):
            if _FENCE_RE.match(line):
                in_fence = not in_fence
                buf.append(line)
                continue
            m = None if in_fence else _HEADING_RE.match(line)
            if m:
                flush()
                level = len(m.group(1))
                title = m.group(2).strip()
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                buf.append(line)          # 标题本身留在正文里，便于人读
                continue
            buf.append(line)
        flush()
        return sections

    # ---------------- 打包 ----------------
    def _atomic_blocks(self, lines: List[str]) -> List[str]:
        """把行切成「不可再分」的单元：代码块整块、表格整块、普通段落整段。"""
        blocks: List[str] = []
        cur: List[str] = []
        in_fence = False
        table_mode = False

        def push() -> None:
            nonlocal cur
            if cur:
                blocks.append("\n".join(cur).strip("\n"))
            cur = []

        for line in lines:
            fence = _FENCE_RE.match(line)
            if fence and not in_fence:
                push()                          # 围栏前的段落先收
                in_fence, table_mode = True, False
                cur.append(line)
                continue
            if fence and in_fence:
                cur.append(line)                # 围栏闭合 → 整块代码收掉
                in_fence = False
                push()
                continue
            if in_fence:
                cur.append(line)
                continue

            if _is_table_line(line):
                if not table_mode:
                    push()
                    table_mode = True
                cur.append(line)
                continue
            if table_mode:
                table_mode = False
                push()                          # 表格结束，下面的行重新按段落处理

            if not line.strip():
                push()                          # 空行 = 段落边界
                continue
            cur.append(line)
        push()
        return [b for b in blocks if b.strip()]

    def _pack(self, lines: List[str], heading_path: str) -> List[dict]:
        """把一节的原子块打包成 <= chunk_size 的块。"""
        prefix = f"《{heading_path}》\n" if heading_path else ""
        budget = max(self.chunk_size - len(prefix), 80)   # 前缀占位，别把正文挤没

        blocks = self._atomic_blocks(lines)
        # 只有标题行、没有正文的小节（父标题）不产块：那种块全是「## 步骤」四个字，
        # 嵌入出来什么都代表不了，只会白占召回名额
        if all(
            _HEADING_RE.match(b.splitlines()[0]) and len(b.strip().splitlines()) <= 1
            for b in blocks
        ):
            return []
        out: List[dict] = []
        buf: List[str] = []
        buf_len = 0

        def emit() -> None:
            nonlocal buf, buf_len
            if buf:
                body = "\n\n".join(buf).strip()
                if body:
                    out.append({"content": prefix + body})
            buf, buf_len = [], 0

        for block in blocks:
            if len(block) > budget:
                # 单块就超预算：代码块 / 表格整块保留（切开只会更难用），
                # 普通长段落按句子再打包
                emit()
                if block.lstrip().startswith(("```", "~~~")) or _is_table_line(block.split("\n")[0]):
                    out.append({"content": prefix + block})
                else:
                    for piece in self._split_long(block, budget):
                        out.append({"content": prefix + piece})
                continue

            if buf_len + len(block) + (2 if buf else 0) > budget:
                emit()
            buf.append(block)
            buf_len += len(block) + (2 if len(buf) > 1 else 0)

        emit()
        return out

    def _split_long(self, text: str, budget: int) -> List[str]:
        """普通长段落按句子打包，块之间带句子级重叠。"""
        sentences = [s for s in _SENT_SPLIT_RE.split(text) if s.strip()]
        if len(sentences) <= 1:
            return [text[i:i + budget] for i in range(0, len(text), budget)]

        pieces: List[str] = []
        cur: List[str] = []
        cur_len = 0
        for sent in sentences:
            if cur_len + len(sent) > budget and cur:
                pieces.append("".join(cur).strip())
                # 重叠：把上一块最后 1~2 句带进下一块（不超过 overlap 预算）
                overlap: List[str] = []
                olen = 0
                for prev in reversed(cur):
                    if olen + len(prev) > self.chunk_overlap:
                        break
                    overlap.insert(0, prev)
                    olen += len(prev)
                cur, cur_len = overlap, olen
            cur.append(sent)
            cur_len += len(sent)
        if cur:
            pieces.append("".join(cur).strip())
        return [p for p in pieces if p]


# 兼容旧名字：pipeline 里 import 的是 TextChunker
TextChunker = StructureChunker

_text_chunker: Optional[StructureChunker] = None


def get_text_chunker() -> StructureChunker:
    """获取分块器单例"""
    global _text_chunker
    if _text_chunker is None:
        _text_chunker = StructureChunker()
    return _text_chunker
