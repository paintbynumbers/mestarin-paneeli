"""Validity periods.

A validity is a half-open date range [start, end): the start date is included,
the end date is not. A missing bound (None) means unbounded. In event payloads
the bounds are stored as `valid_from` / `valid_until` ISO dates (null = unbounded).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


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

    def to_json(self) -> dict:
        return {
            "valid_from": self.lower.isoformat() if self.lower else None,
            "valid_until": self.upper.isoformat() if self.upper else None,
        }

    @classmethod
    def from_json(cls, data: dict) -> "Validity":
        lo, hi = data.get("valid_from"), data.get("valid_until")
        return cls(date.fromisoformat(lo) if lo else None, date.fromisoformat(hi) if hi else None)
