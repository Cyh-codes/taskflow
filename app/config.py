from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置：自动从根目录 .env 读取，无硬编码密钥。"""

    DATABASE_URL: str = "sqlite:///./taskflow.db"
    REDIS_URL: str = "redis://127.0.0.1:6379/0"

    JWT_SECRET_KEY: str = "dev-only-change-in-env"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24

    LLM_BASE_URL: str = "http://127.0.0.1:11434/v1"
    LLM_API_KEY: str = "ollama"
    LLM_MODEL: str = "qwen2.5-coder:7b"
    LLM_TIMEOUT_SECONDS: int = 30

    # Redis 滑动窗口限流配额（默认参数兼顾安全与易测试）
    RATE_LIMIT_LOGIN_MAX: int = 30
    RATE_LIMIT_LOGIN_WINDOW_SECONDS: int = 60
    RATE_LIMIT_AI_MAX: int = 10
    RATE_LIMIT_AI_WINDOW_SECONDS: int = 60

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


settings = Settings()
