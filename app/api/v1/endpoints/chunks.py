"""切片预览 + ZIP 批量导入（P3）。

为什么要能看切片：用户报「文档明明录进去了，搜不到」。九成情况是切片要么没建（没发布/process），
要么切得不对（chunk_size 太小/太大，或整篇挤成一个块）。没有切片视图，只能靠猜和查库。
"""
from __future__ import annotations

import hashlib
import io
import zipfile
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.scope import ensure_collection_allowed
from app.api.v1.endpoints.upload import ALLOWED_EXT, _ext, extract_text, max_bytes, max_zip_entries
from app.core.rag.pipeline import rag_pipeline
from app.db.session import get_async_db
from app.models import Chunk, Collection, Document
from app.api.v1.feature_gate import require_rag_enabled
from app.schemas import ResponseModel

router = APIRouter()


@router.get("/documents/{doc_id}/chunks", response_model=ResponseModel[List[Dict[str, Any]]])
async def list_chunks(
    doc_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
) -> Any:
    """某文档的切片清单（不含向量本体，只给长度与是否已嵌入）。"""
    doc = (await db.execute(select(Document).where(Document.doc_id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    ensure_collection_allowed(request, doc.collection_id)

    rows = (await db.execute(
        select(Chunk).where(Chunk.doc_id == doc_id).order_by(Chunk.chunk_index)
    )).scalars().all()

    return ResponseModel(
        data=[
            {
                "chunk_id": c.chunk_id,
                "chunk_index": c.chunk_index,
                "chars": len(c.content or ""),
                "has_embedding": c.embedding is not None,
                "preview": (c.content or "")[:160],
            }
            for c in rows
        ],
        message=f"共 {len(rows)} 个切片",
    )


@router.get("/documents/{doc_id}/chunks/{chunk_id}", response_model=ResponseModel[Dict[str, Any]])
async def get_chunk(
    doc_id: int,
    chunk_id: int,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
) -> Any:
    """单块全文（预览界面点开看完整内容用）。"""
    doc = (await db.execute(select(Document).where(Document.doc_id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    ensure_collection_allowed(request, doc.collection_id)

    chunk = (await db.execute(
        select(Chunk).where(Chunk.chunk_id == chunk_id, Chunk.doc_id == doc_id)
    )).scalar_one_or_none()
    if not chunk:
        raise HTTPException(status_code=404, detail="切片不存在")

    return ResponseModel(data={
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "content": chunk.content,
        "chars": len(chunk.content or ""),
        "has_embedding": chunk.embedding is not None,
    })


@router.post("/documents/upload-zip", response_model=ResponseModel[Dict[str, Any]])
async def upload_zip(
    request: Request,
    file: UploadFile = File(...),
    collection_id: int = Form(...),
    doc_type: str = Form("sop"),
    force: bool = Form(False),
    db: AsyncSession = Depends(get_async_db),
) -> Any:

    require_rag_enabled()
    """把一个 zip 里的文档批量导入（只认 md/txt/pdf/docx）。

    每个文件独立成败：一个坏文件不应该让整批失败，所以逐条返回结果。
    """
    ensure_collection_allowed(request, collection_id)
    if await db.get(Collection, collection_id) is None:
        raise HTTPException(status_code=404, detail="集合不存在")

    raw = await file.read()
    if len(raw) > max_bytes():
        raise HTTPException(status_code=413, detail=f"压缩包超过 {MAX_BYTES // 1024 // 1024}MB")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"不是合法的 zip：{exc}") from exc

    user_id = getattr(request.state, "user_id", None)
    names = [
        n for n in zf.namelist()
        if not n.endswith("/") and not n.startswith("__MACOSX/")
        and _ext(n) in ALLOWED_EXT
    ]
    if not names:
        raise HTTPException(status_code=400,
                            detail=f"压缩包里没有可导入的文件（支持 {', '.join(sorted(ALLOWED_EXT))}）")
    if len(names) > max_zip_entries():
        raise HTTPException(status_code=400, detail=f"一次最多导入 {max_zip_entries()} 个文件（本次 {len(names)} 个）")

    results: List[Dict[str, Any]] = []
    ok = chunk_total = 0
    seen_in_batch: Dict[str, int] = {}   # 正文 MD5 → 本次已导入的 doc_id
    for name in names:
        try:
            text = extract_text(name, zf.read(name)).strip()
            if not text:
                results.append({"file": name, "ok": False, "error": "没有提取到文本（可能是扫描版 PDF）"})
                continue

            # 去重：正文完全相同的文档在同一集合里只留一份。
            # 用 MD5 比对而不是标题：同一篇 SOP 换个文件名（v2 / 副本）导两次，
            # 检索时两条几乎一样的块会互相挤占 top_k，看起来像「检索不相关」。
            digest = hashlib.md5(text.encode("utf-8")).hexdigest()
            if digest in seen_in_batch:
                results.append({"file": name, "ok": False, "duplicate": True,
                                "existing_doc_id": seen_in_batch[digest],
                                "error": "与本次压缩包内另一个文件内容相同，已跳过"})
                continue
            if not force:
                dup = (await db.execute(
                    select(Document.doc_id, Document.title)
                    .where(Document.collection_id == collection_id,
                           func.md5(Document.content) == digest)
                    .limit(1)
                )).first()
                if dup:
                    results.append({"file": name, "ok": False, "duplicate": True,
                                    "existing_doc_id": dup[0],
                                    "error": f"集合里已有内容相同的文档「{dup[1]}」(#{dup[0]})，已跳过"})
                    continue

            doc = Document(
                title=name.rsplit("/", 1)[-1].rsplit(".", 1)[0][:200],
                content=text,
                doc_type=doc_type,
                status="processing",
                collection_id=collection_id,
                author_id=int(user_id) if user_id else None,
                tags=["批量导入"],
            )
            db.add(doc)
            await db.commit()
            await db.refresh(doc)

            chunks = await rag_pipeline.process_document(doc, collection_id, db)
            # 不写 status：ZIP 导入的文档保持 draft，由人决定是否发布
            await db.commit()
            ok += 1
            seen_in_batch[digest] = doc.doc_id
            chunk_total += len(chunks)
            results.append({"file": name, "ok": True, "doc_id": doc.doc_id,
                            "chunks": len(chunks), "chars": len(text)})
        except Exception as exc:  # noqa: BLE001 —— 单个文件失败不影响整批
            await db.rollback()
            results.append({"file": name, "ok": False, "error": str(exc)[:200]})

    return ResponseModel(
        data={"total": len(names), "ok": ok, "duplicates": sum(1 for r in results if r.get("duplicate")),
              "chunks": chunk_total, "results": results},
        message=f"导入 {ok}/{len(names)} 个文件，共 {chunk_total} 个切片"
                + (f"，跳过重复 {sum(1 for r in results if r.get('duplicate'))} 个" if any(r.get("duplicate") for r in results) else ""),
    )
