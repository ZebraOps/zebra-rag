"""
文档相关Schema
"""
from datetime import datetime
from typing import Optional, List

from pydantic import BaseModel, Field


# ===== Collection Schemas =====
class CollectionCreate(BaseModel):
    """创建集合"""

    name: str = Field(..., max_length=100)
    description: Optional[str] = None
    embedding_model: str = "text-embedding-3-small"
    chunk_size: int = 500
    chunk_overlap: int = 50


class CollectionUpdate(BaseModel):
    """更新集合"""

    name: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = None
    embedding_model: Optional[str] = None
    chunk_size: Optional[int] = None
    chunk_overlap: Optional[int] = None


class CollectionResponse(BaseModel):
    """集合响应"""

    collection_id: int
    name: str
    description: Optional[str] = None
    embedding_model: str
    chunk_size: int
    chunk_overlap: int
    org_id: Optional[int] = None
    created_by: Optional[int] = None
    ctime: datetime
    # 改了 chunk_size / overlap / embedding_model 时，这里带重切结果：
    # {"documents": N, "rechunked": M, "skipped_reason": "..."}
    rechunked: Optional[dict] = None

    model_config = {"from_attributes": True}


# ===== Document Schemas =====
class DocumentCreate(BaseModel):
    """创建文档"""

    title: str = Field(..., max_length=200)
    content: str
    doc_type: str = Field(..., pattern="^(incident|sop|guide|best_practice)$")
    status: str = Field("draft", pattern="^(draft|published|archived|failed)$")
    severity: Optional[str] = Field(None, pattern="^P[0-3]$")
    affected_systems: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    org_id: Optional[int] = None
    collection_id: Optional[int] = None


class DocumentUpdate(BaseModel):
    """更新文档"""

    title: Optional[str] = Field(None, max_length=200)
    content: Optional[str] = None
    doc_type: Optional[str] = Field(None, pattern="^(incident|sop|guide|best_practice)$")
    status: Optional[str] = Field(None, pattern="^(draft|published|archived|failed)$")
    severity: Optional[str] = Field(None, pattern="^P[0-3]$")
    affected_systems: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    collection_id: Optional[int] = None


class DocumentResponse(BaseModel):
    """文档响应"""

    doc_id: int
    title: str
    content: str
    doc_type: str
    status: str
    severity: Optional[str] = None
    affected_systems: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    org_id: Optional[int] = None
    author_id: Optional[int] = None
    collection_id: Optional[int] = None
    version: int
    ctime: datetime
    utime: Optional[datetime] = None

    model_config = {"from_attributes": True}


# ===== Query Schemas =====
class QueryRequest(BaseModel):
    """查询请求"""

    question: str = Field(..., min_length=1)
    collection_ids: Optional[List[int]] = None
    doc_types: Optional[List[str]] = None
    top_k: int = Field(10, ge=1, le=20)
    # 相似度下限覆盖：不传就用服务端配置（MIN_SCORE）。
    # 留这个口子是给「调阈值」和评测用的 —— 同一套问题跑 0 / 0.45 / 0.55 才能看出差多少。
    min_score: Optional[float] = Field(None, ge=0.0, le=1.0)
    # 混合检索开关覆盖：不传就用服务端配置。留这个口子是给评测做「纯向量 vs 混合」对照的
    hybrid: Optional[bool] = None
    # rerank 开关覆盖：不传用服务端配置（评测 A/B 用）
    rerank: Optional[bool] = None
    # MMR 去冗余开关覆盖（评测 A/B 用）
    mmr: Optional[bool] = None


class QueryResponse(BaseModel):
    """查询响应"""

    answer: str
    sources: List[dict]
    # 拒答：所有片段都低于阈值，没调模型。前端要显示成提示而不是普通答案
    refused: bool = False
    best_score: Optional[float] = None
    query_id: int
