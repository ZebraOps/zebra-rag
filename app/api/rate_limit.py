"""每用户限流：问答按分钟、入库按小时。

为什么在 RAG 这一层做：一次问答 = 1 次 embedding + 1 次 rerank + 1 次生成，是真花钱的；
一篇长文档入库能一口气打十几次 embedding。没有闸门时，一个写错的 for 循环就能把额度烧光，
而且症状是「账单变高」，不是「服务报错」——这种故障没人会在第一现场想到。

实现取舍：
- **进程内滑动窗口**，不引 Redis：RAG 是单实例单进程（uvicorn 一 worker），
  条目数等于活跃用户数，代价可忽略；多副本部署时要换成 Redis/网关层，这一点写在注释里而不是假装通用。
- **按用户而不是按 IP**：经网关进来时 `request.state.user_id` 是网关校验过的身份；
  本地直连没有它，退回 `X-User-Id`，再退回 `anonymous`（本地联调不该被自己挡住）。
- **0 表示不限制**：允许把限流整体关掉（配置里改 0 即热生效），而不是必须改代码。
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse

# 路径 → 桶名。只拦「花钱」和「写库」的入口，读接口（列表/详情/健康）不限。
_BUCKETS: Tuple[Tuple[str, str], ...] = (
    ("/api/query", "query"),
    ("/api/documents", "ingest"),
    ("/api/collections", "ingest"),
)

_WINDOWS = {"query": 60.0, "ingest": 3600.0}

_lock = threading.Lock()
_hits: Dict[Tuple[str, str], Deque[float]] = defaultdict(deque)


def _bucket_for(path: str) -> str | None:
    for prefix, bucket in _BUCKETS:
        if path.startswith(prefix):
            return bucket
    return None


def _limit_for(bucket: str, settings) -> int:
    return settings.RATE_LIMIT_QUERY_PER_MIN if bucket == "query" else settings.RATE_LIMIT_INGEST_PER_HOUR


def _identity(request: Request) -> str:
    uid = getattr(request.state, "user_id", None)
    if uid:
        return f"user:{uid}"
    header = request.headers.get("X-User-Id")
    if header:
        return f"user:{header}"
    return "anonymous"


def reset() -> None:
    """测试用：清空所有窗口。"""
    with _lock:
        _hits.clear()


async def rate_limit_middleware(request: Request, call_next):
    # 读接口与 GET 一律放行：列表页反复刷新不该被当成滥用
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return await call_next(request)

    bucket = _bucket_for(request.url.path)
    if bucket is None:
        return await call_next(request)

    from app.core.config import get_settings
    limit = _limit_for(bucket, get_settings())

    if limit > 0:
        now = time.monotonic()
        key = (_identity(request), bucket)
        window = _WINDOWS[bucket]
        with _lock:
            q = _hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                retry_after = int(window - (now - q[0])) + 1
                unit = "分钟" if bucket == "query" else "小时"
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                    content={
                        "code": 429,
                        "message": (f"请求过于频繁：每{unit}最多 {limit} 次"
                                    f"（{'问答' if bucket == 'query' else '入库'}），请 {retry_after} 秒后重试"),
                        "retry_after": retry_after,
                    },
                )
            q.append(now)

    return await call_next(request)
