"""
RAG查询API端点
"""
import json
import logging
import time
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.responses import error_response
from app.db.session import get_async_db
from app.schemas import ResponseModel, QueryRequest, QueryResponse
from app.api.v1.feature_gate import require_rag_enabled
from app.api.v1.scope import collection_scope
from app.core.rag.pipeline import rag_pipeline
from app.core.rag.retrieval import EmbeddingDimensionError

router = APIRouter()


@router.post("", response_model=ResponseModel[QueryResponse])
async def rag_query(
    request: Request,
    data: QueryRequest,
    db: AsyncSession = Depends(get_async_db)
):
    """
    RAG问答端点

    实现步骤：
    1. 问题嵌入向量化
    2. 向量相似度检索
    3. 上下文组装
    4. LLM生成答案
    5. 保存查询历史
    """
    # 功能开关：关掉知识库后，问答入口直接 503（页面藏起来不等于关掉，MCP/curl 还会调）
    require_rag_enabled()

    # 集合级作用域：检索只能落在自己被分配的集合里。
    # 请求指定的 collection_ids 与授权取交集；交集为空就直接 403，
    # 不能静默返回空答案——那会让人以为「知识库里没有相关内容」。
    restrict, allowed = collection_scope(request)
    effective_collections = data.collection_ids
    if restrict:
        if not allowed:
            raise HTTPException(status_code=403, detail="当前账号未被分配任何知识库集合")
        if data.collection_ids:
            effective_collections = [c for c in data.collection_ids if c in allowed]
            if not effective_collections:
                raise HTTPException(status_code=403, detail="无权检索所选知识库集合")
        else:
            effective_collections = allowed

    # 获取用户ID
    user_id = request.state.user_id
    # 测试流量标记（与流式端点同一约定）：看板/告警排除，避免自测把指标打歪
    is_test = request.headers.get("X-Zebra-Test", "") in ("1", "true", "yes")

    # 调用RAG管道
    # 检索向量维度不对（例如自建客户端直接传了个 2 维数组）属于调用方参数错误：
    # 以前 pgvector 的报错冒成 500，现在显式回 400 + 统一信封。
    try:
        result = await rag_pipeline.query(
            question=data.question,
            collection_ids=effective_collections,
            doc_types=data.doc_types,
            user_id=int(user_id) if user_id else None,
            top_k=data.top_k,
            min_score=data.min_score,
            hybrid=data.hybrid,
            rerank=data.rerank,
            mmr=data.mmr,
            db=db,
            is_test=is_test,
        )
    except EmbeddingDimensionError as exc:
        return error_response(400, str(exc))

    return ResponseModel(
        data=QueryResponse(
            answer=result["answer"],
            sources=result["sources"],
            # 拒答要能被识别：前端显示成「没有相关资料」提示，MCP/小马也不该把它当答案转述
            refused=bool(result.get("refused")),
            best_score=result.get("best_score"),
            query_id=result["query_id"]
        )
    )

