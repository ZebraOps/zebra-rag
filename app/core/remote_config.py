"""平台配置热加载（30 秒一次）—— 让「改配置不用重启」成真。

设计取舍：
- **后台线程 + 短超时**：控制面挂了也不能拖慢问答。3 秒超时，失败就保留上一份值。
- **文件/环境变量是兜底**：拉不到配置时服务照常工作（`source=file`），
  这样控制面维护不会变成全平台不可用。
- **覆盖而不是重建 Settings**：`get_settings()` 是模块级单例，很多地方拿过引用，
  重建单例会让旧引用继续用老值 —— 只能改它身上的字段。
- 消费方（embedding / llm_client）必须**每次调用现读** settings，不能在 `__init__` 里存一份，
  否则热加载只是改了单例、行为不变。
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

INTERVAL = float(os.environ.get("ZEBRA_CONFIG_REFRESH_SECONDS", "30"))
URL = os.environ.get("ZEBRA_SETTINGS_URL", "http://127.0.0.1:4125/internal/settings/effective")

# 平台 key → Settings 字段名
KEY_MAP: dict[str, str] = {
    "rag.llm.endpoint": "LLM_API_ENDPOINT",
    "rag.llm.model": "LLM_MODEL",
    "rag.llm.api_key": "OPENAI_API_KEY",
    "rag.embedding.api_base": "OPENAI_API_BASE",
    "rag.embedding.model": "EMBEDDING_MODEL",
    "rag.embedding.dim": "EMBEDDING_DIM",
    "rag.rerank.model": "RERANK_MODEL",
    "rag.rerank.enabled": "RERANK_ENABLED",
    "rag.min_score": "MIN_SCORE",
    "rag.top_k": "TOP_K",
    "rag.llm.temperature": "LLM_TEMPERATURE",
    "rag.llm.max_tokens": "LLM_MAX_TOKENS",
    "rag.chunk_size": "CHUNK_SIZE",
    "rag.chunk_overlap": "CHUNK_OVERLAP",
    "rag.upload.max_mb": "UPLOAD_MAX_MB",
    "rag.upload.max_zip_entries": "UPLOAD_MAX_ZIP_ENTRIES",
    "feature.rag.enabled": "FEATURE_RAG_ENABLED",
    "rag.version_keep": "VERSION_KEEP",
    "rag.rate_limit.query_per_min": "RATE_LIMIT_QUERY_PER_MIN",
    "rag.rate_limit.ingest_per_hour": "RATE_LIMIT_INGEST_PER_HOUR",
}

_state = {"version": 0, "source": "file", "last_ok": 0.0, "last_error": ""}
_lock = threading.Lock()
_started = threading.Event()


def snapshot() -> dict[str, Any]:
    """给 /health 用：页面/运维能看到「服务到底用的是文件还是平台配置」。"""
    with _lock:
        return dict(_state)


def _apply(values: dict[str, Any], version: int) -> None:
    from app.core.config import get_settings

    settings = get_settings()
    applied = 0
    for key, field in KEY_MAP.items():
        if key not in values:
            continue
        raw = values[key]
        if raw is None or raw == "":
            continue
        current = getattr(settings, field, None)
        try:
            if isinstance(current, bool):
                # bool 必须单独处理：bool("false") 是 True，
                # 直接按字符串赋值会让「关掉开关」变成「一直开着」（实测踩过）
                value = str(raw).strip().lower() in ("1", "true", "yes", "on")
            elif isinstance(current, (int, float)):
                value = type(current)(raw)
            else:
                value = str(raw)
        except (TypeError, ValueError):
            logger.warning("平台配置 %s=%r 与字段 %s 类型不符，忽略该项", key, raw, field)
            continue
        if value != current:
            setattr(settings, field, value)
            applied += 1
    with _lock:
        _state.update(version=version, source="platform", last_ok=time.time(), last_error="")
    if applied:
        logger.info("平台配置已生效：%d 项变更（version=%s）", applied, version)


def _fetch_once() -> None:
    token = os.environ.get("ZEBRA_INTERNAL_TOKEN")
    if not token:
        with _lock:
            _state.update(source="file", last_error="未配置 ZEBRA_INTERNAL_TOKEN")
        return
    try:
        import httpx

        resp = httpx.get(URL, params={"service": "rag"},
                         headers={"X-Internal-Token": token}, timeout=3.0)
        if resp.status_code != 200:
            with _lock:
                _state.update(last_error=f"HTTP {resp.status_code}")
            return
        payload = resp.json()
        _apply(payload.get("values") or {}, int(payload.get("version") or 0))
    except Exception as exc:                      # noqa: BLE001 - 任何一种失败都只记录，不影响主流程
        with _lock:
            _state.update(last_error=f"{type(exc).__name__}: {exc}"[:200])
        logger.debug("拉取平台配置失败（继续用当前值）：%s", exc)


def _loop() -> None:
    while True:
        _fetch_once()
        time.sleep(INTERVAL)


def start() -> None:
    """幂等启动：首次调用拉一次（同步，最多 3 秒），然后起后台线程。"""
    if _started.is_set():
        return
    _started.set()
    _fetch_once()
    threading.Thread(target=_loop, name="platform-config-refresh", daemon=True).start()
