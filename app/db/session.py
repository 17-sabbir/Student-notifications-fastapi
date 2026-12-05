from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base
from app.core.config import settings

Base = declarative_base()

from app.models import user, notification, device_token, refresh_token

_db_url = settings.database_url
_is_sqlite = _db_url.startswith("sqlite")

_engine_kwargs: dict = {
    "echo": False,
    "future": True,
}

if _is_sqlite:
    _engine_kwargs["poolclass"] = pool.NullPool
elif settings.DB_USE_NULL_POOL:
    # Passenger may run each WSGI request in a new asyncio event loop.
    _engine_kwargs["poolclass"] = pool.NullPool
    _engine_kwargs["connect_args"] = {"timeout": 10}
else:
    _engine_kwargs["pool_pre_ping"] = True
    _engine_kwargs["pool_size"] = settings.DB_POOL_SIZE
    _engine_kwargs["max_overflow"] = settings.DB_MAX_OVERFLOW
    _engine_kwargs["pool_recycle"] = 1800
    _engine_kwargs["connect_args"] = {"timeout": 10}

engine = create_async_engine(_db_url, **_engine_kwargs)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db():
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()
