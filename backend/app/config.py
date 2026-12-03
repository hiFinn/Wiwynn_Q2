from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    database_url: str
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = Field(default=30, ge=1, le=1440)
    jwt_issuer: str = "realtime-monitor"
    jwt_audience: str = "realtime-monitor-client"
    database_pool_size: int = Field(default=10, ge=1, le=50)
    database_max_overflow: int = Field(default=10, ge=0, le=50)
    spool_dir: Path = Path("./data/spool")
    batch_interval_seconds: float = Field(default=5, gt=0, le=300)
    batch_size: int = Field(default=100, ge=1, le=10000)
    spool_max_events: int = Field(default=100000, ge=1)
    generator_enabled: bool = True
    generator_interval_seconds: float = Field(default=1, ge=0.01, le=3600)
    alert_threshold: float = Field(default=80, allow_inf_nan=False)
    bootstrap_admin_username: str = Field(default="admin", validation_alias=AliasChoices("ADMIN_USERNAME", "BOOTSTRAP_ADMIN_USERNAME"))
    bootstrap_admin_password: str = Field(default="", validation_alias=AliasChoices("ADMIN_PASSWORD", "BOOTSTRAP_ADMIN_PASSWORD"))
    seed_demo_users: bool = False
    demo_user_password: str = ""
    demo_viewer_password: str = ""
    import_max_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    import_max_rows: int = Field(default=10000, ge=1, le=100000)
    export_max_rows: int = Field(default=50000, ge=1, le=100000)
    log_level: str = "INFO"
    testing: bool = False

    @field_validator("jwt_algorithm")
    @classmethod
    def fixed_algorithm(cls, value: str) -> str:
        if value != "HS256":
            raise ValueError("Only HS256 is supported")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
