from collections.abc import AsyncIterator
from datetime import datetime, timezone

from sqlalchemy import DateTime
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from app.config import settings


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator):
    """MariaDB stores naive UTC; all Python/API values are timezone-aware."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name in {"mysql", "mariadb"}:
            return dialect.type_descriptor(DATETIME(fsp=6))
        return dialect.type_descriptor(DateTime())

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None else None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


options = {"pool_pre_ping": True, "pool_recycle": 1800, "hide_parameters": True}
database_url = settings.sqlalchemy_url
if database_url.drivername.startswith("sqlite+"):
    if not settings.testing:
        raise ValueError("SQLite is only supported for isolated tests; deployment requires MariaDB")
else:
    if database_url.drivername != "mysql+asyncmy":
        raise ValueError("DATABASE_URL must use mysql+asyncmy://")
    options.update(pool_size=settings.database_pool_size, max_overflow=settings.database_max_overflow, pool_timeout=15)

engine = create_async_engine(database_url, **options)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
