<div align="center">
  <h1>Zebra-RAG</h1>
  <span>中文 | <a href="./README.en.md">English</a></span>
  <br/><br/>
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi&logoColor=white" />
  <img src="https://img.shields.io/badge/PostgreSQL-15+-4169E1?logo=postgresql&logoColor=white" />
  <img src="https://img.shields.io/badge/pgvector-Latest-FF6B6B?logo=postgresql&logoColor=white" />
  <img src="https://img.shields.io/badge/SQLAlchemy-2.0-CC2927?logo=sqlalchemy&logoColor=white" />
  <img src="https://img.shields.io/badge/License-Apache%202.0-blue" />
</div>

---

<!-- zebra-platform-map: 各仓库同一份，改一处要跟着改其余 9 个 -->
> **ZebraOps 平台的一个服务。** 官网 <https://web.zops.org.cn> · 系统文档 <https://web.zops.org.cn/docs.html> · 一条命令起全套演示见 [ZebraDemo](https://gitlab.com/zebra-ops/zebraops)

| 服务 | 职责 | 端口 |
| --- | --- | --- |
| [ZebraGateway](https://gitlab.com/zebra-ops/zebra-gateway) | 唯一入口：JWT 认证、动态路由、白名单、访问日志 | 4121 |
| [ZebraRBAC](https://gitlab.com/zebra-ops/zebra-rbac) | 用户 / 部门 / 角色 / 权限点 / 菜单树 | 4122 |
| [ZebraCICD](https://gitlab.com/zebra-ops/zebra-cicd) | 应用、构建、发布、K8s 集群与主机 | 4123 |
| [**ZebraRAG**](https://gitlab.com/zebra-ops/zebra-rag) | 知识库、切片、检索、评测 | 4124 |
| [ZebraAgent](https://gitlab.com/zebra-ops/zebra-agent) | 智能体、MCP 工具面、小马助手 | 4125 |
| [ZebraAlert](https://gitlab.com/zebra-ops/zebraalert) | 告警接入、归一、降噪、值班、事件 | 4127 |
| [ZebraJob](https://gitlab.com/zebra-ops/zebrajob) | 调度内核、多步编排、审批、重试 | 4128 |
| [ZebraAdmin](https://gitlab.com/zebra-ops/zebra-admin) | 控制台（React，唯一前端） | 4120 |
| [ZebraWeb](https://gitlab.com/zebra-ops/zebraweb) | 官网（静态单页，双语） | 5173 |
| [ZebraDemo](https://gitlab.com/zebra-ops/zebraops) | 演示栈编排 + 项目总览 | 8080 |

## 📖 项目简介

**Zebra-RAG** 是一个面向 DevOps/SRE 场景的 RAG（检索增强生成）知识库服务，支持故障案例管理、SOP 模板、智能问答与「问得出出处」的流式回答。基于 PostgreSQL + pgvector 构建向量存储，检索走**混合（向量 + 关键词 RRF）+ rerank**，生成走百炼兼容通道（`glm-5.2` / `text-embedding-v4` / `gte-rerank-v2`），模型与阈值都可经平台配置中心热改。

> 项目主页：[https://gitlab.com/zebra-ops/zebra-rag](https://gitlab.com/zebra-ops/zebra-rag)

---

## ✨ 核心特性

- 🎯 **运维场景定制** — 故障案例(incident)、SOP(sop)、指南(guide)、最佳实践(best_practice) 四类文档
- 🔍 **RAG 智能问答** — 向量检索 + LLM 生成，精准定位知识并生成答案
- 🧩 **结构化分块** — 按 Markdown 标题层级切、代码块/表格**整块不拆**，块前带 `heading_path`（`重启服务 SOP > 执行步骤`）；入库按文档所属**集合的 `chunk_size`/`chunk_overlap`** 分块，字段为空回退全局配置
- 🔎 **混合检索** — 向量（pgvector 余弦）+ 关键词（`pg_trgm`）双路并行，**加权 RRF** 融合，专有名词（`OOMKilled` / `Seconds_Behind_Master`）不再漏召回
- 🎚️ **rerank** — 百炼 `gte-rerank-v2` 对融合结果重排（MRR 0.922 → 0.967），失败自动退回融合顺序
- 🛡️ **阈值拒答** — `MIN_SCORE=0.45` 先挡一道，模型再自己判断；答不出来就明确拒答，不编造操作步骤
- ♻️ **增量索引** — 改一节只重嵌一节（实测 4 块 → 复用 3 / 新嵌 1）
- 🕰️ **版本回滚** — 每次写入存全量快照，可看内容、可回滚（回滚后自动重建切片）
- 🌊 **流式输出** — SSE 先给出处再逐字吐答案，首字 1.3–3.5 秒
- 📏 **可评测** — 64 用例 / 23 篇语料，Recall@5 / MRR@5 / 拒答准确率 / 误拒率 / 引用率五项指标
- 📥 **创建即入库** — `POST /api/documents` 会当场分块 + 嵌入，`status` 变 `processed`（失败变 `failed` 并记日志）；`PUT` 改 `content` 会重跑分块（幂等替换），正文没变则不动块
- 📌 **可回溯出处** — 问答返回的 `sources` 带 `title` / `collection_id`，不只是一个 `doc_id`
- 🔐 **JWT 认证** — HS256 算法，与 ZebraGateway 无缝集成
- 📊 **向量存储** — PostgreSQL + pgvector，无需额外向量数据库
- 🌐 **配置中心** — Nacos 集成，配置优先级: Nacos > 本地 .env > 默认值
- 🚀 **异步架构** — FastAPI + SQLAlchemy 2.0 AsyncSession，高性能异步 I/O
- 📋 **RESTful API** — 统一响应格式，自动校验，Swagger/ReDoc 文档
- 🏢 **多租户支持** — 组织隔离、集合管理、权限控制
- ⚡ **模板系统** — 故障案例模板、SOP 标准流程模板

---

## 🛠️ 技术栈

| 类别 | 技术 / 版本 |
|------|-------------|
| **语言** | Python 3.11+ |
| **Web 框架** | [FastAPI](https://fastapi.tiangolo.com/) 0.115（异步 ASGI 框架） |
| **ORM** | [SQLAlchemy](https://www.sqlalchemy.org/) 2.0 + AsyncSession（异步会话） |
| **数据库驱动** | [asyncpg](https://magicstack.github.io/asyncpg/) 0.30 + [psycopg2-binary](https://www.psycopg.org/) 2.9.10 |
| **数据库** | PostgreSQL 15+（`zebra_rag` 库，需安装 pgvector 扩展） |
| **向量存储** | [pgvector](https://github.com/pgvector/pgvector)（PostgreSQL 扩展） |
| **数据校验** | [Pydantic](https://docs.pydantic.dev/) v2 + pydantic-settings 2.6 |
| **认证方式** | JWT（HS256 算法），[python-jose](https://python-jose.readthedocs.io/) |
| **LLM** | 腾讯 CodingPlan glm-5（Embedding + Chat） |
| **ASGI 服务器** | [Uvicorn](https://www.uvicorn.org/) 0.32 |
| **配置中心** | Nacos 2.x（`nacos-sdk-python` 3.2.0） |

---

## 🧭 在 ZebraOps 中的位置

知识库与检索服务：文档入库 → 智能分块 → embedding → pgvector → 带引用的问答。

![RAG 全景](docs/diagrams/rag/d0-overview.png)

*一条完整的 RAG 流水线：上面是入库（文档 → 切片 → 向量 → pgvector），下面是问答（提问 → 检索 → 生成 → 带引用的答案）。*


### 入库链路（写）

文档进来之后：结构切片 → 与库内块比对 → **只嵌变化的部分** → 写 chunks + 存版本快照。

![入库链路](docs/diagrams/rag/d1-ingest.png)

- 切片：`StructureChunker`，`chunk_size=500` / `overlap=50`，代码块与表格整块不拆，块前带 `《A > B》` 标题路径
- 比对：按内容精确匹配复用（`deque` 按重数），改一节 4 块 → 复用 3 / 新嵌 1
- 拦口：库内存在别的模型的向量时**直接 409**，不让新旧向量混着写（见下方「换模型」）

### 检索链路（读）

两路并行召回 → 加权 RRF 融合 → rerank 精排 → 阈值过滤，最后只留 5 个片段。

![检索链路](docs/diagrams/rag/d2-retrieval.png)

| 环节 | 实现 | 参数 |
|---|---|---|
| 向量路 | `pgvector` 余弦 | `ORDER BY embedding <=> q` |
| 关键词路 | `pg_trgm` + 强词条置顶 | 长标识符（`OOMKilled` / `Seconds_Behind_Master`）单列一档 |
| 融合 | 加权 RRF | `Σ w/(60+rank)`，平手用 `chunk_id` 定序 |
| 精排 | `gte-rerank-v2` | 失败**静默退回融合顺序** |
| 阈值 | `MIN_SCORE=0.45` | 低于直接拒答，不调模型 |

实测（64 用例）：纯向量 Recall 98% / MRR 0.913 → 混合 100% / 0.922 → **+rerank 100% / 0.967**，误拒率 6% → 0%。

### 生成与输出

![生成与输出](docs/diagrams/rag/d3-generation.png)

上下文按 `[n] 《标题》` 编号 → `glm-5.2` 只依据资料作答并要求标引用 → SSE 先出处、再逐字输出（首字实测 1.3–3.5s）。

### 质量看板

答案好不好，靠三个指标判断（缺一个都会误判）：

| 指标 | 涨了说明什么 | 接口 |
|---|---|---|
| 拒答率 | 语料覆盖不足，或问法超出语料 | `GET /metrics/daily` `GET /metrics/summary` |
| top1 相似度均值 | 掉 = 勉强召回，拒答率还没动但答案已在变差 | 同上（已排除拒答样本） |
| p95 端到端耗时 | rerank / 模型变慢，别急着怀疑数据库 | 同上 |

**测试流量不进看板**：请求带 `X-Zebra-Test: 1` 时记录 `is_test=true`，`/metrics/*` 与反馈统计一律排除。
没有这条时，跑一次冒烟就能把拒答率推到 38%，第二天早上推给用户的是假告警。

`summary` 会给近 N 天 vs 前 N 天的**环比**——只看单个数没意义，「从 6% 涨到 18%」才说明出事了。
`deploy/scripts/rag-quality-alert.py` 按阈值判红并退出非 0，由每日 cron 推送到飞书。

### 版本保留

`document_versions` 存全量快照，长期高频改动会让表与备份无限增长。配置项
`rag.version_keep`（默认 20，0 = 不裁剪）在每个快照写入后裁掉更早的版本——
保留的是**最新 N 个**，因为回滚要找的是最近状态。实测 keep=2 时改 4 次只留 v4/v5。

### 限流（防手滑，不是防攻击）

| 桶 | 默认 | 触发时 |
|---|---|---|
| 问答 `POST /query*` | 每用户 30 次/分钟 | 429 + `Retry-After` |
| 入库 `POST /documents*`、`/collections*` | 每用户 60 次/小时 | 同上 |

按**用户**计（网关校验过的 `X-User-Id`），GET 一律放行；`0` = 不限制。
实现在进程内存里（单实例单进程），多副本部署时要挪到网关/Redis——这点写在注释里，不假装通用。

### 镜像与构建

```
bash scripts/build-push-image.sh            # 构建（打 <SHA> 与 latest 两个 tag）
bash scripts/build-push-image.sh --push     # 再推到本机 registry 127.0.0.1:5000/zebraops/zebra-rag
bash scripts/build-push-image.sh --push --run   # 推完起容器验 /health，然后删掉
```

实测：镜像 **572MB**、构建约 6 分钟（首次，走清华 pip 源）、容器 `/health` 200 且能连宿主 PG
（`chunk_models` 从库里读到 `text-embedding-v4`、`embedding_consistent=true`）。

**容器化后要注意一处**：控制面 `agent_api`（4125）只绑 `127.0.0.1`，容器里访问
`host.docker.internal:4125` 是不通的（`Network is unreachable`），所以容器内 `/health` 会显示
`config_source=file`。要么把 4125 绑 `0.0.0.0`，要么让两者在同一个 compose 网络里。

### 部署与依赖（真实端口）

![部署与依赖](docs/diagrams/rag/d4-deployment.png)

| 组件 | 端口 | 说明 |
|---|---|---|
| ZebraAdmin | 4120 | 文档页 / 问答页 / 召回调试页 |
| ZebraGateway | 4121 | `/rag` 反代（`rewrite=/api`）+ on-behalf-of 鉴权 |
| **ZebraRAG** | **4124** | 本服务 |
| 小马 | 4126 | 通过 MCP 调 `rag_query` / `rag_documents` / `rag_document_create` |
| PostgreSQL | 15432 | `vector` + `pg_trgm` 两个扩展 |
| platform_config | — | 23 项，30 秒热拉（`remote_config.KEY_MAP`） |
| 百炼 | 外网 | 三模型同一把 key：embedding / rerank / glm |

> 4 张图的源文件在本仓库 `docs/diagrams/rag/`（SeeCode JSON，改字可重出），
> 更详细的「节点 → 代码位置」对照表见 `ZebraAgent/docs/RAG-ARCHITECTURE.md`。

**RAG 已接入网关与小马**。

| 接线点 | 状态 | 证据 |
|---|---|---|
| 网关路由 | ✅ `prefix=/rag → host.docker.internal:4124`，`rewrite=/api` | `POST http://127.0.0.1:4121/rag/query` 返回 200，答案带 `[1][2]`、出处 3 条（同一个问题直连 4124 `/api/query` 结果一致） |
| MCP 工具 | ✅ 3 个：`rag_query`(POST `/rag/query`)、`rag_documents`(GET `/rag/documents`)、`rag_document_create`(POST `/rag/documents`) | `agent_tool` 表 3 行，`service=rag` |
| 小马可调用 | ✅ | `python mcp_server/rag_tool_check.py` 返回 5 步重启流程 + 出处《重启服务 SOP v3》+ `query_id=986` |


---

## ⚡ 快速开始

### 1. 获取代码

```bash
git clone https://gitlab.com/zebra-ops/zebra-rag.git
cd ZebraRAG
```

### 2. 安装依赖

```bash
python -m venv venv
source venv/bin/activate  # Linux/Mac
# or
venv\Scripts\activate.bat # Windows

pip install -r requirements.txt
```

### 3. 环境变量配置

在项目根目录创建 `.env` 文件：

```env
# 数据库配置
PG_SERVER=localhost:5432
PG_USER=postgres
PG_PASSWORD=your_password
PG_DB=zebra_rag

# JWT 配置（须与 ZebraGateway 保持一致）
SECRET_KEY=dev-only-change-me=
ALGORITHM=HS256

# 腾讯 CodingPlan API 配置
LLM_PROVIDER=tencent
OPENAI_API_KEY=sk-your-api-key
OPENAI_API_BASE=https://api.lkeap.cloud.tencent.com/coding/v3
LLM_MODEL=glm-5
EMBEDDING_MODEL=glm-5

# 可选：Nacos 配置中心
NACOS_SERVER_ADDR=localhost:8848
NACOS_NAMESPACE=
NACOS_USERNAME=nacos
NACOS_PASSWORD=nacos
```

> `SECRET_KEY` 须与 ZebraGateway 的 `JWTSecret` 保持一致。

### 4. 初始化数据库

```sql
-- 创建数据库
CREATE DATABASE zebra_rag;

-- 连接数据库
\c zebra_rag

-- 安装 pgvector 扩展
CREATE EXTENSION IF NOT EXISTS vector;
```

### 5. 运行迁移

```bash
alembic upgrade head
```

### 6. 启动服务

```bash
./start.sh
```

启动脚本会自动：
- 检查并创建虚拟环境
- 安装依赖
- 注入 Nacos 连接参数
- 以 `127.0.0.1:4124` 启动 Uvicorn

如果需要手动启动：

```bash
source venv/bin/activate
venv/bin/python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 4124
```

---

## 🔧 Nacos 集成

ZebraRAG 已接入 Nacos 2.x，用于统一配置管理和服务注册发现。

### 配置优先级

```
Nacos 配置 > 本地 .env > 代码默认值
```

### Nacos 配置项

在 Nacos 中创建 `zebra-rag.yaml`（Group: DEFAULT_GROUP）：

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

## 🔗 API 文档

启动服务后，访问以下 URL 查看 API 文档：

- **Swagger UI**: [http://localhost:4124/docs](http://localhost:4124/docs)
- **ReDoc**: [http://localhost:4124/redoc](http://localhost:4124/redoc)

### 主要接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/collections` | 建集合 |
| GET/PUT/DELETE | `/api/collections/{id}` | 集合读写删 |
| POST | `/api/documents` | **建文档并立即分块 + 嵌入** |
| GET | `/api/documents?collection_id=` | 文档列表（分页） |
| POST | `/api/query` | 问答：`{question, collection_ids?, doc_types?, top_k?, hybrid?, rerank?, mmr?}` → `{answer, sources, query_id}` |
| POST | `/api/query/stream` | **流式问答（SSE）**：`sources` → `delta`×N → `done`；拒答只发 `refused` + `done` |
| GET | `/api/search` | **召回调试**：只检索不调 LLM，返回相似度 / 重排分 / 命中路径（`via`）/ hybrid 标记 |
| GET | `/api/documents/{id}/chunks` | 切片预览（序号 / 字数 / 是否向量化 / 正文） |
| POST | `/api/documents/upload` · `/upload-zip` | 上传单文件 / 批量导入（≤50 文件，只认 md/txt/pdf/docx） |
| POST | `/api/documents/{id}/process` | 幂等重建切片（**走增量：只重嵌变化过的块**） |
| GET | `/api/documents/{id}/versions` · `/versions/{n}` | **版本历史** / 某版本正文 |
| POST | `/api/documents/{id}/versions/{n}/restore` | 回滚到某版本（覆盖正文 + 重建切片 + 新增 restore 快照） |

### 响应与错误约定

- 成功响应统一 `{code, message, data}` 信封；列表为 `{code, message, data: {total, records}}`。
- 记录不存在返回**真实 HTTP 404**（不再是 200 + body `code:404`），body 仍是同一信封：
  `{"code": 404, "message": "Document not found", "data": null}`
- 建/改文档时传入不存在的 `collection_id` 同样 404（`Collection not found`），不再冒 500。
- 请求体校验失败仍是 FastAPI 默认的 422 `{"detail": [...]}`。
- `POST /api/query` 的 `top_k`（1..20）会真正下推给向量检索，`sources` 最多 `top_k` 条。
- `DELETE /api/collections/{id}` 会级联删除该集合下的文档与分块，
  `data` 回传 `{"deleted_documents": N, "deleted_chunks": M}`。
- 同一文档重复入库是幂等替换（先删旧块再写新块），不会让块翻倍；
  检索结果按 `(doc_id, content)` 抑制同文档重复块。
- `PUT /api/documents/{id}` 改了 `content` 会重跑分块 + 嵌入（同样是幂等替换）；
  嵌入失败时旧块原样保留，响应 `message` 为 `Document updated but re-indexing failed`。
  只改标题/状态时不触碰分块。
- 检索向量维度必须与 `chunks.embedding`（1536）一致，否则 `POST /api/query`
  回 **400** 信封（`{"code":400,"message":"查询向量维度不一致：期望 1536 维，实际 N 维"}`），不再冒 500。

### 经网关访问

网关 `service_routes` 里有 `/rag → http://<host>:4124, rewrite=/api`，所以外部统一用 `/rag/*`：

```bash
curl -s -X POST http://127.0.0.1:4121/rag/query \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"question":"重启服务的步骤","top_k":3}'
```

MCP 侧对应一个工具 `rag_query`（见 ZebraAgent 仓库 `mcp_server/zebra_mcp/knowledge_tools.py`）。

---

## 🔁 换模型：哪些能直接换，哪些要先重建

模型分三类，影响面完全不同——**只有 embedding 会动到数据**。

| 换什么 | 数据要迁？ | 会不会坏 | 怎么换 |
|---|---|---|---|
| 生成模型（`rag.llm.model`） | 不用 | 不会，直接换 | 平台配置中心，30 秒生效；换完**必须重跑评测**（拒答倾向/引用习惯会变） |
| 重排模型（`rag.rerank.model`） | 不用 | 不会，失败自动退回融合顺序 | 平台配置中心；换错只会变差不会报错，同样要跑评测 |
| **embedding 模型**（`rag.embedding.model`） | **要，全量重建** | **会，而且不报错** | 见下面的流程 |

### embedding 换模型为什么会「静默坏」

`chunks.embedding` 里的向量是某个模型在某个向量空间里的坐标。换模型后，旧向量和新查询向量不可比——混在一起检索**不会报错**，只会给出随机结果。

更危险的是配置是**热生效**的：页面上一改 `rag.embedding.model`，30 秒后新入库的文档就用新模型，而库里的老块还是旧向量。

所以现在有三道保护：

1. **`chunks.embedding_model` 记下每块用的是哪个模型**；
2. **入库时校验**：库里只要还有别的模型的向量，`process` / 改正文 / 上传一律返回 **409**，并给出修法，不再静默写入；
3. **`GET /health` 暴露一致性**：

```json
{"embedding_model": "text-embedding-v4", "embedding_dim": 1536,
 "chunk_models": ["text-embedding-v4"], "stale_chunks": 0, "embedding_consistent": true}
```

### 换 embedding 的标准流程

```bash
# 1) 改模型（平台配置中心 / PUT /api/settings），等 30 秒
# 2) 看现状：会显示 stale_chunks=N、一致性 ❌
python deploy/scripts/rebuild-embeddings.py

# 3) 确认后执行（逐篇 force 重建，23 篇/80 块约 10 秒）
python deploy/scripts/rebuild-embeddings.py --apply

# 4) 重跑评测，确认检索质量没退（换模型后阈值 0.45 可能需要重新标定）
python deploy/scripts/kb-eval.py --run --label post-rebuild
```

`POST /api/documents/{id}/process?force=true` 是单篇版本：先删该文档切片，再整篇重嵌。

> 注意：重建期间库内是「半新半旧」，检索结果不可信，挑没人用的时候跑。
> 另外 `chunks.embedding` 的维度是写死在 `vector(1536)` 上的——**换成不同维度的模型要改列**，否则写入直接失败（这个反而安全，至少你知道出事了）。

## 🧪 本地联调（无真实模型额度时）

`ZebraAgent/tools/stub_model_server.py` 提供的本地桩实现了：

- `/v1/chat/completions`：不带 `tools` 的纯文本请求 → 回一段基于检索内容的答案
- `/v1/embeddings`：1536 维**词袋哈希**向量（确定性、L2 归一化）

在 `deploy/local/stack.env` 里把 `OPENAI_API_BASE` / `LLM_API_ENDPOINT` 指到 `http://127.0.0.1:4199`
即可全链路跑通。注意：词袋向量只反映**字面重合**，能验证链路，不能评估检索质量。

## 🌳 目录结构

```
ZebraRAG/
├── app/
│   ├── main.py                   # FastAPI 入口（lifespan、CORS、路由挂载）
│   ├── api/                      # API 路由定义
│   │   └── v1/
│   │       ├── router.py         # 路由注册
│   │       └── endpoints/        # API 端点
│   │           ├── documents.py         # 文档管理 CRUD
│   │           ├── collections.py       # 集合管理 CRUD
│   │           └── query.py             # RAG 智能问答
│   ├── core/                     # 核心配置
│   │   ├── config.py             # pydantic-settings 配置
│   │   ├── nacos_client.py       # Nacos 客户端
│   │   └── rag/                  # RAG 核心模块
│   │       ├── embeddings_tencent.py    # 腾讯 Embedding 服务
│   │       ├── llm_client.py            # 腾讯 LLM 客户端
│   │       ├── chunking.py              # 文本分块策略
│   │       ├── retrieval.py             # 向量检索服务
│   │       └── pipeline.py              # RAG 管道编排
│   ├── models/                   # SQLAlchemy ORM 模型
│   │   ├── document.py           # Document, Chunk, Collection
│   │   └── template.py           # IncidentTemplate, SOPTemplate
│   ├── schemas/                  # Pydantic 请求/响应 Schema
│   │   ├── response.py           # 统一响应格式
│   │   └── document.py           # 文档相关 Schema
│   ├── crud/                     # 数据访问层（CRUD 操作）
│   └── db/                       # 数据库配置
│       └── session.py            # AsyncSession 工厂
├── migrations/                   # Alembic 数据库迁移
│   └── versions/
│       └── 001_initial.py        # 初始化表结构
├── config/
│   └── nacos_config_template.yaml # Nacos 配置模板
├── alembic.ini                   # Alembic 配置文件
├── requirements.txt              # Python 依赖清单
├── .env                          # 环境变量配置（不入 git）
├── start.sh                      # 启动脚本
└── README.md                     # 项目文档
```

---

## 📋 功能模块

### 📄 文档管理

- 文档 CRUD（创建、读取、更新、删除）
- 四类文档类型：incident(故障案例)、sop(标准流程)、guide(指南)、best_practice(最佳实践)
- 严重程度标签（P0/P1/P2/P3）
- 受影响系统标记
- 灵活标签体系

### 🗂️ 集合管理

- 知识集合创建与配置
- 集合级别嵌入模型配置
- 分块参数设置（chunk_size、overlap）——**入库时按文档所属集合的配置分块**，字段为空回退全局
- 多租户组织隔离

### 🔍 RAG 智能问答

完整链路（全部实测）：

```
切片（StructureChunker） → 真 embedding（text-embedding-v4，1536 维，显式传 dimensions）
  → 混合检索（向量 + pg_trgm，加权 RRF） → rerank（gte-rerank-v2）
  → 阈值过滤（0.45）→ MD5 去重 → 《标题》+[n] 组上下文
  → glm-5.2 生成（要求每条结论标 [n]）→ 流式 / 非流式两条出口
```

- 上下文重复内容按 MD5 去重，出处带 `title` / `collection_id` / `chunk_index` / `score`
- 支持集合、文档类型过滤；集合级权限在 `scope.py` 统一拦截
- 查询历史落 `query_history`

### 🧠 结构化分块（`app/core/rag/chunking.py`）

- **按标题层级切**（`# / ## / ###`），每个块记 `heading_path`
- **代码块、表格整块不拆** —— 拆开会把命令拆成两半，检索到也没法照做
- 超长段落才按 `chunk_size` 切，切点优先落在段落边界
- 空 / 纯空白正文不产出任何分块

### ♻️ 增量索引

按 `content` 精确匹配复用已有块，只嵌新增/变化的。日志：

```
文档 14 增量索引：共 4 块，复用 3，新嵌入 1，删除 0
```

改一个错字那一块仍要重嵌（向量确实变了），但其余块不再重复付费。

### 🕰️ 版本历史（`document_versions`）

每次写入存全量快照（标题/正文/类型/状态/标签/集合）。**首次改动前先补一份 `backfill` 快照** ——
否则第一个版本存的是改后内容，旧内容永久消失。回滚会重建切片（走增量，切回旧内容时零嵌入）。

---

## 📊 数据库设计

### 核心表结构

#### Collection（知识集合）
```python
collection_id: 主键
name: 集合名称
description: 描述
embedding_model: 嵌入模型（默认 text-embedding-3-small）
chunk_size: 分块大小（默认 500）
chunk_overlap: 重叠大小（默认 50）
org_id: 组织 ID（多租户）
```

#### Document（文档表）
```python
doc_id: 主键
title: 标题
content: 内容
doc_type: 文档类型（incident/sop/guide/best_practice）
status: 状态（draft/published/archived）
severity: 严重程度（P0/P1/P2/P3）
affected_systems: 受影响系统（JSON）
tags: 标签（JSON）
org_id: 组织 ID
author_id: 作者 ID
collection_id: 集合 ID
version: 版本号
```

#### Chunk（分块表）
```python
chunk_id: 主键
doc_id: 文档 ID（外键）
collection_id: 集合 ID
content: 分块内容
chunk_index: 分块顺序
embedding: Vector(1536)  # pgvector 向量列
chunk_metadata: 元数据（JSON，含 heading_path）
```

索引：`embedding` 走 pgvector（余弦），`content` 上另建 `gin (content gin_trgm_ops)` 供关键词路使用。

#### DocumentVersion（版本快照）
```python
doc_id: 文档 ID
version: 版本号（与 doc_id 唯一）
source: create / update / backfill / restore
change_note: 变更说明（如「正文 381→419 字」）
title / content / doc_type / status / severity / tags / collection_id: 全量快照
created_by / created_at
```

#### QueryHistory（查询历史）
```python
query_id: 主键
user_id: 用户 ID
query_text: 查询文本
answer_text: 答案文本
source_docs: 来源文档列表
```

---

## 📝 API 路由一览

| 前缀 | 说明 |
|------|------|
| `POST /api/documents` | 创建文档 |
| `GET /api/documents` | 文档列表（支持过滤） |
| `GET /api/documents/{id}` | 文档详情 |
| `PUT /api/documents/{id}` | 更新文档 |
| `DELETE /api/documents/{id}` | 删除文档 |
| `POST /api/collections` | 创建集合 |
| `GET /api/collections` | 集合列表 |
| `PUT /api/collections/{id}` | 更新集合 |
| `DELETE /api/collections/{id}` | 删除集合 |
| `POST /api/query` | RAG 智能问答 |

---

## 📝 使用示例

### 1. 📄 创建故障案例文档

```bash
curl -X POST http://localhost:4124/api/documents \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "title": "Kubernetes Pod 启动失败排查",
    "content": "故障现象：Pod 状态一直为 ContainerCreating...\n排查步骤：1. 检查镜像是否存在 2. 查看 events 日志 3. 检查资源配额",
    "doc_type": "incident",
    "severity": "P1",
    "affected_systems": ["kubernetes", "docker"],
    "tags": ["容器", "编排", "启动失败"]
  }'
```

### 2. 🔍 RAG 智能查询

```bash
curl -X POST http://localhost:4124/api/query \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "question": "Kubernetes Pod 启动失败怎么排查？",
    "top_k": 5
  }'
```

**响应示例：**
```json
{
  "code": 200,
  "message": "Success",
  "data": {
    "answer": "根据知识库，Kubernetes Pod 启动失败的排查步骤如下：1. 检查镜像是否存在 2. 查看 events 日志 3. 检查资源配额...",
    "sources": [
      {
        "doc_id": 1,
        "content": "故障现象：Pod 状态一直为 ContainerCreating...",
        "chunk_index": 0
      }
    ],
    "query_id": 123
  }
}
```

### 3. 🗂️ 创建知识集合

```bash
curl -X POST http://localhost:4124/api/collections \
  -H "Content-Type: application/json" \
  -H "X-User-Id: 1" \
  -d '{
    "name": "运维故障案例库",
    "description": "存储生产环境故障案例和解决方案",
    "chunk_size": 500,
    "chunk_overlap": 50
  }'
```

---

## 🌐 与其他 Zebra 服务的关系

```
ZebraAdmin (React 19)         ← 前端管理界面
    │  Ant Design 5 + TailwindCSS 4
    │
    │  HTTP (所有请求经过网关)
    ▼
ZebraGateway (Go + Gin)       ← API 网关
    │  JWT 验证 + 权限校验
    │  动态路由代理
    │
    ├──► ZebraRBAC (Python)       ← 权限管理中心
    │
    ├──► ZebraCICD (Go)           ← CI/CD 管理
    │
    └──► ZebraRAG (本项目)        ← RAG 知识库服务
         Python 3.11 + FastAPI 0.115
         PostgreSQL + pgvector
         腾讯 CodingPlan glm-5
    ├── PostgreSQL 17          ← 数据持久化
    │   ├── zebra_rbac
    │   ├── zebra_gateway
    │   └── zebra_rag          ← RAG 知识库数据
    ├── GitLab CE 18.5
    ├── Jenkins 2.506
    └── Harbor 2.13
```

### 集成方式

#### ZebraGateway 路由配置

在 `ZebraGateway/config/configs.yaml` 添加：

```yaml
services:
  - prefix: "/rag"
    target: "http://127.0.0.1:4124"
    rewrite: "/api"
```

#### RBAC 权限配置

在 ZebraRBAC 数据库添加函数权限：

```sql
INSERT INTO functions (func_name, uri, method_type, status) VALUES
('rag_document_list', '/rag/documents', 'GET', '0'),
('rag_document_create', '/rag/documents', 'POST', '0'),
('rag_query', '/rag/query', 'POST', '0');
```

---

## 📈 性能指标

### API 响应时间（预估）

| 操作 | 响应时间 | 说明 |
|------|---------|------|
| 创建文档 | 1-3 秒 | 含嵌入处理 |
| 文档列表 | <100ms | 数据库查询 |
| RAG 查询 | 2-5 秒 | 向量检索 + LLM 生成 |
| 健康检查 | <50ms | 状态检查 |

### 资源规划

| 资源 | 最小配置 | 推荐配置 |
|------|---------|---------|
| CPU | 2 核 | 4 核+ |
| 内存 | 4 GB | 8 GB+ |
| 存储 | 20 GB | 100 GB+ |
| 数据库 | 单节点 | 主从复制 |

---

## 📌 注意事项

- 需要 **Python 3.11+** 及以上版本
- 使用 **PostgreSQL 15+** 数据库，需安装 **pgvector 扩展**
- **`SECRET_KEY` 必须与 ZebraGateway 的 `JWTSecret` 保持一致**
- 生产环境请修改 `.env` 文件中的敏感信息（API 密钥、数据库密码等）
- 腾讯 CodingPlan API 需要有效的 API Key
- 所有 API 请求需通过 ZebraGateway，请求头包含 `X-User-Id` 和 `X-User-Name`
- 默认嵌入向量维度：1536（`text-embedding-v4`，请求里显式传 `dimensions`；百炼 v4 默认是 1024，不显式指定会写不进 `vector(1536)`)

---

## ☑️ 待办事项

- [ ] 前端界面开发（文档管理、问答 UI）
- [ ] 查询缓存（Redis 集成）
- [ ] 批量文档处理优化
- [ ] SOP 模板渲染功能（变量替换）
- [ ] 知识统计和分析
- [ ] 监控告警集成（Prometheus）
- [ ] 完善单元测试覆盖率
- [ ] 知识图谱构建
- [ ] 多模态支持（图片、日志）
- [ ] 本地模型支持（Ollama 集成）

---

## 🤝 贡献指南

欢迎任何形式的贡献！如果你有建议或发现 bug，请提交 Issue。  
如果你想提交代码改进，请：

1. Fork 本仓库
2. 创建功能分支 (`git checkout -b feature/AmazingFeature`)
3. 提交更改 (`git commit -m 'Add some AmazingFeature'`)
4. 推送到分支 (`git push origin feature/AmazingFeature`)
5. 提交 Pull Request

---

## 💬 联系方式

- **提交问题**：请使用 GitHub Issues
- **讨论建议**：欢迎在 GitHub Discussions 中参与交流
- **贡献反馈**：感谢任何形式的 Pull Request

---

## 📄 License

本项目采用 Apache License 2.0，详见 [LICENSE](./LICENSE) 与 [NOTICE](./NOTICE)。

## 🧪 测试与质量现状

- **118 个单测通过**（`pytest`，建独立 `zebra_rag_test` 库 + 确定性替身向量；`PG_SERVER=127.0.0.1:15432`）
- **端到端评测**：`ZebraAgent/deploy/scripts/kb_corpus.py` 灌 23 篇语料，`kb-eval.py --run` 跑 64 用例

| 配置 | Recall@5 | MRR@5 | 拒答 | 误拒 | 引用 |
|---|---|---|---|---|---|
| 纯向量 | 98.0% | 0.913 | 100% | 6.0% | 94.0% |
| 混合检索（RRF） | 100% | 0.922 | 100% | 0% | 100% |
| **+ rerank** | **100%** | **0.967** | 100% | 0% | 100% |
| + MMR（默认关） | 98.0% | 0.957 | 100% | 0% | 100% |

口径：拒答判定只看答案**开头 120 字**（模型常先声明「没有资料」再补相邻内容，按全文子串判会算成漏拒）。

## ⚠️ 已知限制

- **MMR 默认关闭**：开启后 top5 覆盖文档数 2.42→2.75，但 Recall 100%→98%、MRR 0.967→0.957（「发版后怎么退回上一版」目标文档掉出 top5）。需要时按请求传 `mmr=true`。
- **流式问答不落 usage**：token 与费用统计只覆盖一次性接口，需读 `stream_options.include_usage` 尾包。
- **版本历史无保留策略**：`document_versions` 会无限增长，待补「保留最近 N 版」。
- **`status` 枚举未统一**：库里仍有 `processed`，与 schema 的 `draft|published|archived` 不一致（前端已兼容）。
- **ZIP 导入不展开嵌套目录、不去重**：同一文件导两次就是两篇。
- **embedding 失败会冒泡**（不再零向量兜底），但入库失败后需要人工重跑 `process`。

---

## 🔐 凭据与配置

本仓库**不含任何真实凭据**：

- `.env` / `deploy/local/stack.env` 已从版本库移除并加入 `.gitignore`，只保留 `.env.example` / `stack.env.example` 模板。
- 敏感配置（模型 API key、数据库口令、JWT 密钥）一律由环境变量或平台配置中心注入。
- 需要本地运行时：`cp .env.example .env` 后填自己的值。

| 变量 | 用途 |
|---|---|
| `SECRET_KEY` | JWT 签名密钥（与 ZebraRBAC 共享，验签用） |
| `PG_SERVER` / `PG_USER` / `PG_PASSWORD` / `PG_DB` | PostgreSQL 连接（`zebra_rag` 库） |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | 模型 provider（运行时可由 `platform_config` 的 `rag.llm.*` / `rag.embedding.*` 覆盖，只写不读） |

> 历史提交里可能仍残留早期明文值。仓库为私有，但建议轮换模型 key 与 PG 口令。

## 🔗 相关仓库

平台按仓库拆分，均托管在私有 GitLab（ZebraOps 组）：

| 仓库 | 角色 |
|---|---|
| [zebra-admin](https://gitlab.com/zebra-ops/zebra-admin) | 前端控制台 |
| [zebra-gateway](https://gitlab.com/zebra-ops/zebra-gateway) | 网关（鉴权 + 反代） |
| [zebra-rbac](https://gitlab.com/zebra-ops/zebra-rbac) | 身份与权限中心 |
| [zebra-cicd](https://gitlab.com/zebra-ops/zebra-cicd) | 发布 / K8s 执行中枢 |
| [zebra-rag](https://gitlab.com/zebra-ops/zebra-rag) | 知识库与检索（本仓库） |
| [zebra-agent](https://gitlab.com/zebra-ops/zebra-agent) | AI 层：MCP 工具面 + 小马助手 |
| [zebra-alert](https://gitlab.com/zebra-ops/zebraalert) | 告警接入与响应 |
| [zebra-job](https://gitlab.com/zebra-ops/zebrajob) | 调度与编排 |
| [zebra-ops](https://gitlab.com/zebra-ops/zebraops) | 项目门面 + 一键演示栈 |
| [zebra-web](https://gitlab.com/zebra-ops/zebraweb) | 官网 |

## 📚 文档

- 设计系统与前端规范：`DESIGN.md`
- 平台架构、AI Native 设计、运维手册、路线图：`ZebraAgent/docs/`（ARCHITECTURE / AI-NATIVE / OPERATIONS / ROADMAP）
- 项目门面与一键演示栈：`../zebra-ops`
