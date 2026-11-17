"""
API路由注册
"""
from fastapi import APIRouter

from app.api.v1.endpoints import documents, collections, query, meta, upload, chunks, debug_search, feedback, metrics

api_router = APIRouter()

# 注册各模块路由
api_router.include_router(documents.router, prefix="/documents", tags=["documents"])
# 上传解析：/api/documents/upload（PDF/MD/TXT/DOCX → 文本 → 切片入库）
api_router.include_router(upload.router, prefix="/documents", tags=["upload"])
api_router.include_router(collections.router, prefix="/collections", tags=["collections"])
api_router.include_router(query.router, prefix="/query", tags=["query"])
api_router.include_router(feedback.router, prefix="/query", tags=["feedback"])
# 质量看板：按天聚合拒答率 / top1 / 耗时，用来判断「答得越来越差了吗」
api_router.include_router(metrics.router, prefix="/metrics", tags=["metrics"])
# 路由清单：供 RBAC 同步功能点（多源采集，不再只靠 CICD）
api_router.include_router(meta.router, tags=["meta"])
# 切片预览 / ZIP 批量导入（P3）
api_router.include_router(chunks.router, tags=["chunks"])
# 召回调试：只检索不生成（调 top_k / 看相似度）
api_router.include_router(debug_search.router, tags=["debug"])