@router.post("/stream")
async def rag_query_stream(request: Request, data: QueryRequest, db: AsyncSession = Depends(get_async_db)):
    """流式问答（SSE）。

    事件顺序：`sources`（先给出处，用户能立刻看到在查什么）→ 若干 `delta` → `done`。
    拒答时只发 `refused` + `done`，不发 delta —— 前端按这个区分「没资料」和「答错了」。

    为什么要单独一个端点而不是给 /query 加 stream 参数：一次性返回和流式返回的
    错误处理、超时、日志都不同；混在一个端点里会让两条路径都变复杂。
    """
    require_rag_enabled()
    restrict, allowed = collection_scope(request)
    effective_collections = data.collection_ids
    if restrict:
        if not allowed:
            raise HTTPException(status_code=403, detail="当前账号未被分配任何知识库集合")
        if effective_collections:
            effective_collections = [c for c in effective_collections if c in allowed]
            if not effective_collections:
                raise HTTPException(status_code=403, detail="无权检索所选知识库集合")
        else:
            effective_collections = allowed

    user_id = request.state.user_id
    # 测试/联调流量：冒烟脚本带 X-Zebra-Test: 1，看板与告警一律排除，
    # 否则一次自测就能把拒答率推到 38%，第二天早上推给用户的是假告警
    is_test = request.headers.get("X-Zebra-Test", "") in ("1", "true", "yes")

    async def events():
        def sse(event: str, payload: dict) -> str:
            data = json.dumps(payload, ensure_ascii=False)
            return "event: " + event + chr(10) + "data: " + data + chr(10) + chr(10)

        try:
            prepared = await rag_pipeline.query(
                question=data.question,
                collection_ids=effective_collections,
                doc_types=data.doc_types,
                user_id=int(user_id) if user_id else None,
                top_k=data.top_k,
                min_score=data.min_score,
                hybrid=data.hybrid,
                rerank=data.rerank,
                mmr=data.mmr,
                return_context=True,
                db=db,
                is_test=is_test,
            )
        except Exception as exc:                  # noqa: BLE001
            yield sse("error", {"message": f"{type(exc).__name__}: {exc}"})
            return

        t_stream = time.perf_counter()

        if prepared.get("refused"):
            # 拒答也要落库：拒答率是质量看板上最重要的指标，
            # 只在「有答案」时才写历史，等于把最该看的信号丢掉了
            try:
                from app.models import QueryHistory
                row = QueryHistory(
                    user_id=int(user_id) if user_id else None,
                    query_text=data.question,
                    answer_text=prepared.get("answer") or "",
                    source_docs=[],
                    refused=True,
                    is_test=is_test,
                    top_score=prepared.get("best_score"),
                    hit_count=0,
                    latency_ms=int((time.perf_counter() - t_stream) * 1000),
                )
                db.add(row)
                await db.commit()
                await db.refresh(row)
                qid = row.query_id
            except Exception as exc:              # noqa: BLE001
                logging.getLogger(__name__).warning("拒答记录落库失败：%s", exc)
                qid = prepared.get("query_id")
            yield sse("refused", {"answer": prepared.get("answer"),
                                  "best_score": prepared.get("best_score")})
            yield sse("done", {"query_id": qid})
            return

        sources = prepared.get("sources") or []
        yield sse("sources", {"sources": sources})

        pieces: list[str] = []
        try:
            from app.core.rag.llm_client import get_llm_client
            llm = get_llm_client()
            async for piece in llm.stream_answer(data.question, prepared["context"]):
                pieces.append(piece)
                yield sse("delta", {"text": piece})
            # 流式必须带 stream_options.include_usage 才拿得到 token 数；
            # 不带的话这里永远是空 dict，账单/成本统计整条流式路径都缺数据
            usage = dict(getattr(llm, "last_usage", {}) or {})
        except Exception as exc:                  # noqa: BLE001
            usage = {}
            yield sse("error", {"message": f"{type(exc).__name__}: {exc}"})

        answer = "".join(pieces)
        query_id = None
        try:
            from app.models import QueryHistory
            history = QueryHistory(
                user_id=int(user_id) if user_id else None,
                query_text=data.question,
                answer_text=answer,
                source_docs=[s.get("doc_id") for s in sources[:5]],
                refused=False,
                is_test=is_test,
                top_score=round(float(sources[0].get("score") or 0.0), 4) if sources else None,
                hit_count=len(sources),
                latency_ms=int((time.perf_counter() - t_stream) * 1000),
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                total_tokens=usage.get("total_tokens"),
                model_name=(usage.get("model") or "")[:64] or None,
            )
            db.add(history)
            await db.commit()
            await db.refresh(history)
            query_id = history.query_id
        except Exception as exc:                  # noqa: BLE001
            # 回答已经推给用户了，落库失败不能把已经出现的答案再撤回
            import logging
            logging.getLogger(__name__).warning("流式问答落库失败：%s", exc)

        yield sse("done", {"query_id": query_id, "usage": usage})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
