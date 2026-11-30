# 配置参考（本仓库）

来源：环境变量（或 `config/`）。改完需重启（模型项可走 `platform_config` 热更新）。

| 变量 | 说明 |
|---|---|
| `PG_SERVER` / `PG_USER` / `PG_PASSWORD` / `PG_DB` | PostgreSQL（`zebra_rag`，需 pgvector + pg_trgm） |
| `SECRET_KEY` | 与 RBAC 共享（JWT 验签） |
| `OPENAI_API_KEY` / `OPENAI_API_BASE` | 模型 provider（运行时可由 `platform_config` 覆盖） |

平台开关：`rag.llm.*`、`rag.embedding.*`、`rag.rerank.*`、`rag.min_score`、`rag.top_k`、`rag.chunk_size`、`rag.chunk_overlap`、`rag.upload.max_mb`、`feature.rag.enabled`。
