from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000
    HRMS_BASE_URL: str = "http://localhost:5000"
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"
    DATABASE_URL: str = ""
    # Max messages sent to the LLM per turn (full session can be longer in memory/DB).
    AGENT_HISTORY_MAX_MESSAGES: int = 20


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()