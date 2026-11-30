# 错误码（本仓库）

通用约定（HTTP 语义、信封结构、CORS 空 body 403 等）见 `zebra-ops/docs/errors.md`。以下为本仓库特有：


| 场景 | 返回 | 说明 |
|---|---|---|
| 上传超限 / 格式错 | 400 | ZIP≤50 文件、文件类型 |
| 限流 | 429 | query/min、ingest/hour |
| 无模型 key / 模型失败 | 5xx | 检查 `platform_config` 的 `rag.llm.*` |
| **无相关内容** | 200 + `refused` | 拒答是业务态，不是错误 |
| 嵌入维度不一致 | 4xx/5xx | 换模型后未全量重建 |

> 平台统一错误约定：`zebra-ops/docs/errors.md`。
