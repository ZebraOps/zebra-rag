"""文件上传 → 解析成纯文本 → 建文档 → 切片入库。

支持 `.md` / `.txt` / `.pdf` / `.docx`。
不做 OCR：扫描版 PDF 解析出来是空的，会明确回「没有可提取的文本」，而不是静默存一条空文档。

为什么解析放后端：前端要引 pdf.js（体积大）且各浏览器结果不一致；文本落到后端后，
切片、embedding、重试都在同一处，出问题只看一个日志。
"""
from __future__ import annotations

import io
import re
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.scope import ensure_collection_allowed
from app.core.rag.pipeline import rag_pipeline
from app.db.session import get_async_db
from app.models import Collection, Document
from app.api.v1.feature_gate import require_rag_enabled
from app.schemas import ResponseModel

router = APIRouter()

MAX_BYTES = 20 * 1024 * 1024  # 默认 20MB，实际值走配置（platform_config 的 rag.upload.max_mb）


def max_bytes() -> int:
    from app.core.config import get_settings
    return int(get_settings().UPLOAD_MAX_MB) * 1024 * 1024


def max_zip_entries() -> int:
    from app.core.config import get_settings
    return int(get_settings().UPLOAD_MAX_ZIP_ENTRIES)
ALLOWED_EXT = {".md", ".markdown", ".txt", ".pdf", ".docx"}


def _ext(name: str) -> str:
    m = re.search(r"\.[A-Za-z0-9]+$", name or "")
    return (m.group(0) if m else "").lower()


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_pdf(raw: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    pages: List[str] = []
    for i, page in enumerate(reader.pages, 1):
        try:
            txt = page.extract_text() or ""
        except Exception as exc:  # 单页失败不该让整个文件失败
            txt = f"[第 {i} 页解析失败：{exc}]"
        if txt.strip():
            pages.append(txt)
    return "\n\n".join(pages)


def _extract_docx(raw: bytes) -> str:
    import docx

    doc = docx.Document(io.BytesIO(raw))
    parts: List[str] = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    # 很多 SOP 写在表格里，别漏
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def extract_text(filename: str, raw: bytes) -> str:
    ext = _ext(filename)
    if ext == ".pdf":
        return _extract_pdf(raw)
    if ext == ".docx":
        return _extract_docx(raw)
    return _decode(raw)


@router.post("/upload", response_model=ResponseModel[Dict[str, Any]])
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    collection_id: int = Form(...),
    doc_type: str = Form("sop"),
    title: str = Form(""),
    status: str = Form("processed"),  # 兼容旧调用，实际入库后统一为 processed
    db: AsyncSession = Depends(get_async_db),
) -> Any:

    require_rag_enabled()
    """上传并立即切片入库。返回新文档 doc_id 与切片数。"""
    ensure_collection_allowed(request, collection_id)

    if await db.get(Collection, collection_id) is None:
        raise HTTPException(status_code=404, detail="集合不存在")

    ext = _ext(file.filename or "")
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400,
                            detail=f"不支持的文件类型 {ext or '(无扩展名)'}，支持 {', '.join(sorted(ALLOWED_EXT))}")

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="文件是空的")
    if len(raw) > MAX_BYTES:
        raise HTTPException(status_code=413, detail=f"文件超过 {MAX_BYTES // 1024 // 1024}MB")

    try:
        text = extract_text(file.filename or "", raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析失败：{exc}") from exc

    text = text.strip()
    if not text:
        raise HTTPException(
            status_code=400,
            detail="没有提取到文本（扫描版 PDF 需要先 OCR，或换文字版）",
        )

    user_id = getattr(request.state, "user_id", None)
    doc = Document(
        title=(title or (file.filename or "未命名").rsplit(".", 1)[0])[:200],
        content=text,
        doc_type=doc_type,
        status="processing",
        collection_id=collection_id,
        author_id=int(user_id) if user_id else None,  # 模型里的字段叫 author_id
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)

    # 切片 + embedding。失败不要把文档留在 processing：置回 draft 并把原因带出去
    try:
        chunks = await rag_pipeline.process_document(doc, collection_id, db)
    except Exception as exc:
        from app.core.rag.errors import EmbeddingModelMismatch
        if isinstance(exc, EmbeddingModelMismatch):
            # 上传是「文件已经落盘 + 文档已建档」，但向量写不进去：409 比 502 更准确
            await db.commit()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        doc.status = "draft"
        await db.commit()
        raise HTTPException(status_code=502, detail=f"切片入库失败：{exc}") from exc

    # 切完片才可能被检索到，所以入库后的真实状态就是 processed；
    # 前端那三个状态（草稿/已发布/已归档）是业务标记，不再和切片状态混用。
    doc.status = "processed"
    await db.commit()

    return ResponseModel(
        data={
            "doc_id": doc.doc_id,
            "title": doc.title,
            "chunks": len(chunks),
            "chars": len(text),
            "status": doc.status,
        },
        message=f"已入库，切片 {len(chunks)} 个",
    )
