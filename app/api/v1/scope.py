"""知识库集合级作用域（与项目级管控同构）。

网关鉴权时会注入 `X-Allowed-Collections`：

    "*"        → 不限（超管）
    ""         → 受限且一个集合都没有（fail-closed：一律不许读）
    "1,2,3"    → 只允许这三个集合
    header 缺失 → 内部直连/健康检查，按不限处理

约定：只有「明确受限」时才拦。空集合是「一个都不许」而不是「不限」——漏配要 fail-closed。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from fastapi import HTTPException, Request

ALLOW_ALL = False


def collection_scope(request: Request) -> Tuple[bool, List[int]]:
    """返回 (restrict, allowed_ids)。restrict=False 表示不限。"""
    raw = request.headers.get("x-allowed-collections")
    if raw is None:
        return False, []
    raw = raw.strip()
    if raw == "*":
        return False, []
    if raw == "":
        return True, []
    ids = [int(p) for p in raw.split(",") if p.strip().isdigit()]
    return True, ids


def ensure_collection_allowed(request: Request, collection_id: Optional[int]) -> None:
    """越权直接 403。collection_id 为空（未归属集合）时，受限账号一律不许写。"""
    restrict, ids = collection_scope(request)
    if not restrict:
        return
    if collection_id is None or collection_id not in ids:
        raise HTTPException(status_code=403, detail="无权访问该知识库集合（当前账号未被分配该集合）")


def ensure_any_allowed(request: Request) -> None:
    """受限账号一个集合都没有时，读接口直接 403 而不是回空列表。

    回空列表会让用户以为「知识库是空的」，而实际是没授权 —— 这两种情况该分开报。
    """
    restrict, ids = collection_scope(request)
    if restrict and not ids:
        raise HTTPException(status_code=403, detail="当前账号未被分配任何知识库集合")
