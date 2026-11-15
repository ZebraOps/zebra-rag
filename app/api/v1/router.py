"""
API路由注册
"""
from fastapi import APIRouter

from app.api.v1.endpoints import documents, collections, query, meta

api_router = APIRouter()

# 注册各模块路由
api_router.include_router(documents.router, prefix="/documents", tags=["documents"])
api_router.include_router(collections.router, prefix="/collections", tags=["collections"])
api_router.include_router(query.router, prefix="/query", tags=["query"])
# 路由清单：供 RBAC 同步功能点（多源采集，不再只靠 CICD）
api_router.include_router(meta.router, tags=["meta"])
