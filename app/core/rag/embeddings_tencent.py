"""
腾讯CodingPlan向量嵌入服务
支持glm-5模型
"""
import asyncio
from typing import List
import httpx
import logging

from app.core.config import get_settings

logger = logging.getLogger(__name__)


# 百炼 text-embedding-v4 的硬限制：单次请求最多 10 条
API_MAX_BATCH = 10


class TencentEmbeddingService:
    """腾讯CodingPlan嵌入服务"""

    def __init__(self):
        # 只存批次大小；地址/模型/key 在每次请求时现读（平台配置热加载要能生效）
        self.batch_size = get_settings().EMBEDDING_BATCH_SIZE

    async def embed_text(self, text: str) -> List[float]:
        """
        单个文本嵌入

        Args:
            text: 输入文本

        Returns:
            嵌入向量
        """
        embeddings = await self.embed_batch([text])
        return embeddings[0] if embeddings else []

    async def embed_batch(self, texts: List[str], batch_size: int = None) -> List[List[float]]:
        """
        批量文本嵌入

        Args:
            texts: 文本列表
            batch_size: 批次大小

        Returns:
            嵌入向量列表
        """
        s = get_settings()          # 每批读一次：改了平台配置下一批就用新值
        api_key, api_base, model = s.OPENAI_API_KEY, s.OPENAI_API_BASE, s.EMBEDDING_MODEL
        dim = getattr(s, "EMBEDDING_DIM", 0) or 0

        if batch_size is None:
            batch_size = self.batch_size
        # 百炼 embedding 接口单次请求最多 10 条文本、单条 ≤ 8192 token。
        # 配置里写 100 也不会生效——只是把 400 推迟到第一次真嵌入时才暴露。
        batch_size = max(1, min(int(batch_size or 10), API_MAX_BATCH))

        all_embeddings = []

        async with httpx.AsyncClient(timeout=60.0) as client:
            # 分批处理
            for i in range(0, len(texts), batch_size):
                batch = texts[i:i + batch_size]

                try:
                    # 调用腾讯API
                    response = await client.post(
                        f"{api_base}/embeddings",
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json"
                        },
                        json={
                            "model": model,
                            "input": batch,
                            **({"dimensions": dim} if dim else {})
                        }
                    )

                    if response.status_code == 200:
                        data = response.json()
                        batch_embeddings = [item['embedding'] for item in data['data']]
                        all_embeddings.extend(batch_embeddings)
                        logger.info(f"✅ 嵌入成功: 批次 {i//batch_size + 1}, 数量 {len(batch)}")
                    else:
                        logger.error(f"❌ 嵌入失败: {response.status_code} - {response.text}")
                        # 以前这里塞零向量兜底：检索永远召回不到，但不报错，
                        # 表现成「文档录进去了搜不到」，是最难查的一类假象。直接抛。
                        raise RuntimeError(
                            f"嵌入接口失败 {response.status_code}: {response.text[:200]}"
                        )

                    # 避免API限流
                    if i + batch_size < len(texts):
                        await asyncio.sleep(0.5)

                except Exception as e:
                    # 绝不零向量兜底：零向量永远召不回，但接口 200、日志一行 warning，
                    # 表现成「文档录进去了搜不到」——最难查的一类假象。
                    logger.error("❌ 嵌入异常: %s", e)
                    raise

        return all_embeddings

    async def embed_query(self, query: str) -> List[float]:
        """
        查询文本嵌入

        Args:
            query: 查询文本

        Returns:
            嵌入向量
        """
        return await self.embed_text(query)


# OpenAI兼容的服务（使用相同的API接口）
class OpenAICompatibleEmbeddingService(TencentEmbeddingService):
    """OpenAI兼容的嵌入服务（统一接口）"""
    pass


# 全局嵌入服务实例
embedding_service: TencentEmbeddingService = None


def get_embedding_service() -> TencentEmbeddingService:
    """获取嵌入服务实例"""
    global embedding_service
    if embedding_service is None:
        embedding_service = TencentEmbeddingService()
    return embedding_service
