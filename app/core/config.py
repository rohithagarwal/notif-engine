from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # Redis
    REDIS_URL: str = "redis://localhost:6379"

    # Database (SQLite for easy local dev, swap for Postgres in prod)
    DATABASE_URL: str = "sqlite+aiosqlite:///./notif_engine.db"

    # AI scorer (optional — set to use OpenAI-compatible endpoint)
    AI_SCORER_URL: Optional[str] = None
    AI_SCORER_API_KEY: Optional[str] = None
    AI_SCORER_TIMEOUT_MS: int = 80

    # Fatigue caps
    FATIGUE_SOFT_CAP_PER_HOUR: int = 10
    FATIGUE_HARD_CAP_PER_HOUR: int = 20
    FATIGUE_SOFT_CAP_PER_15MIN: int = 4
    FATIGUE_HARD_CAP_PER_15MIN: int = 8

    # Dedup
    DEDUP_EXACT_TTL_SECONDS: int = 86400       # 24 hours
    DEDUP_NEAR_DUP_SIMILARITY: float = 0.92
    DEDUP_EMBED_HISTORY_SIZE: int = 10
    DEDUP_EMBED_TTL_SECONDS: int = 7200        # 2 hours

    # Scheduling
    DEFAULT_DEFER_MINUTES: int = 30

    # Rules file
    RULES_FILE: str = "rules/default_rules.yaml"

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
