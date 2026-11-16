"""功能开关（平台配置里的 feature.*）。

为什么放在「接口入口」而不是「页面」：页面藏起来只是看不见，接口还是能调；
SRE 的工具（MCP、curl、脚本）不会走页面。要关就关在入口。
"""
from __future__ import annotations

from fastapi import HTTPException

from app.core.config import get_settings


def require_rag_enabled() -> None:
    if not bool(getattr(get_settings(), "FEATURE_RAG_ENABLED", True)):
        raise HTTPException(
            status_code=503,
            detail="知识库已被管理员在「平台设置 → 功能开关」关闭（feature.rag.enabled=false）",
        )
