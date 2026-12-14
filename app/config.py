"""All settings loaded from environment variables (.env) via pydantic-settings. No other module
reads os.environ.
"""

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    slack_bot_token: SecretStr
    slack_app_token: SecretStr

    groq_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    llm_main_model: str = "openai/gpt-oss-120b"
    llm_router_model: str = "openai/gpt-oss-20b"
    llm_fallback_model: str = "gemini-2.5-flash"

    database_url: str = "postgresql://app:app@127.0.0.1:5434/proposals"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Absolute paths from the project root, so they work whatever folder the app starts in.
    embedding_cache_dir: Path = PROJECT_ROOT / ".cache" / "fastembed"
    proposals_dir: Path = PROJECT_ROOT / "data" / "proposals"

    # Shown on the proposal cover as "Prepared by" (the seed proposals use this name).
    consultancy_name: str = "empowrd.ai"

    # A real transcript is ~6 KB; 1 MB leaves plenty of room and blocks accidental huge uploads.
    max_upload_bytes: int = 1_000_000

    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = 8000


settings = Settings()
