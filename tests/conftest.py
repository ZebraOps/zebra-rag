"""Pytest bootstrap for ZebraRAG.

Design notes
------------
* Environment is configured **before** ``app`` is imported, because
  ``app.db.session`` builds the SQLAlchemy engines at import time from
  ``app.core.config.Settings``.  ``PG_DB`` is forced to the dedicated test
  database; the production databases are never reachable from this suite.
* A hard guard aborts the session if the resolved database name does not end
  with ``_test`` (protects zebra_rag / zebra_rbac / zebra_gateway / zebra_cicd).
* Tables are created from the ORM metadata (no Alembic needed) and every test
  starts from empty tables.
* ``app.dependency_overrides`` replaces the ``get_async_db`` dependency with a
  session bound to the test engine (NullPool => no event-loop affinity issues
  with anyio's per-test loops).
* Embedding + LLM calls are replaced by deterministic fakes (tests/support.py)
  so the suite runs offline and is repeatable.
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(TESTS_DIR))

# --------------------------------------------------------------------------
# 1. Environment (must happen before `import app...`)
# --------------------------------------------------------------------------
TEST_DB = "zebra_rag_test"

# 默认本机 5432；CI 里 postgres 是 service 容器，用 PG_SERVER=postgres:5432 覆盖。
# 只换 host/port，库名依然硬锁 zebra_rag_test。
_env_server = os.environ.get("PG_SERVER", "").strip()
if _env_server:
    _host, _, _port = _env_server.partition(":")
    TEST_PG_HOST = _host or "127.0.0.1"
    TEST_PG_PORT = int(_port or 5432)
else:
    TEST_PG_HOST, TEST_PG_PORT = "127.0.0.1", 5432

DEFAULT_ENV_FILE = Path(os.environ.get("ZEBRA_ENV_FILE", "F:/code/ZebraAgent/deploy/.env"))


def _read_env_file(path: Path) -> dict:
    """Minimal KEY=VALUE parser; used only when the vars are not exported."""
    values: dict = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip().strip('"').strip("'")
        values[key] = value
    return values


_file_env = _read_env_file(DEFAULT_ENV_FILE)
PG_USER = os.environ.get("PG_USER") or _file_env.get("PG_USER") or ""
PG_PASSWORD = os.environ.get("PG_PASSWORD") or _file_env.get("PG_PASSWORD") or ""

if not PG_USER or not PG_PASSWORD:
    raise RuntimeError(
        "PG_USER/PG_PASSWORD not available: export them or point ZEBRA_ENV_FILE at the env file"
    )

# Force the test database no matter what the ambient shell / .env says.
os.environ["PG_DB"] = TEST_DB
os.environ["PG_SERVER"] = f"{TEST_PG_HOST}:{TEST_PG_PORT}"
os.environ["PG_USER"] = PG_USER
os.environ["PG_PASSWORD"] = PG_PASSWORD
# 单测里的向量是确定性替身（字面哈希），相似度天然低于线上阈值 0.45；
# 不关掉阈值会把「检索链路」和「阈值拒答」两件事混在一起测。
# 阈值本身另有专门用例（test_query_threshold_*.py）。
os.environ.setdefault("MIN_SCORE", "0")
os.environ.setdefault("CHUNK_SIZE", "500")
os.environ.setdefault("CHUNK_OVERLAP", "50")

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import URL  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.session import Base, get_async_db  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
import app.models  # noqa: E402,F401  (registers every table on Base.metadata)

from support import FakeEmbeddingService, FakeLLMClient, fake_vector  # noqa: E402

TEST_URL = URL.create(
    drivername="postgresql+asyncpg",
    username=PG_USER,
    password=PG_PASSWORD,
    host=TEST_PG_HOST,
    port=TEST_PG_PORT,
    database=TEST_DB,
)

TABLES = (
    "chunks",
    "documents",
    "collections",
    "query_history",
    "incident_templates",
    "sop_templates",
)

_settings = get_settings()
assert _settings.PG_DB == TEST_DB, f"tests must run against {TEST_DB}, got {_settings.PG_DB}"
assert _settings.PG_DB.endswith("_test"), "refusing to run against a non-test database"


# --------------------------------------------------------------------------
# 2. Schema
# --------------------------------------------------------------------------
async def _create_schema() -> None:
    engine = create_async_engine(TEST_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            current_db = await conn.scalar(text("select current_database()"))
            assert current_db == TEST_DB, f"connected to {current_db}, expected {TEST_DB}"
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            # 关键词检索路要 pg_trgm：不装的话 hybrid_search 会静默降级成纯向量
            # （只打一条 warning），单测就永远测不到关键词路。
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def database_schema():
    """Create the test schema once per session (asyncpg in its own loop)."""
    asyncio.run(_create_schema())
    yield


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


# --------------------------------------------------------------------------
# 3. Database fixtures
# --------------------------------------------------------------------------
@pytest.fixture
async def db_engine():
    engine = create_async_engine(TEST_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        for table in TABLES:
            await conn.execute(text(f"TRUNCATE {table} RESTART IDENTITY CASCADE"))
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(db_engine):
    async with AsyncSession(db_engine, expire_on_commit=False) as session:
        yield session


@asynccontextmanager
async def _open_client(db_engine, *, raise_app_exceptions: bool = True):
    """AsyncClient bound to the app with ``get_async_db`` overridden."""

    async def _override_get_async_db():
        async with AsyncSession(db_engine, expire_on_commit=False) as session:
            yield session

    fastapi_app.dependency_overrides[get_async_db] = _override_get_async_db
    transport = httpx.ASGITransport(app=fastapi_app, raise_app_exceptions=raise_app_exceptions)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://zebrarag.test",
            headers={"X-User-Id": "42", "X-User-Name": "tester"},
        ) as http_client:
            yield http_client
    finally:
        fastapi_app.dependency_overrides.clear()


@pytest.fixture
async def client(db_engine):
    """HTTPX client speaking ASGI to the real FastAPI app, test DB injected."""
    async with _open_client(db_engine) as http_client:
        yield http_client


@pytest.fixture
async def raw_client(db_engine):
    """Same client, but unhandled exceptions surface as an HTTP 500 response."""
    async with _open_client(db_engine, raise_app_exceptions=False) as http_client:
        yield http_client


# --------------------------------------------------------------------------
# 4. Offline RAG services
# --------------------------------------------------------------------------
@pytest.fixture
def offline_rag(monkeypatch):
    """Patch the pipeline's embedding + LLM providers with deterministic fakes."""
    from app.core.rag import pipeline as pipeline_module

    embeddings = FakeEmbeddingService()
    llm = FakeLLMClient()
    monkeypatch.setattr(pipeline_module, "get_embedding_service", lambda: embeddings)
    monkeypatch.setattr(pipeline_module, "get_llm_client", lambda: llm)
    return SimpleNamespace(embeddings=embeddings, llm=llm)


@pytest.fixture
def vector():
    return fake_vector
