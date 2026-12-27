from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings


def build_engine_kwargs(db_url: str) -> dict[str, object]:
    """Configure SQLAlchemy async engine safely for SQLite dev and serverless Postgres poolers."""
    if "sqlite" in db_url:
        return {"pool_pre_ping": True, "connect_args": {"check_same_thread": False}}
    connect_args: dict[str, object] = {}
    if "-pooler" in db_url:
        # Disable asyncpg prepared-statement cache under PgBouncer transaction pooling.
        connect_args["statement_cache_size"] = 0
    return {
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "pool_size": 5,
        "max_overflow": 5,
        "connect_args": connect_args,
    }


db_url = get_settings().database_url
engine = create_async_engine(db_url, **build_engine_kwargs(db_url))
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
