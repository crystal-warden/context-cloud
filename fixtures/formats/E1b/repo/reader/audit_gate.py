"""The gate in front of a service: each frame is decided, logged and passed on when allowed."""
from __future__ import annotations

from . import decision_reader
from . import frames as fr
from .receipt_log import Event


class Gate:
    def __init__(self, binary, logger):
        self.stream = decision_reader.Stream(binary)
        self.logger = logger
        self.counts = {"frames": 0, "passed": 0}

    def handle(self, raw: bytes, addr) -> None:
        self.counts["frames"] += 1
        row = self.stream.decide(raw)
        if row.outcome != fr.OTHER:
            self.logger.consume(Event.from_userspace(row))
        if row.outcome == fr.ALLOW:
            self.counts["passed"] += 1
