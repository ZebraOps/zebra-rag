<div align="center">
  <h1>Zebra-RAG</h1>
  <span><a href="./README.md">中文</a> | English</span>
  <br/><br/>
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white" />
  <img src="https://img.shields.io/badge/PostgreSQL-15+-4169E1?logo=postgresql&logoColor=white" />
  <img src="https://img.shields.io/badge/pgvector-Latest-FF6B6B?logo=postgresql&logoColor=white" />
  <img src="https://img.shields.io/badge/SQLAlchemy-2.0-CC2927?logo=sqlalchemy&logoColor=white" />
  <img src="https://img.shields.io/badge/License-Apache%202.0-blue" />
</div>

> Part of [ZebraOps](https://github.com/ZebraOps/zebraops) — the platform's knowledge base and retrieval service.

---

<!-- zebra-platform-map: identical in all 10 repos; change one, change them all -->
> **One service of the ZebraOps platform.** Website <https://web.zops.org.cn> · Docs <https://web.zops.org.cn/docs.html> · One-command full demo: [ZebraDemo](https://gitlab.com/zebra-ops/zebraops)

| Service | Responsibility | Port |
| --- | --- | --- |
| [ZebraGateway](https://gitlab.com/zebra-ops/zebra-gateway) | Single entry: JWT auth, dynamic routes, allowlist, access log | 4121 |
| [ZebraRBAC](https://gitlab.com/zebra-ops/zebra-rbac) | Users, departments, roles, permission points, menu tree | 4122 |
| [ZebraCICD](https://gitlab.com/zebra-ops/zebra-cicd) | Applications, builds, releases, K8s clusters and hosts | 4123 |
| [**ZebraRAG**](https://gitlab.com/zebra-ops/zebra-rag) | Knowledge base, chunking, retrieval, evaluation | 4124 |
| [ZebraAgent](https://gitlab.com/zebra-ops/zebra-agent) | Agent, MCP tool surface, XiaoMa assistant | 4125 |
| [ZebraAlert](https://gitlab.com/zebra-ops/zebraalert) | Alert ingest, normalize, noise control, on-call, incidents | 4127 |
| [ZebraJob](https://gitlab.com/zebra-ops/zebrajob) | Scheduler kernel, multi-step orchestration, approvals, retries | 4128 |
| [ZebraAdmin](https://gitlab.com/zebra-ops/zebra-admin) | Web console (React, the only frontend) | 4120 |
| [ZebraWeb](https://gitlab.com/zebra-ops/zebraweb) | Website (static single page, bilingual) | 5173 |
| [ZebraDemo](https://gitlab.com/zebra-ops/zebraops) | Demo stack orchestration + project overview | 8080 |

## 📖 Project Introduction

**Zebra-RAG** is a RAG knowledge base service for DevOps/SRE work: incident cases, SOP templates, guides,
and Q&A that cites its sources. Vectors live in PostgreSQL + pgvector; retrieval is **hybrid (vector +
keyword, weighted RRF) followed by rerank**; generation goes through an OpenAI-compatible channel
(`glm-5.2` / `text-embedding-v4` / `gte-rerank-v2` in the deployed platform). Models and thresholds are
hot-reloadable through the platform config centre.

> Project Repository: [https://github.com/ZebraOps/ZebraRAG](https://github.com/ZebraOps/ZebraRAG)

---

## ✨ Core Features

- 🎯 **DevOps Scenario Customization** — Four document types: incident, SOP, guide, best_practice
- 🧩 **Structure-aware chunking** — splits by Markdown heading level, keeps code blocks and tables **atomic**, and prefixes each chunk with its heading path (`Restart service SOP > Steps`)
- 🔎 **Hybrid retrieval** — vector (pgvector cosine) and keyword (`pg_trgm`) run in parallel and are fused with **weighted RRF**, so identifiers like `OOMKilled` or `Seconds_Behind_Master` are no longer missed
- 🎚️ **Rerank** — `gte-rerank-v2` reorders the fused candidates; on failure the fused order is used
- 🛡️ **Refusal gate** — `MIN_SCORE=0.45` blocks unrelated hits before the model is called; if nothing relevant is found the service refuses explicitly instead of inventing steps
- ♻️ **Incremental indexing** — editing one section only re-embeds that section (measured: 4 chunks → 3 reused / 1 embedded)
- 🕰️ **Version history** — every write keeps a full snapshot; old versions can be inspected and restored (restore rebuilds chunks), with retention capped by `rag.version_keep` (default 20)
- 🌊 **Streaming** — SSE sends the sources first, then the answer token by token
- 📏 **Measurable** — 64 evaluation cases over 23 documents: Recall@5 / MRR@5 / refusal accuracy / false-refusal rate / citation rate
- 📥 **Index on create** — `POST /api/documents` chunks and embeds immediately; a failure leaves the document with `status=failed` and a reason rather than a silent "success"
- 📌 **Traceable sources** — `sources` carry `title` / `collection_id` / `chunk_index` / `score`, not just a `doc_id`
- 🔐 **JWT Authentication** — HS256 algorithm, seamless integration with ZebraGateway
- 📊 **Vector Storage** — PostgreSQL + pgvector, no additional vector database needed
- 🌐 **Config Center** — Nacos integration, configuration priority: Nacos > local .env > defaults
- 🚀 **Async Architecture** — FastAPI + SQLAlchemy 2.0 AsyncSession, high-performance async I/O
- 📋 **RESTful API** — Unified response format, auto-validation, Swagger/ReDoc documentation
- 🏢 **Multi-tenant Support** — Organization isolation, collection management, permission control
- ⚡ **Template System** — Incident case template, SOP standard process template
- 🚦 **Rate limiting** — per-user buckets for Q&A and ingestion (in-process; see known limitations)

---

## 🛠️ Tech Stack

| Category           | Technology / Version                                                                             |
| ------------------ | ------------------------------------------------------------------------------------------------ |
| **Language**       | Python 3.11+                                                                                     |
| **Web Framework**  | [FastAPI](https://fastapi.tiangolo.com/) 0.115 (async ASGI framework)                           |
| **ORM**            | [SQLAlchemy](https://www.sqlalchemy.org/) 2.0 + AsyncSession (async session)                    |
| **Database Driver**| [asyncpg](https://magicstack.github.io/asyncpg/) 0.30 + [psycopg2-binary](https://www.psycopg.org/) 2.9.10 |
| **Database**       | PostgreSQL 15+ (`zebra_rag` database, requires pgvector extension)                              |
| **Vector Storage** | [pgvector](https://github.com/pgvector/pgvector) (PostgreSQL extension)                          |
| **Data Validation**| [Pydantic](https://docs.pydantic.dev/) v2 + pydantic-settings 2.6                               |
| **Authentication** | JWT (HS256 algorithm), [python-jose](https://python-jose.readthedocs.io/)                       |
| **LLM**            | OpenAI-compatible channel: `glm-5.2` (chat) / `text-embedding-v4` (1536-d) / `gte-rerank-v2` (rerank). Code defaults point at Tencent CodingPlan (`glm-5`); the deployed platform overrides them via platform config |
| **ASGI Server**    | [Uvicorn](https://www.uvicorn.org/) 0.32                                                         |
| **Config Center**  | Nacos 2.x (`nacos-sdk-python` 3.2.0) + platform config hot reload (30 s TTL)                       |

---

## 🧭 Where ZebraRAG Sits in ZebraOps

Document → chunk → embedding → pgvector on the way in; question → retrieve → generate → cited answer on
the way out.

![RAG overview](docs/diagrams/rag/d0-overview.png)

### Ingestion path (write)

![Ingestion path](docs/diagrams/rag/d1-ingest.png)

- Chunking: `StructureChunker` with `chunk_size=500` / `chunk_overlap=50`, code blocks and tables never
  split, each chunk prefixed with its heading path.
- Reuse: identical content is matched exactly (`deque` per content, du multiplicities), so editing one
  section of a 4-chunk document reuses 3 and embeds 1.
- Guard: if the table still holds vectors from a **different** embedding model, ingestion returns **409**
  instead of mixing spaces (see "Switching models" below).

### Retrieval path (read)

Two parallel recalls → weighted RRF → rerank → threshold, then the top `top_k` chunks (default 10; the
evaluation harness uses 5).

![Retrieval path](docs/diagrams/rag/d2-retrieval.png)

| Stage | Implementation | Parameters |
|---|---|---|
| Vector leg | pgvector cosine | `ORDER BY embedding <=> q` |
| Keyword leg | `pg_trgm` + term extraction | Latin words as-is, CJK as bigrams (no tokeniser extension needed) |
| Fusion | weighted RRF | `Σ w/(60+rank)`, keyword leg weighted **1.6×** when it hits a long identifier (`OOMKilled`, `circuit_breaking_exception`), ties broken deterministically |
| Rerank | `gte-rerank-v2` | candidates are over-fetched (`max(top_k, min(20, top_k*3))`) so rerank can promote a rank-8 hit; on failure it **silently falls back** to the fused order |
| Threshold | `MIN_SCORE=0.45` | a chunk also survives if it matches ≥2 query terms, or one strong identifier — otherwise the keyword leg would be wasted |

Measured on 64 cases (as recorded in this repository's evaluation runs): pure vector Recall 98% / MRR
0.913 → hybrid 100% / 0.922 → **+rerank 100% / 0.967**, false-refusal rate 6% → 0%.

### Generation and output

![Generation and output](docs/diagrams/rag/d3-generation.png)

Context is numbered `[n] 《title》`; the model is told to answer only from the material and to cite;
SSE sends the sources first and then the answer token by token.

### Quality dashboard

Three numbers decide whether answers are getting worse (any one alone misleads):

| Metric | What a rise means | Endpoint |
|---|---|---|
| Refusal rate | corpus coverage is thin, or the question is out of scope | `GET /api/metrics/daily`, `GET /api/metrics/summary` |
| Mean top-1 similarity | dropping = marginal recall, answers degrade before refusals move | same (refusals excluded) |
| p95 end-to-end latency | rerank or the model got slower — do not blame the database first | same |

**Test traffic never lands in the dashboard**: requests with `X-Zebra-Test: 1` are stored with
`is_test=true` and excluded from `/metrics/*` and feedback stats. Without this, one smoke run pushes the
refusal rate to 38% and the next morning's alert is fiction.

`summary` compares the last N days against the previous N — a single number is meaningless, "6% → 18%" is
not.

### Rate limiting (anti-fat-finger, not anti-attack)

| Bucket | Default | On trigger |
|---|---|---|
| Q&A `POST /query*` | 30 per user per minute | 429 + `Retry-After` |
| Ingestion `POST /documents*`, `/collections*` | 60 per user per hour | same |

Counted **per user** (the gateway-verified identity), GET is always allowed, `0` disables it. The
implementation is an in-process sliding window — single instance, single process; for multiple replicas it
must move to the gateway or Redis, which is noted in the source rather than pretended away.

---

## ⚡ Quick Start

### 1. Clone the Repository

```bash
git clone https://github.com/ZebraOps/ZebraRAG.git
cd ZebraRAG
```

### 2. Install Dependencies

```bash
python -m venv venv
source venv/bin/activate  # Linux/Mac
# or
venv\Scripts\activate.bat # Windows

pip install -r requirements.txt
```

### 3. Environment Configuration

Create a `.env` file in the project root:

```env
# Database configuration
PG_SERVER=localhost:5432
PG_USER=postgres
PG_PASSWORD=your_password
PG_DB=zebra_rag

# JWT configuration (must match ZebraGateway)
SECRET_KEY=dev-only-change-me=
ALGORITHM=HS256

# Tencent CodingPlan API configuration
LLM_PROVIDER=tencent
OPENAI_API_KEY=sk-your-api-key
OPENAI_API_BASE=https://api.lkeap.cloud.tencent.com/coding/v3
LLM_MODEL=glm-5
EMBEDDING_MODEL=glm-5

# Optional: Nacos config center
NACOS_SERVER_ADDR=localhost:8848
NACOS_NAMESPACE=
NACOS_USERNAME=nacos
NACOS_PASSWORD=nacos
```

> `SECRET_KEY` must match ZebraGateway's JWT secret.

### 4. Initialize Database

```sql
-- Create database
CREATE DATABASE zebra_rag;

-- Connect to database
\c zebra_rag

-- Install pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;
```

### 5. Run Migrations

```bash
alembic upgrade head
```

### 6. Start the Service

```bash
./start.sh
```

The startup script will automatically:
- Check and create virtual environment
- Install dependencies
- Inject Nacos connection parameters
- Start Uvicorn on `127.0.0.1:4124`

Manual startup:

```bash
source venv/bin/activate
venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 4124
```

---

## 🔧 Nacos Integration

ZebraRAG is integrated with Nacos 2.x for centralized configuration and service registration/discovery.

### Configuration Priority

```
Nacos Configuration > Local .env > Code Defaults
```

### Nacos Configuration

Create `zebra-rag.yaml` in Nacos (Group: DEFAULT_GROUP):

```yaml
database:
  server: 192.168.192.87:5432
  user: postgres
  password: postgres123
  database: zebra_rag

jwt:
  secret_key: dev-only-change-me=
  algorithm: HS256
  access_token_expire_minutes: 11520

llm:
  provider: tencent
  api_key: sk-your-api-key
  api_base: https://api.lkeap.cloud.tencent.com/coding/v3
  api_endpoint: https://api.lkeap.cloud.tencent.com/coding/anthropic
  model: glm-5
  embedding:
    model: glm-5
  chat:
    temperature: 0.7
    max_tokens: 2000

rag:
  chunk_size: 500
  chunk_overlap: 50
  top_k: 10

app:
  port: 4124
  ip: 127.0.0.1
```

---

## 🔗 API Documentation

After starting the service, access the following URLs to view API documentation:

- **Swagger UI**: [http://localhost:4124/docs](http://localhost:4124/docs)
- **ReDoc**: [http://localhost:4124/redoc](http://localhost:4124/redoc)

---

## 🌳 Directory Structure

```
ZebraRAG/
├── app/
│   ├── main.py                   # FastAPI entry (lifespan, CORS, route mounting)
│   ├── api/                      # API route definitions
│   │   ├── rate_limit.py         # Per-user rate-limiting middleware
│   │   └── v1/
│   │       ├── router.py         # Route registration
│   │       └── endpoints/        # API endpoints
│   │           ├── documents.py         # Document CRUD + versions
│   │           ├── collections.py       # Collection CRUD + rechunk
│   │           ├── query.py             # Q&A (one-shot + SSE)
│   │           ├── debug_search.py      # Retrieval-only debug endpoint
│   │           ├── chunks.py            # Chunk preview + ZIP import
│   │           ├── upload.py            # Single-file upload
│   │           ├── feedback.py          # Answer feedback
│   │           ├── metrics.py           # Quality dashboard
│   │           └── meta.py              # Route inventory for RBAC sync
│   ├── core/                     # Core configuration
│   │   ├── config.py             # pydantic-settings configuration
│   │   ├── nacos_client.py       # Nacos client
│   │   ├── remote_config.py      # Platform config hot reload (30 s, 20 keys)
│   │   └── rag/                  # RAG core modules
│   │       ├── chunking.py              # Structure-aware chunker
│   │       ├── embeddings.py            # Embedding service factory
│   │       ├── embeddings_tencent.py    # Provider implementation
│   │       ├── hybrid.py                # Vector + keyword + RRF + MMR
│   │       ├── rerank.py                # Cross-encoder rerank
│   │       ├── retrieval.py             # Vector retrieval
│   │       ├── versions.py              # Snapshots, diff note, retention
│   │       ├── llm_client.py            # Chat client
│   │       └── pipeline.py              # RAG pipeline orchestration
│   ├── models/                   # SQLAlchemy ORM models
│   │   ├── document.py           # Document, Chunk, Collection, DocumentVersion
│   │   └── template.py           # IncidentTemplate, SOPTemplate
│   ├── schemas/                  # Pydantic request/response schemas
│   │   ├── response.py           # Unified response format
│   │   └── document.py           # Document-related schemas
│   ├── crud/                     # Data access layer (CRUD operations)
│   └── db/                       # Database configuration
│       └── session.py            # AsyncSession factory
├── migrations/                   # Alembic database migrations
│   └── versions/
│       └── 001_initial.py        # Initialize table structure
├── config/
│   └── nacos_config_template.yaml # Nacos config template
├── docs/diagrams/rag/            # Pipeline diagrams (PNG + SeeCode JSON)
├── tests/                        # pytest suite (API, ingestion, retrieval, versions…)
├── alembic.ini                   # Alembic configuration file
├── requirements.txt              # Python dependencies
├── .env                          # Environment variables (not in git)
├── start.sh                      # Startup script
├── LICENSE                       # Apache License 2.0
├── NOTICE                        # Attribution notice
├── README.md                     # Project documentation (Chinese)
└── README.en.md                  # Project documentation (English)
```

---

## 📋 Functional Modules

### 📄 Document Management

- Document CRUD (Create, Read, Update, Delete)
- Four document types: incident, sop, guide, best_practice
- Severity tags (P0/P1/P2/P3)
- Affected systems marking
- Flexible tag system
- **Ingestion on create**: `POST /api/documents` chunks and embeds in the same request; re-posting the
  exact same content into the same collection is rejected with **409** instead of creating a twin

### 🗂️ Collection Management

- Knowledge collection creation and configuration
- Collection-level `chunk_size` / `chunk_overlap` — **ingestion uses the values of the document's
  collection**, falling back to the global config when a field is empty
- Collection-level re-chunking: `POST /api/collections/{id}/rechunk`
- Multi-tenant organization isolation (collection scope is enforced by the RBAC project/collection scope)

### 🔍 RAG Q&A

```
chunking (StructureChunker) → embedding (text-embedding-v4, 1536-d, dimensions passed explicitly)
  → hybrid retrieval (vector + pg_trgm, weighted RRF) → rerank (gte-rerank-v2)
  → threshold (0.45) → MD5 de-duplication → 《title》 + [n] context
  → generation (cite every claim with [n]) → streaming or one-shot response
```

- Duplicate context is hashed (MD5) away; sources carry `title` / `collection_id` / `chunk_index` / `score`
  / `via` / `heading_path` / `rerank_score`
- Collection and document-type filters; collection scope is enforced centrally
- Query history is persisted in `query_history`, including `refused`, `is_test`, `top_score`, `hit_count`
  and latency

### 🧠 Structure-aware chunking (`app/core/rag/chunking.py`)

- **Split by heading level** (`# / ## / ###`); each chunk records its `heading_path`
- **Code blocks and tables are atomic** — splitting a command in half makes the hit useless
- Only over-long paragraphs are split by `chunk_size`, at sentence/paragraph boundaries, with
  `chunk_overlap` of sentence-level overlap
- Empty or whitespace-only content produces **zero** chunks (an empty chunk would waste a `top_k` slot and
  pollute the context)

### ♻️ Incremental indexing

Existing chunks are reused by exact content match (a `deque` per content, so genuinely duplicated chunks
inside one document are not silently dropped); only new or changed chunks are embedded. The log records
`total / reused / newly embedded / deleted` counts for each document.

Fixing one typo still re-embeds that chunk (the vector really changed) but the rest are not paid for twice.
`POST /api/documents/{id}/process?force=true` deletes the document's chunks first and re-embeds everything —
mandatory after an embedding-model change.

### 🕰️ Version history (`document_versions`)

Every write stores a full snapshot (title / content / type / status / tags / collection). The first change
backfills a snapshot of the pre-change state — otherwise version 1 would already contain the new content and
the old one would be lost. Restoring rebuilds chunks incrementally, so rolling back to the previous text
usually costs zero embeddings. Retention is capped by `rag.version_keep` (default 20, `0` = keep everything)
and always keeps the **newest** N, because rollback looks backwards.

---

## 📊 Database Design

### Core Table Structure

#### Collection (Knowledge Collection)
```python
collection_id: Primary key
name: Collection name
description: Description
embedding_model: Embedding model (default: text-embedding-3-small)
chunk_size: Chunk size (default: 500)
chunk_overlap: Overlap size (default: 50)
org_id: Organization ID (multi-tenant)
```

#### Document (Document Table)
```python
doc_id: Primary key
title: Title
content: Content
doc_type: Document type (incident/sop/guide/best_practice)
status: Status (draft/published/archived)
severity: Severity (P0/P1/P2/P3)
affected_systems: Affected systems (JSON)
tags: Tags (JSON)
org_id: Organization ID
author_id: Author ID
collection_id: Collection ID
version: Version number
```

#### Chunk (Chunk Table)
```python
chunk_id: Primary key
doc_id: Document ID (foreign key)
collection_id: Collection ID
content: Chunk content
chunk_index: Chunk order
embedding: Vector(1536)  # pgvector vector column
embedding_model: Model that produced the vector (NULL for legacy rows)
chunk_metadata: Metadata (JSON, includes heading_path)
```

Indexes: `embedding` uses pgvector (cosine); `content` additionally has
`gin (content gin_trgm_ops)` for the keyword leg.

#### DocumentVersion (Snapshot Table)
```python
doc_id: Document ID
version: Version number (unique together with doc_id)
source: create / update / backfill / restore
change_note: What changed (e.g. "body 381→419 chars")
title / content / doc_type / status / severity / tags / collection_id: full snapshot
created_by / created_at
```

#### QueryHistory (Query History)
```python
query_id: Primary key
user_id: User ID
query_text: Query text
answer_text: Answer text
source_docs: Source document list
refused: Whether the answer was a refusal
is_test: Set when the request carried X-Zebra-Test: 1 (excluded from /metrics)
top_score / hit_count / latency_ms: retrieval and timing signals
```

---

## 📝 API Route Overview

| Method | Path | Description |
|---|---|---|
| POST | `/api/collections` | create collection |
| GET | `/api/collections` | list collections (paged) |
| GET/PUT/DELETE | `/api/collections/{id}` | read / update / delete (delete cascades documents and chunks) |
| POST | `/api/collections/{id}/rechunk` | rebuild every chunk in the collection |
| POST | `/api/documents` | **create and immediately chunk + embed** |
| GET | `/api/documents` | document list (paged, filterable by `collection_id`, type, status, severity, keyword) |
| GET/PUT/DELETE | `/api/documents/{id}` | read / update / delete |
| POST | `/api/documents/{id}/process` | idempotent re-chunk (incremental; `?force=true` re-embeds everything) |
| GET | `/api/documents/{id}/chunks` · `/{id}/chunks/{chunk_id}` | chunk preview / a single chunk |
| POST | `/api/documents/upload` | single file upload (`.md` / `.markdown` / `.txt` / `.pdf` / `.docx`) |
| POST | `/api/documents/upload-zip` | batch import (≤50 files) |
| GET | `/api/documents/{id}/versions` · `/versions/{n}` | version history / one version's body |
| POST | `/api/documents/{id}/versions/{n}/restore` | restore a version (rewrites content, rebuilds chunks, snapshots the restore) |
| POST | `/api/query` | Q&A: `{question, collection_ids?, doc_types?, top_k?, min_score?, hybrid?, rerank?, mmr?}` → `{answer, sources, query_id, refused, best_score}` |
| POST | `/api/query/stream` | **SSE**: `sources` → `delta`×N → `done`; a refusal emits only `refused` + `done` |
| GET | `/api/search` | **retrieval debug**: no LLM, returns similarity / rerank score / `via` / hybrid flag |
| POST | `/api/query/{query_id}/feedback` | record feedback for an answer |
| GET | `/api/query/feedback/cases` · `/feedback/stats` | feedback cases / aggregates |
| GET | `/api/metrics/daily` · `/api/metrics/summary` | quality dashboard (test traffic excluded) |
| GET | `/api/meta/routes` | route inventory, used by RBAC to sync permission points |

### Response and error conventions

- Success is `{code, message, data}`; lists are `{code, message, data: {total, records}}`.
- A missing record returns a **real HTTP 404** (no longer 200 with a body of `code: 404`), with the same
  envelope: `{"code": 404, "message": "Document not found", "data": null}`.
- Passing a non-existent `collection_id` on create/update is also a 404 (`Collection not found`), not a 500.
- Body validation errors stay FastAPI's default 422 `{"detail": [...]}`.
- `top_k` (1..20) is actually pushed down to retrieval; `sources` contains at most `top_k` entries.
- `DELETE /api/collections/{id}` cascades to documents and chunks and returns
  `{"deleted_documents": N, "deleted_chunks": M}`.
- Duplicate ingestion is an idempotent replacement (old chunks deleted first, so counts do not double);
  retrieval suppresses duplicate chunks of the same document by `(doc_id, content)`.
- `PUT /api/documents/{id}` with a changed `content` re-runs chunking + embedding (same idempotent
  replacement). **If embedding fails, the old chunks stay untouched** and the response message is
  `Document updated but re-indexing failed`. Title/status-only edits never touch chunks.
- The query vector must match `chunks.embedding` (1536 dims); a mismatch returns a **400** envelope
  naming the expected and actual dimension, instead of a 500.

---

## 📝 Usage Examples

### 1. 📄 Create Incident Document

```bash
curl -X POST http://localhost:4124/api/documents \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "title": "Kubernetes Pod Startup Failure Troubleshooting",
    "content": "Symptom: Pod status stuck at ContainerCreating...\nSteps: 1. Check if image exists 2. View events logs 3. Check resource quotas",
    "doc_type": "incident",
    "severity": "P1",
    "affected_systems": ["kubernetes", "docker"],
    "tags": ["container", "orchestration", "startup-failure"]
  }'
```

### 2. 🔍 RAG Intelligent Query

```bash
curl -X POST http://localhost:4124/api/query \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "question": "How to troubleshoot Kubernetes Pod startup failures?",
    "top_k": 5
  }'
```

**Response Example:**
```json
{
  "code": 200,
  "message": "Success",
  "data": {
    "answer": "Based on the knowledge base, the troubleshooting steps for Kubernetes Pod startup failures are: 1. Check if the image exists 2. View events logs 3. Check resource quotas [1].",
    "sources": [
      {
        "doc_id": 1,
        "title": "Kubernetes Pod Startup Failure Troubleshooting",
        "collection_id": 2,
        "content": "Symptom: Pod status stuck at ContainerCreating...",
        "chunk_index": 0,
        "score": 0.6123,
        "via": "both",
        "heading_path": "Symptom > Steps",
        "rerank_score": 0.8841
      }
    ],
    "refused": false,
    "query_id": 123
  }
}
```

If nothing relevant is found, `answer` explains the refusal, `sources` is empty and `refused` is `true` —
the same shape, so clients do not need a second code path.

### 3. 🗂️ Create Knowledge Collection

```bash
curl -X POST http://localhost:4124/api/collections \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "name": "Operations Incident Repository",
    "description": "Store production incident cases and solutions",
    "chunk_size": 500,
    "chunk_overlap": 50
  }'
```

---

## 🌐 Relationship with Other Zebra Services

```
ZebraAdmin (React 19)         ← Frontend management interface
    │  Ant Design 5 + TailwindCSS 4
    │
    │  HTTP (all requests through gateway)
    ▼
ZebraGateway (Go + Gin)       ← API Gateway
    │  JWT validation + Permission check
    │  Dynamic route proxy
    │
    ├──► ZebraRBAC (Python)       ← Permission Management Center
    │
    ├──► ZebraCICD (Go)           ← CI/CD Management
    │
    └──► ZebraRAG (This Project)  ← RAG Knowledge Base Service
         Python 3.11 + FastAPI 0.115
         PostgreSQL + pgvector + pg_trgm
         OpenAI-compatible channel (glm-5.2 / text-embedding-v4 / gte-rerank-v2)
    ├── PostgreSQL 17          ← Data persistence
    │   ├── zebra_rbac
    │   ├── zebra_gateway
    │   └── zebra_rag          ← RAG knowledge base data
    ├── GitLab CE 18.5
    ├── Jenkins 2.506
    └── Harbor 2.13
```

### Integration Method

#### ZebraGateway Route Configuration

Add to `ZebraGateway/config/configs.yaml`:

```yaml
services:
  - prefix: "/rag"
    target: "http://127.0.0.1:4124"
    rewrite: "/api"
```

#### RBAC Permission Configuration

Add function permissions to ZebraRBAC database:

```sql
INSERT INTO functions (func_name, uri, method_type, status) VALUES
('rag_document_list', '/rag/documents', 'GET', '0'),
('rag_document_create', '/rag/documents', 'POST', '0'),
('rag_query', '/rag/query', 'POST', '0');
```

---

## 🔁 Switching models: what is safe, what needs a rebuild

Only the **embedding** model touches stored data.

| What you change | Data migration? | Can it break silently? | How |
|---|---|---|---|
| Generation model (`rag.llm.model`) | no | no | platform config, effective in 30 s; **re-run the evaluation** afterwards (refusal habits and citation style change) |
| Rerank model (`rag.rerank.model`) | no | no — a failure falls back to the fused order | platform config; a wrong model only makes results worse, never errors |
| **Embedding model** (`rag.embedding.model`) | **yes, full rebuild** | **yes, without any error** | see below |

### Why an embedding change fails silently

`chunks.embedding` holds coordinates in one model's vector space. After a change, old vectors are not
comparable with new query vectors — mixed retrieval raises no error, it just returns nonsense. And the config
is hot: change `rag.embedding.model` and documents ingested 30 s later use the new model while everything
already stored is old.

Three protections:

1. `chunks.embedding_model` records which model produced each vector ;
2. ingestion refuses with **409** while the table still contains other models' vectors — `process`, content
   edits and uploads all stop instead of silently mixing spaces;
3. `GET /health` exposes the state:

```json
{"embedding_model": "text-embedding-v4", "embedding_dim": 1536,
 "chunk_models": ["text-embedding-v4"], "stale_chunks": 0, "embedding_consistent": true}
```

### Standard procedure

The rebuild and evaluation scripts live in the ZebraAgent repository (`deploy/scripts/`):

```bash
# 1) change the model (platform config centre), wait 30 s
# 2) inspect: stale_chunks=N, consistency false
python deploy/scripts/rebuild-embeddings.py

# 3) apply: force-rebuild document by document
python deploy/scripts/rebuild-embeddings.py --apply

# 4) re-run the evaluation; the 0.45 threshold may need recalibration
python deploy/scripts/kb-eval.py --run --label post-rebuild
```

`POST /api/documents/{id}/process?force=true` is the single-document version: delete this document's chunks,
then re-embed the whole document.

> During a rebuild the table is half old, half new, so retrieval results cannot be trusted — pick a quiet
> window. The column is `vector(1536)`: a model with a different dimension needs a column change, otherwise
> writes fail outright (which at least is loud).

---

## 📈 Performance Metrics

### API Response Time (Estimated)

| Operation        | Response Time | Description                        |
| ---------------- | ------------- | ---------------------------------- |
| Create document  | 1-3 seconds   | Including embedding processing     |
| Document list    | <100ms        | Database query                     |
| RAG query        | 2-5 seconds   | Vector retrieval + LLM generation  |
| Health check     | <50ms         | Status check                       |

### Resource Planning

| Resource   | Minimum  | Recommended |
| ---------- | -------- | ----------- |
| CPU        | 2 cores  | 4+ cores    |
| Memory     | 4 GB     | 8 GB+       |
| Storage    | 20 GB    | 100 GB+     |
| Database   | Single node | Master-slave replication |

---

## 📌 Important Notes

- Requires **Python 3.11+** or higher
- Uses **PostgreSQL 15+** database, requires **pgvector** and **pg_trgm** extensions
- **`SECRET_KEY` must match ZebraGateway's `JWTSecret`**
- In production, update sensitive information in `.env` file (API keys, database passwords, etc.)
- The embedding/chat provider needs a valid API key
- All API requests must go through ZebraGateway, with headers containing `X-User-Id` and `X-User-Name`
- Default embedding dimension is **1536**, matching `vector(1536)`; `text-embedding-v4` must be asked for
  1536 explicitly (its default is 1024, and writing 1024 dims into the column fails)
- The relational `status` column carries business state (`draft/published/archived`) plus `failed`;
  whether a document was indexed is visible from its chunk count, not from `status`

---

## ☑️ TODO List

- [ ] Frontend interface development (document management, Q&A UI)
- [ ] Query caching (Redis integration)
- [ ] Batch document processing optimization
- [ ] SOP template rendering functionality (variable substitution)
- [ ] Knowledge statistics and analysis
- [ ] Monitoring and alerting integration (Prometheus)
- [ ] Broader test coverage (the current suite covers API, ingestion, retrieval, chunking, versions, rate limiting)
- [ ] Knowledge graph construction
- [ ] Multi-modal support (images, logs)
- [ ] Local model support (Ollama integration)

---

## 🤝 Contributing Guide

We welcome contributions in any form! If you have suggestions or find bugs, please submit an Issue.
To contribute code improvements:

1. Fork this repository
2. Create a feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Submit a Pull Request

---

## 💬 Contact & Support

- **Report Issues**: Please use GitHub Issues
- **Join Discussion**: Participate in GitHub Discussions
- **Submit Feedback**: We welcome Pull Requests of any kind

---

## ⚠️ Known Limitations

- **MMR is off by default.** Enabling it raises top-5 document coverage from 2.42 to 2.75, but Recall drops
  100% → 98% and MRR 0.967 → 0.957 (for "how do I roll back a release" the target document falls out of the
  top 5). Pass `mmr=true` per request when you need diversity.
- **Rate limiting is per process.** The sliding window lives in memory, so it only holds for a single
  instance/single worker; with several replicas it must move to the gateway or Redis. Without the gateway,
  identity falls back to `X-User-Id` and then `anonymous`, which is trivially spoofable — do not expose the
  service directly.
- **Ingestion has no retry queue.** Embedding failures are surfaced, not swallowed: a failed create leaves
  the document with `status=failed` (or, on update, the old chunks untouched and a
  `Document updated but re-indexing failed` message). Recovering means calling
  `POST /api/documents/{id}/process` manually.
- **`status` still has a non-enumerated value.** The documented values are `draft/published/archived`, but
  ingestion failures write `failed`; clients must tolerate it.
- **Rerank failures are silent.** A broken rerank model does not error — it falls back to the fused order, so
  quality drops without any signal except the quality dashboard and evaluation.
- **The vector column is fixed at `vector(1536)`.** A model with a different dimension needs a schema
  migration; writes will otherwise fail.
- **PDF extraction is text-layer only.** Scanned PDFs produce no text and are reported per file ("no text
  extracted"), they are not OCR'd.
- **Ingestion is sequential per document** (the provider caps an embedding request at 10 inputs), so a very
  long document is many calls in a row.
- **No query-result cache.** Every Q&A costs one embedding, one rerank and one generation.

---

## 📄 License

This project is licensed under the Apache License 2.0 — see [LICENSE](./LICENSE) for the full text and
[NOTICE](./NOTICE) for attribution.

---

## 🧪 Testing & Quality

```bash
PG_SERVER=127.0.0.1:15432 pytest      # 118 tests, ~100 s
```

- **118 passing tests** (`pytest`) against a dedicated `zebra_rag_test` database with deterministic fake
  embeddings, so the suite runs offline and repeatably. The bootstrap aborts the session if the resolved
  database name does not end in `_test`.
- Coverage by area: `test_documents_api`, `test_collections_api`, `test_query_api`, `test_ingest`,
  `test_retrieval`, `test_chunking`, `test_version_retention`, `test_zip_import`, `test_rate_limit`,
  `test_quality_metrics`.
- **End-to-end evaluation**: 23 corpus documents, 64 cases, run with the scripts in ZebraAgent
  (`deploy/scripts/kb-eval.py`).

| Configuration | Recall@5 | MRR@5 | Refusal | False refusal | Citation |
|---|---|---|---|---|---|
| Vector only | 98.0% | 0.913 | 100% | 6.0% | 94.0% |
| Hybrid (RRF) | 100% | 0.922 | 100% | 0% | 100% |
| **+ rerank** | **100%** | **0.967** | 100% | 0% | 100% |
| + MMR (off by default) | 98.0% | 0.957 | 100% | 0% | 100% |

Refusal is judged on the first ~120 characters of the answer: models often state "no material" and then add
adjacent content, so a whole-answer substring check counts those as misses.

---

## 🔐 Credentials & configuration

This repository contains **no real credentials**:

- `.env` is gitignored; there is no committed template — copy the block from Quick Start and fill in your own
  values.
- Everything sensitive (API keys, database passwords, JWT secret) is injected through environment variables
  or the platform config centre.

| Variable | Purpose |
|---|---|
| `SECRET_KEY` | JWT signing key — must match ZebraGateway's `JWTSecret` |
| `PG_SERVER` / `PG_USER` / `PG_PASSWORD` / `PG_DB` | PostgreSQL connection |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` / `LLM_API_ENDPOINT` | Model provider (overridable at runtime via `rag.llm.*` / `rag.embedding.*`) |
| `NACOS_*` | Optional config centre / service registration |

> Early commits may still contain plaintext values. The repository is private, but **rotating** the model key
> and database credentials and keeping the new values only in your local `.env` is the safer default.

## 🔗 Related repositories

The platform is split by repository, all hosted in the private ZebraOps GitLab group:

| Repository | Role |
|---|---|
| [zebra-admin](https://gitlab.com/zebra-ops/zebra-admin) | Frontend console |
| [zebra-gateway](https://gitlab.com/zebra-ops/zebra-gateway) | Gateway (auth + reverse proxy) |
| [zebra-rbac](https://gitlab.com/zebra-ops/zebra-rbac) | Identity and permission centre |
| [zebra-cicd](https://gitlab.com/zebra-ops/zebra-cicd) | Release / Kubernetes execution hub |
| [zebra-rag](https://gitlab.com/zebra-ops/zebra-rag) | Knowledge base and retrieval (this repo) |
| [zebra-agent](https://gitlab.com/zebra-ops/zebra-agent) | AI layer: MCP tool surface + assistant |
| [zebra-alert](https://gitlab.com/zebra-ops/zebraalert) | Alert intake and response |
| [zebra-job](https://gitlab.com/zebra-ops/zebrajob) | Scheduler and orchestration |
| [zebra-ops](https://gitlab.com/zebra-ops/zebraops) | Project front door + one-command demo stack |
| [zebra-web](https://gitlab.com/zebra-ops/zebraweb) | Marketing site |

## 📚 Documentation

- Design system and frontend conventions: `DESIGN.md`
- Platform architecture, AI-native design, operations manual, roadmap: `ZebraAgent/docs/` (ARCHITECTURE / AI-NATIVE / OPERATIONS / ROADMAP)
- Project front door and one-command demo stack: `../zebra-ops`
