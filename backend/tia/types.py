"""Custom column types.

* `Money` stores a Decimal as a scaled integer (4 decimal places). SQLite has no exact decimal type:
  SQLAlchemy's `Numeric` silently becomes a REAL there. Integers keep values exact and still sort and
  sum correctly in SQL.
* `UTCDateTime` always stores naive UTC and returns timezone-aware UTC datetimes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import BigInteger, DateTime
from sqlalchemy.types import TypeDecorator

SCALE = 10_000
_Q = Decimal("0.0001")


def to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value.quantize(_Q, rounding=ROUND_HALF_UP)
    return Decimal(str(float(value))).quantize(_Q, rounding=ROUND_HALF_UP)


class Money(TypeDecorator[Decimal]):
    impl = BigInteger
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> int | None:
        if value is None:
            return None
        return int(to_decimal(value) * SCALE)

    def process_result_value(self, value: Any, dialect: Any) -> Decimal | None:
        if value is None:
            return None
        return (Decimal(int(value)) / SCALE).quantize(_Q)


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime passed to UTCDateTime; attach a timezone first")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC)


def utcnow() -> datetime:
    return datetime.now(UTC)
