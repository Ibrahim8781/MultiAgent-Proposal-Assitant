"""All settings loaded from environment variables (.env) via pydantic-settings. No other module
reads os.environ.
"""

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    slack_bot_token: SecretStr
    slack_app_token: SecretStr

    groq_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    llm_main_model: str = "openai/gpt-oss-120b"
    llm_router_model: str = "openai/gpt-oss-20b"
    llm_fallback_model: str = "gemini-2.5-flash"

    database_url: str = "postgresql://app:app@localhost:5434/proposals"
    embedding_model: str = "BAAI/bge-small-en-v1.5"

    # A real transcript is ~6 KB; 1 MB leaves plenty of room and blocks accidental huge uploads.
    max_upload_bytes: int = 1_000_000

    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8000


settings = Settings()
