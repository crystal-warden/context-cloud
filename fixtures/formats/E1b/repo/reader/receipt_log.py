"""Receipts rebuilt from the decisions."""
from __future__ import annotations

from typing import NamedTuple


class Event(NamedTuple):
    request_id: int
    image_index: int
    edge: int
    cause: int
    outcome: int

    @classmethod
    def from_userspace(cls, row) -> "Event":
        return cls(row.request_id, row.image_index, row.edge, row.cause, row.outcome)
