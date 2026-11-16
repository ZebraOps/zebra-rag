"""RAG 领域的显式错误类型。

为什么单独一个文件：这些错误需要被 API 层翻译成**明确的 HTTP 状态码 + 可操作的提示**。
放在 pipeline 里 raise HTTPException 会把 FastAPI 依赖带进核心逻辑（pipeline 也要能在
脚本里跑），所以约定成「核心抛领域异常，main.py 统一转 HTTP」。
"""
from __future__ import annotations


class RagError(RuntimeError):
    """RAG 领域异常基类。"""


class EmbeddingModelMismatch(RagError):
    """库里的向量与当前配置的 embedding 模型不一致。

    这是**必须拦下来**的情况：两个模型产出的向量不在同一个空间，混在一起检索不会报错，
    只会给出随机结果。宁可让入库失败、让用户跑重建脚本，也不能让它悄悄写进去。
    """

    def __init__(self, *, doc_id: int | None, stored: list[str], current: str):
        self.doc_id = doc_id
        self.stored = sorted({m for m in stored if m})
        self.current = current
        where = f"文档 {doc_id} " if doc_id else ""
        super().__init__(
            f"{where}的切片向量由 {', '.join(self.stored) or '(未知模型)'} 生成，"
            f"而当前配置的 embedding 模型是 {current}。"
            "两者不在同一个向量空间，混用会让检索结果变成随机的。"
            "请先跑 `python deploy/scripts/rebuild-embeddings.py` 全量重建（会重新嵌入所有切片），"
            "或把 platform_config 里的 rag.embedding.model 改回原模型。"
        )
