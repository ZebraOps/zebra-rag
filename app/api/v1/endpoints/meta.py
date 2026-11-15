"""路由清单：给 RBAC 的「同步功能点」用。

CICD 侧早就有 `GET /api/meta/routes`（从 gin 的 Routes() 反射）。平台同步脚本原来只读
CICD 一家，于是 RAG 的接口永远进不了 `functions` 表 —— 表现为「知识库页面对超管能用，
普通用户一律 403，且授权时找不到这些功能点」。

这里补同一个形状的端点，让同步脚本可以多源采集：

    [{"func_name": "rag 创建 documents", "uri": "/rag/documents",
      "method_type": "POST", "group_name": "rag:documents"}]

URI 用**网关侧**形态（`/rag/...`）：网关是按网关路径匹配功能点的，本服务自己收到的是 `/api/...`，
所以这里按 rewrite 规则反推。
"""
from typing import Any, Dict, List

from fastapi import APIRouter

from app.schemas import ResponseModel

router = APIRouter()

# 不进权限体系的路由
_SKIP_PREFIXES = ("/docs", "/redoc", "/openapi.json", "/health")
_SKIP_URI = {"/api/meta/routes"}


def _group_of(uri: str) -> str:
    parts = [p for p in uri.strip("/").split("/") if p and p != "api"]
    return f"rag:{parts[0]}" if parts else "rag"


def _func_name_of(method: str, uri: str) -> str:
    """可读且唯一（functions.func_name 有唯一约束，所以带方法与完整尾巴）。"""
    tail = uri.replace("/api/", "")
    action = {"GET": "查询", "POST": "创建", "PUT": "更新", "PATCH": "更新", "DELETE": "删除"}.get(
        method.upper(), method.upper()
    )
    return f"rag {action} {tail}"


@router.get("/meta/routes", response_model=ResponseModel[List[Dict[str, Any]]])
async def meta_routes() -> Any:
    """列出本服务业务路由（供 RBAC 同步功能点）。"""
    from app.main import app  # 延迟导入，避免循环引用

    items: List[Dict[str, Any]] = []
    for r in app.routes:
        path = getattr(r, "path", "") or ""
        if not path.startswith("/api"):
            continue
        if any(path.startswith(p) for p in _SKIP_PREFIXES):
            continue
        if path in _SKIP_URI:
            continue
        for m in sorted(getattr(r, "methods", set()) or []):
            if m in ("HEAD", "OPTIONS"):
                continue
            items.append({
                "func_name": _func_name_of(m, path),
                "uri": "/rag" + path[len("/api"):],
                "method_type": m,
                "group_name": _group_of(path),
            })
    items.sort(key=lambda x: (x["uri"], x["method_type"]))
    return ResponseModel(data=items, message="ok")
