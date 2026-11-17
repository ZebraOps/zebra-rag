"""
配置管理模块（支持Nacos优先加载）
"""
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field

from app.core.nacos_client import config_manager


class Settings(BaseSettings):
    """应用配置"""

    # 数据库配置
    PG_SERVER: str = Field(default="192.168.192.87:5432")
    PG_USER: str = Field(default="postgres")
    PG_PASSWORD: str = Field(default="postgres123")
    PG_DB: str = Field(default="zebra_rag")

    # JWT配置
    SECRET_KEY: str = Field(default="dev-only-change-me=")
    ALGORITHM: str = Field(default="HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=11520)

    # LLM配置（腾讯CodingPlan）
    LLM_PROVIDER: str = Field(default="tencent")
    OPENAI_API_KEY: str = Field(default="sk-sp-QzpR0qsiuiBM5QBmJSG5Mdxi6mWPBlWybWhuoWmlrfbGeh6I")
    OPENAI_API_BASE: str = Field(default="https://api.lkeap.cloud.tencent.com/coding/v3")
    LLM_API_ENDPOINT: str = Field(default="https://api.lkeap.cloud.tencent.com/coding/anthropic")
    LLM_MODEL: str = Field(default="glm-5")
    EMBEDDING_MODEL: str = Field(default="glm-5")
    # 与 chunks.embedding 的 vector(N) 必须一致；百炼 text-embedding-v4 支持 2048/1536/1024/768…
    EMBEDDING_DIM: int = Field(default=1536)
    # 相似度下限：低于它的片段不进上下文；全部低于它就直接拒答，不调模型
    MIN_SCORE: float = Field(default=0.45)
    # 混合检索（向量 + pg_trgm 关键词，RRF 融合）：专有名词/错误码靠这一路
    HYBRID_ENABLED: bool = Field(default=True)
    # rerank：对融合后的候选重排（cross-encoder）。失败自动退回融合顺序
    RERANK_ENABLED: bool = Field(default=True)
    RERANK_MODEL: str = Field(default="gte-rerank-v2")
    RERANK_CANDIDATES: int = Field(default=20)
    # MMR 去冗余：λ 越大越看重相关性，越小越看重多样性。
    # 默认关闭：64 用例实测开启后 Recall 100%→98%、MRR 0.967→0.957，
    # 换来的是 top5 覆盖文档数 2.42→2.75。检索质量优先，需要时按请求开（mmr=true）。
    MMR_ENABLED: bool = Field(default=False)
    MMR_LAMBDA: float = Field(default=0.7)
    # 限流：每个用户每分钟问答数 / 每小时入库数。
    # 0 表示不限制，方便本地联调时全关（默认给一个宽松值，不是摆设）。
    # 文档版本保留个数（全量快照，长期高频改动会让表无限增长；0 = 不裁剪）
    VERSION_KEEP: int = Field(default=20)
    RATE_LIMIT_QUERY_PER_MIN: int = Field(default=30)
    RATE_LIMIT_INGEST_PER_HOUR: int = Field(default=60)

    # LLM参数
    LLM_TEMPERATURE: float = Field(default=0.7)
    LLM_MAX_TOKENS: int = Field(default=2000)
    # 百炼 embedding 单请求最多 10 条（硬限制，写大了会 400）；代码里还会再夹一次
    EMBEDDING_BATCH_SIZE: int = Field(default=10)

    # 服务配置
    SERVICE_PORT: int = Field(default=4124)
    SERVICE_IP: str = Field(default="127.0.0.1")

    # Nacos配置
    NACOS_SERVER_ADDR: Optional[str] = Field(default=None)
    NACOS_NAMESPACE: str = Field(default="")
    NACOS_USERNAME: str = Field(default="nacos")
    NACOS_PASSWORD: str = Field(default="nacos")
    NACOS_DATA_ID: str = Field(default="zebra-rag.yaml")
    NACOS_GROUP: str = Field(default="DEFAULT_GROUP")
    NACOS_SERVICE_NAME: str = Field(default="zebra-rag")

    # RAG配置
    CHUNK_SIZE: int = Field(default=500)
    CHUNK_OVERLAP: int = Field(default=50)
    TOP_K: int = Field(default=10)

    # 上传限额：原来硬编码在 endpoints/upload.py 与 chunks.py 的常量里，改要动代码
    UPLOAD_MAX_MB: int = Field(default=20)
    UPLOAD_MAX_ZIP_ENTRIES: int = Field(default=50)
    FEATURE_RAG_ENABLED: bool = Field(default=True)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        # 如果配置管理器已初始化，从Nacos/合并配置中获取值
        if config_manager:
            self._load_from_config_manager()

    def _load_from_config_manager(self):
        """从配置管理器加载配置（Nacos优先）"""
        # 数据库配置
        self.PG_SERVER = config_manager.get('database.server', self.PG_SERVER)
        self.PG_USER = config_manager.get('database.user', self.PG_USER)
        self.PG_PASSWORD = config_manager.get('database.password', self.PG_PASSWORD)
        self.PG_DB = config_manager.get('database.database', self.PG_DB)

        # JWT配置
        self.SECRET_KEY = config_manager.get('jwt.secret_key', self.SECRET_KEY)
        self.ALGORITHM = config_manager.get('jwt.algorithm', self.ALGORITHM)
        self.ACCESS_TOKEN_EXPIRE_MINUTES = config_manager.get(
            'jwt.access_token_expire_minutes',
            self.ACCESS_TOKEN_EXPIRE_MINUTES
        )

        # LLM配置
        self.LLM_PROVIDER = config_manager.get('llm.provider', self.LLM_PROVIDER)
        self.OPENAI_API_KEY = config_manager.get('llm.api_key', self.OPENAI_API_KEY)
        self.OPENAI_API_BASE = config_manager.get('llm.api_base', self.OPENAI_API_BASE)
        self.LLM_API_ENDPOINT = config_manager.get('llm.api_endpoint', self.LLM_API_ENDPOINT)
        self.LLM_MODEL = config_manager.get('llm.model', self.LLM_MODEL)
        self.EMBEDDING_MODEL = config_manager.get('llm.embedding.model', self.EMBEDDING_MODEL)
        self.LLM_TEMPERATURE = config_manager.get('llm.chat.temperature', self.LLM_TEMPERATURE)
        self.LLM_MAX_TOKENS = config_manager.get('llm.chat.max_tokens', self.LLM_MAX_TOKENS)

        # RAG配置
        self.CHUNK_SIZE = config_manager.get('rag.chunk_size', self.CHUNK_SIZE)
        self.CHUNK_OVERLAP = config_manager.get('rag.chunk_overlap', self.CHUNK_OVERLAP)
        self.TOP_K = config_manager.get('rag.top_k', self.TOP_K)

        # 服务配置
        self.SERVICE_PORT = config_manager.get('app.port', self.SERVICE_PORT)
        self.SERVICE_IP = config_manager.get('app.ip', self.SERVICE_IP)

    @property
    def SQLALCHEMY_DATABASE_URI(self) -> str:
        """PostgreSQL连接字符串"""
        return f"postgresql+psycopg2://{self.PG_USER}:{self.PG_PASSWORD}@{self.PG_SERVER}/{self.PG_DB}"

    @property
    def ASYNC_SQLALCHEMY_DATABASE_URI(self) -> str:
        """异步PostgreSQL连接字符串"""
        return f"postgresql+asyncpg://{self.PG_USER}:{self.PG_PASSWORD}@{self.PG_SERVER}/{self.PG_DB}"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="allow"
    )


# 全局配置实例（延迟初始化）
settings: Optional[Settings] = None


def get_settings() -> Settings:
    """获取配置实例。

    单例是有意的：热加载是在这个实例上**改字段**（见 remote_config），
    重建实例会让已经持有引用的调用方继续用旧值。
    """
    global settings
    if settings is None:
        settings = Settings()
    return settings


def start_remote_config() -> None:
    """启动平台配置热加载（幂等）。main.py 的 startup 里调一次。"""
    from app.core import remote_config
    remote_config.start()
