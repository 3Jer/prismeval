from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from prismeval.errors import ValidationError


def create_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(database_url, pool_pre_ping=True)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def commit_on_success(session: AsyncSession) -> AsyncIterator[None]:
    """Commit a repository write, including when a preceding read opened the transaction."""
    try:
        yield
        await session.commit()
    except BaseException as exc:
        await session.rollback()
        if isinstance(exc, DataError):
            raise ValidationError("One or more values cannot be stored in PostgreSQL") from exc
        raise


async def probe_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
