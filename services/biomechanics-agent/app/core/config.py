from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "biomechanics-agent"
    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5433/mia_fitness"
    embedding_dimensions: int = 768

    llm_provider: str = "openai_compat"
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "llama3.2-vision"

    embedding_base_url: str = "http://localhost:11434/api/embeddings"
    embedding_model: str = "nomic-embed-text"

    min_landmark_visibility: float = 0.65
    auto_ingest_on_startup: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
