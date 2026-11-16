"""Rerank：把融合后的候选按「与问题的真实相关性」重排一遍。

为什么需要：向量和关键词都是「召回」手段，判别力有限。同类文档互相抢位时
（问「大表加索引」——MySQL 慢查询和数据库变更规范都在讲索引），两路都给不出高下。
cross-encoder 类 rerank 直接把 (query, passage) 拼起来打一个分，判别力强得多。

实测（百炼 gte-rerank-v2）：
  query「RTO 是估出来的还是测出来的」
  备份与恢复演练片段 0.949 / 告警规则片段 0.063 / MySQL 延迟片段 0.006
排序完全正确，而纯向量把「容量规划」排在前面。

设计取舍：
- **失败就退回原序**，绝不抛错：rerank 是增强，不是前置条件。接口超时/额度用完时
  检索必须照常可用。
- 只对前 N 个候选重排（默认 20），不是全部：cross-encoder 是 O(n) 次模型调用，
  候选太多会把延迟从毫秒级推到秒级。
"""
from __future__ import annotations

import logging
from typing import List, Optional, Sequence

import httpx

from app.models import Chunk

log = logging.getLogger(__name__)

DEFAULT_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
# 单条文档截断长度：rerank 模型输入上限有限，块本来就是几百字，1200 足够覆盖
DOC_CHAR_LIMIT = 1200


async def rerank(
    query: str,
    chunks: Sequence[Chunk],
    api_key: str,
    model: str = "gte-rerank-v2",
    url: str = DEFAULT_URL,
    timeout: float = 8.0,
) -> Optional[List[tuple[Chunk, float]]]:
    """返回按相关性重排的 (chunk, score)；任何失败都返回 None（调用方保持原序）。"""
    if not chunks or not api_key:
        return None
    docs = [(c.content or "")[:DOC_CHAR_LIMIT] for c in chunks]
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "input": {"query": query, "documents": docs},
                    "parameters": {"return_documents": False, "top_n": len(docs)},
                },
            )
        if resp.status_code != 200:
            log.warning("rerank 返回 %s，本轮用融合顺序：%s", resp.status_code, resp.text[:160])
            return None
        results = ((resp.json() or {}).get("output") or {}).get("results") or []
        if not results:
            return None
        out: List[tuple[Chunk, float]] = []
        for item in results:
            idx = item.get("index")
            if not isinstance(idx, int) or idx < 0 or idx >= len(chunks):
                continue
            out.append((chunks[idx], float(item.get("relevance_score") or 0.0)))
        return out or None
    except Exception as exc:                       # noqa: BLE001
        log.warning("rerank 调用失败，本轮用融合顺序：%s", exc)
        return None
