"""Support for the valid_range column.

`valid_range` is a half-open date range [start, end): the start date is
included, the end date is not. A missing bound (None) means unbounded.

* On PostgreSQL the column is a native DATERANGE and validity is checked with
  the `@>` operator.
* On other databases (e.g. in-memory SQLite) the range is stored as text,
  e.g. `[2024-01-01,2025-01-01)`, and checked with a `range_contains` function
  registered on the connection.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import Boolean, Date, String, cast, literal
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import TypeDecorator


@dataclass(frozen=True)
class Validity:
    lower: date | None = None  # inclusive
    upper: date | None = None  # exclusive

    def __post_init__(self) -> None:
        if self.lower and self.upper and self.lower >= self.upper:
            raise ValueError("Valid-from date must be before the valid-until date.")

    def contains(self, day: date) -> bool:
        return (self.lower is None or self.lower <= day) and (self.upper is None or day < self.upper)

    def to_text(self) -> str:
        lo = self.lower.isoformat() if self.lower else ""
        hi = self.upper.isoformat() if self.upper else ""
        return f"[{lo},{hi})"

    @classmethod
    def from_text(cls, text: str) -> "Validity":
        text = text.strip()
        if text == "empty":
            raise ValueError("An empty validity range is not allowed.")
        lo, hi = text[1:-1].split(",", 1)
        lo, hi = lo.strip().strip('"'), hi.strip().strip('"')
        return cls(date.fromisoformat(lo) if lo else None, date.fromisoformat(hi) if hi else None)


class DateRangeType(TypeDecorator):
    """Database-independent date range (`Validity` on the Python side)."""

    impl = String(32)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import DATERANGE

            return dialect.type_descriptor(DATERANGE())
        return dialect.type_descriptor(String(32))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if not isinstance(value, Validity):
            raise TypeError(f"Expected a Validity value, got {type(value)!r}")
        if dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import Range

            return Range(value.lower, value.upper, bounds="[)")
        return value.to_text()

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            return Validity.from_text(value)
        # sqlalchemy.dialects.postgresql.Range – PostgreSQL normalizes dateranges to [)
        if getattr(value, "empty", False):
            raise ValueError("An empty validity range is not allowed.")
        lower, upper = value.lower, value.upper
        if lower is not None and value.bounds[0] == "(":
            lower = lower + timedelta(days=1)
        if upper is not None and value.bounds[1] == "]":
            upper = upper + timedelta(days=1)
        return Validity(lower, upper)


class range_contains(FunctionElement):
    """SQL expression: does the validity range contain the given date."""

    type = Boolean()
    name = "range_contains"
    inherit_cache = True


@compiles(range_contains)
def _range_contains_default(element, compiler, **kw):
    return "range_contains(%s)" % compiler.process(element.clauses, **kw)


@compiles(range_contains, "postgresql")
def _range_contains_pg(element, compiler, **kw):
    rng, day = list(element.clauses)
    return "(%s @> %s)" % (compiler.process(rng, **kw), compiler.process(cast(day, Date), **kw))


def active_at(column, day: date):
    """WHERE condition: the row is valid on the given date."""
    return range_contains(column, literal(day, Date()))


def sqlite_range_contains(range_text: str | None, day: str | None) -> int:
    """Implementation of range_contains registered on SQLite connections."""
    if range_text is None or day is None:
        return 0
    lo, hi = range_text.strip()[1:-1].split(",", 1)
    day = day[:10]
    return int((lo == "" or lo <= day) and (hi == "" or day < hi))
