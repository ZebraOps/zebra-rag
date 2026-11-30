# 数据模型（本仓库）

所属库：`zebra_rag`。迁移方式：Alembic。

## 表

| 表 | 说明 |
|---|---|
| `collections` | 集合（`chunk_size`/`chunk_overlap`） |
| `documents` | 文档（当前版本指针） |
| `document_versions` | 全量版本快照（可回滚） |
| `chunks` | 切片：正文、`embedding vector(1536)`、`embedding_model`、`heading_path`（ivfflat） |
| `incident_templates` / `sop_templates` | 事件/SOP 模板 |

## 要点

- 需扩展 `vector`（pgvector）与 `pg_trgm`（关键词检索）。
- 混合检索：向量 cosine + pg_trgm，RRF 融合 + rerank；`embedding_model` 记录每块所用模型。
- 换 embedding 模型需全量重建；维度变化要改 `vector(N)`。


> 平台级数据模型汇总见 `zebra-ops/docs/data-model.md`。
