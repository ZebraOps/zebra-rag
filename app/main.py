"""
ZebraRAG - DevOps/SRE知识库服务
"""
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.core.nacos_client import init_config_manager, shutdown_nacos
from app.core.config import get_settings
from app.db.session import async_engine, Base

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时：异步初始化配置管理器
    logger.info("🚀 初始化配置管理器...")
    await init_config_manager()

    settings = get_settings()
    logger.info(f"✅ 配置加载完成 - Provider: {settings.LLM_PROVIDER}, Model: {settings.LLM_MODEL}")

    # 平台配置热加载：拉一次 + 起后台线程（30s）。拉不到不阻塞启动，继续用文件/环境变量。
    from app.core.config import start_remote_config
    from app.core import remote_config
    start_remote_config()
    snap = remote_config.snapshot()
    logger.info("⚙️ 平台配置：source=%s version=%s %s", snap["source"], snap["version"],
                f"（{snap['last_error']}）" if snap.get("last_error") else "")

    # 创建数据库表
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    logger.info(f"🚀 ZebraRAG服务启动成功，端口: {settings.SERVICE_PORT}")
    logger.info(f"📚 访问地址: http://{settings.SERVICE_IP}:{settings.SERVICE_PORT}")
    logger.info(f"🔑 API Base: {settings.OPENAI_API_BASE}")

    yield

    # 关闭时：注销服务 + 清理资源
    await shutdown_nacos()
    await async_engine.dispose()
    logger.info("👋 ZebraRAG服务已关闭")


# 创建FastAPI应用
app = FastAPI(
    title="ZebraRAG - DevOps/SRE知识库服务",
    description="面向DevOps/SRE场景的RAG知识库服务，支持故障案例管理、SOP模板、智能问答。使用腾讯CodingPlan glm-5模型。",
    version="1.0.0",
    lifespan=lifespan
)

# CORS配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 生产环境需要配置具体域名
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# 请求头注入中间件（从Gateway获取用户信息）
@app.middleware("http")
async def add_user_headers(request: Request, call_next):
    """从ZebraGateway注入的请求头中获取用户信息"""
    # Gateway会注入 X-User-Id 和 X-User-Name
    user_id = request.headers.get("X-User-Id")
    user_name = request.headers.get("X-User-Name")

    # 将用户信息存储在请求状态中
    request.state.user_id = user_id
    request.state.user_name = user_name

    response = await call_next(request)
    return response

# 每用户限流：问答按分钟、入库按小时（0 = 不限制）。
# 放在用户头中间件之外层，所以拿不到 request.state 时退回 X-User-Id 头——
# 网关转发时会带这个头，本地直连没有，按 anonymous 计（不该被自己挡住）。
from app.api.rate_limit import rate_limit_middleware  # noqa: E402

app.middleware("http")(rate_limit_middleware)


# 根路径
@app.get("/")
async def root():
    """根路径健康检查"""
    settings = get_settings()
    return {
        "service": "ZebraRAG",
        "status": "healthy",
        "version": "1.0.0",
        "port": settings.SERVICE_PORT,
        "llm_provider": settings.LLM_PROVIDER,
        "llm_model": settings.LLM_MODEL
    }


@app.get("/health")
async def health():
    """健康检查端点。

    带上平台配置的生效状态：页面/排障时能一眼看出「服务到底用的是文件还是平台配置、
    拉到哪个版本」。没有这两个字段时，「改了没生效」只能靠猜。
    """
    from app.core import remote_config
    from app.core.rag.errors import EmbeddingModelMismatch
    from sqlalchemy import func, select
    from app.db.session import AsyncSessionLocal
    from app.models import Chunk

    snap = remote_config.snapshot()
    settings = get_settings()
    current = settings.EMBEDDING_MODEL

    # 库里还有多少块是「别的模型」生成的向量。>0 就说明此刻检索已经不准了，
    # 页面/巡检能直接看到，不用等用户报「搜不到了」。
    stale = 0
    models: list[str] = []
    try:
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(
                select(Chunk.embedding_model, func.count()).group_by(Chunk.embedding_model)
            )).all()
        models = sorted({m for m, _ in rows if m})
        stale = sum(n for m, n in rows if m and m != current)
    except Exception as exc:                      # noqa: BLE001  健康检查不该因为查询失败而挂
        logger.warning("健康检查统计 embedding 模型失败：%s", exc)

    return {
        "status": "ok",
        "config_source": snap["source"],      # platform / file
        "config_version": snap["version"],
        "config_last_ok": snap["last_ok"],
        "config_error": snap["last_error"] or None,
        "embedding_model": current,
        "embedding_dim": settings.EMBEDDING_DIM,
        "chunk_models": models,
        "stale_chunks": stale,
        "embedding_consistent": stale == 0,
    }


# 领域异常 → 明确的 HTTP 状态码（否则用户只会看到 500 加一段栈）
from app.api.errors import embedding_model_mismatch_handler
from app.core.rag.errors import EmbeddingModelMismatch
app.add_exception_handler(EmbeddingModelMismatch, embedding_model_mismatch_handler)


# 导入并注册API路由
from app.api.v1.router import api_router
app.include_router(api_router, prefix="/api")

# 网关的 /rag 路由带 rewrite=/api（/rag/health → /api/health），所以这里补一个别名。
# 没有它，前端只能直连 4124 —— 生产上就是「页面看得见、经网关看不见」。
app.add_api_route("/api/health", health, methods=["GET"], include_in_schema=False)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=int(os.getenv("SERVICE_PORT", "4124")),
        reload=True
    )
