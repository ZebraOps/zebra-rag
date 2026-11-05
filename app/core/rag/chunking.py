"""
文本分块策略
将长文档分割为适合嵌入的小块
"""
from typing import List, Optional
import re

from app.core.config import get_settings


class TextChunker:
    """文本分块器"""

    def __init__(
        self,
        chunk_size: int = None,
        chunk_overlap: int = None
    ):
        settings = get_settings()
        # 必须用 is None 判断：0 是合法取值（「不要重叠」「不额外留白」），
        # 原来的 `chunk_overlap or settings.CHUNK_OVERLAP` 把 0 当成「没传」，
        # 显式传 chunk_overlap=0 会被静默替换成默认值 50。
        self.chunk_size = settings.CHUNK_SIZE if chunk_size is None else chunk_size
        self.chunk_overlap = settings.CHUNK_OVERLAP if chunk_overlap is None else chunk_overlap

        if self.chunk_size < 1:
            raise ValueError("chunk_size 必须 >= 1")
        if self.chunk_overlap < 0:
            raise ValueError("chunk_overlap 不能为负数")

    def chunk_text(
        self,
        text: str,
        metadata: Optional[dict] = None
    ) -> List[dict]:
        """
        智能文本分块

        Args:
            text: 输入文本
            metadata: 元数据（可选）

        Returns:
            分块列表，每个分块包含：
            - content: 分块内容
            - chunk_index: 分块序号
            - metadata: 元数据
        """
        # 预处理：去除多余空格
        text = re.sub(r'\s+', ' ', text).strip()

        # 空 / 纯空白内容必须产出 0 块。原来的写法会让空串走「短文本」分支，
        # 返回一个 content=="" 的块，被 process_document 原样写进 chunks 表，
        # 检索时白占名额、还会把空内容拼进 LLM 上下文。
        if not text:
            return []

        # 如果文本较短，直接返回
        if len(text) <= self.chunk_size:
            return [{
                "content": text,
                "chunk_index": 0,
                "metadata": metadata or {}
            }]

        chunks = []
        start = 0
        chunk_index = 0

        while start < len(text):
            # 计算分块结束位置
            end = start + self.chunk_size

            ended = end >= len(text)
            if ended:
                # 最后一块直接吃到结尾：加了重叠之后收尾位置会比原文末尾早 overlap 个字符，
                # 不特判就会多出一块「整块都是重叠」的尾巴，检索时白占名额。
                end = len(text)
            else:
                # 在当前块内往前找最近的句子结束符（不越过 chunk_size）
                boundary = self._find_sentence_boundary(text, start, end)
                if boundary:
                    end = boundary

            # 提取分块内容
            chunk_content = text[start:end].strip()

            if chunk_content:
                chunks.append({
                    "content": chunk_content,
                    "chunk_index": chunk_index,
                    "metadata": metadata or {}
                })
                chunk_index += 1

            # 下一块的起始位置（考虑重叠）
            # 原来的写法是 start = end - overlap 后面紧跟 if start < end: start = end，
            # 因为 overlap > 0 时 start 恒小于 end，重叠每次都被抹掉 → 分块之间一个字符都不共享。
            # 这里改成：重叠生效，但必须保证向前推进，否则 overlap >= chunk_size 时会死循环。
            # 注意：要用边界调整之后的 end 判断，不能用循环开头那个 ended，
            # 否则「句子边界把 end 推到了末尾」的情况仍会多出一块纯重叠尾巴。
            if end >= len(text):
                break
            next_start = end - self.chunk_overlap
            start = next_start if next_start > start else end

        return chunks

    def _find_sentence_boundary(self, text: str, start: int, end: int) -> Optional[int]:
        """
        在当前块内查找句子边界

        原实现是从 ``start + chunk_size`` **向后**再找 50 个字符，切点可以落在
        chunk_size 之外，单块最长能到 chunk_size + 50 —— 配了分块大小却等于没上限。
        现在只在 ``[start, end)`` 这一段里从后往前找，切点必然 <= chunk_size。

        Args:
            text: 文本
            start: 块起始位置
            end: 块的理论结束位置（start + chunk_size）

        Returns:
            边界位置（含句子结束符）；不采用时返回 None（调用方按 end 硬切）
        """
        window = text[start:end]
        boundary = None
        for match in re.finditer(r'[。！？\n]', window):
            boundary = match.end()

        if boundary is None:
            return None

        # 边界落在块的前半段时不采用：一句话很短、后面是很长的无标点文本时，
        # 会在开头切出大量一两个字的碎块，比硬切更难检索。
        if boundary < len(window) * 0.5:
            return None

        return start + boundary

    def chunk_markdown(self, markdown_text: str) -> List[dict]:
        """
        Markdown文档专用分块策略

        Args:
            markdown_text: Markdown文本

        Returns:
            分块列表
        """
        # 按标题分割
        sections = re.split(r'\n(?=#+)', markdown_text)

        chunks = []
        chunk_index = 0

        for section in sections:
            section = section.strip()
            if not section:
                continue

            # 提取标题作为元数据
            title_match = re.match(r'^#+\s*(.+)', section)
            title = title_match.group(1) if title_match else "未命名章节"

            # 如果章节过长，进一步分块
            if len(section) > self.chunk_size:
                section_chunks = self.chunk_text(
                    section,
                    metadata={"section": title}
                )
                for chunk in section_chunks:
                    chunk["chunk_index"] = chunk_index
                    chunks.append(chunk)
                    chunk_index += 1
            else:
                chunks.append({
                    "content": section,
                    "chunk_index": chunk_index,
                    "metadata": {"section": title}
                })
                chunk_index += 1

        return chunks


# 全局分块器实例（延迟初始化）
_text_chunker: Optional[TextChunker] = None


def get_text_chunker() -> TextChunker:
    """获取分块器单例"""
    global _text_chunker
    if _text_chunker is None:
        _text_chunker = TextChunker()
    return _text_chunker