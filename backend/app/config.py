from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    database_url: str | None = Field(default=None, repr=False)
    database_host: str | None = None
    database_port: int = Field(default=3306, ge=1, le=65535)
    database_user: str | None = None
    database_password: str | None = Field(default=None, repr=False)
    database_name: str | None = None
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
    system_log_dir: Path | None = None
    system_log_max_events: int = Field(default=1000, ge=1, le=100000)
    system_log_flush_seconds: float = Field(default=1, ge=0.05, le=60)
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

    @model_validator(mode="after")
    def require_database_connection(self):
        if self.database_host:
            if not all((self.database_user, self.database_password, self.database_name)):
                raise ValueError("DATABASE_HOST requires DATABASE_USER, DATABASE_PASSWORD and DATABASE_NAME")
        elif not self.database_url:
            raise ValueError("Provide DATABASE_URL or database connection components")
        return self

    @property
    def sqlalchemy_url(self) -> URL:
        """Pass raw credentials as components; never interpolate passwords into URLs."""
        if self.database_host:
            return URL.create("mysql+asyncmy", username=self.database_user, password=self.database_password,
                              host=self.database_host, port=self.database_port, database=self.database_name,
                              query={"charset": "utf8mb4"})
        return make_url(self.database_url)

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
