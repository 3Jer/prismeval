from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Text, TypeDecorator, func, literal_column, type_coerce
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Dialect
from sqlalchemy.sql.elements import ColumnElement


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC without an offset in MySQL and return aware UTC datetimes."""

    impl = mysql.DATETIME(fsp=6)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None or value.tzinfo is None:
            return value
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


LongText = Text().with_variant(mysql.MEDIUMTEXT(), "mysql")


def db_now() -> ColumnElement[datetime]:
    return type_coerce(literal_column("NOW(6)"), UTCDateTime())


def db_clock_now() -> ColumnElement[datetime]:
    """Evaluate the clock at execution time, even after waiting for a lock."""
    return type_coerce(literal_column("SYSDATE(6)"), UTCDateTime())


def db_now_plus_seconds(seconds: float) -> ColumnElement[datetime]:
    microseconds = int(round(seconds * 1_000_000))
    return type_coerce(
        func.timestampadd(literal_column("MICROSECOND"), microseconds, literal_column("NOW(6)")),
        UTCDateTime(),
    )
