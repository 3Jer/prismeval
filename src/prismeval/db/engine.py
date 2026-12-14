from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import DataError, OperationalError, ProgrammingError, StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from prismeval.errors import ValidationError


def create_engine(database_url: str) -> AsyncEngine:
    is_mysql = make_url(database_url).get_backend_name() == "mysql"
    connect_args = {}
    if is_mysql:
        connect_args["init_command"] = "SET time_zone = '+00:00'"
    engine = create_async_engine(
        database_url,
        pool_pre_ping=True,
        isolation_level="READ COMMITTED",
        json_serializer=lambda value: json.dumps(value, ensure_ascii=False, allow_nan=False),
        connect_args=connect_args,
    )
    if is_mysql:
        event.listen(engine.sync_engine, "connect", _set_mysql_collation)
    return engine


def _set_mysql_collation(connection: DBAPIConnection, _record: object) -> None:
    # The dialect runs SET NAMES after aiomysql's init_command, resetting the collation.
    cursor = connection.cursor()
    try:
        cursor.execute("SET NAMES utf8mb4 COLLATE utf8mb4_0900_as_cs")
    finally:
        cursor.close()


def mysql_error_code(exc: BaseException) -> int | None:
    args = getattr(getattr(exc, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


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
        if (
            isinstance(exc, DataError | ValueError)
            or (isinstance(exc, StatementError) and isinstance(exc.orig, ValueError))
            or (
                isinstance(exc, OperationalError | ProgrammingError)
                and mysql_error_code(exc) in {1264, 1366, 1406, 3140, 3141}
            )
        ):
            raise ValidationError("One or more values cannot be stored in MySQL") from exc
        raise


async def probe_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
