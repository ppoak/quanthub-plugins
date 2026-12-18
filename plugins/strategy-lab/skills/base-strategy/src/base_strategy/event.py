"""Core event data model for the single-queue runtime."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd


@dataclass(frozen=True, slots=True)
class Event:
    """One item in the simulation queue.

    ``sequence`` orders events sharing the same physical timestamp. Leave it
    as ``None`` when the engine should append the event at that timestamp.
    """

    event_type: str
    timestamp: Any
    payload: Any = None
    sequence: int | None = None
    source_id: str = ""
    event_id: str = ""
    record: bool = False

    def __post_init__(self) -> None:
        timestamp = pd.Timestamp(self.timestamp)
        if timestamp is pd.NaT:
            raise ValueError("timestamp must not be NaT")
        if not self.event_type:
            raise ValueError("event_type must not be empty")
        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise ValueError("sequence must be a non-negative integer")
        if self.record and not self.event_id:
            raise ValueError("recorded events require event_id")
        object.__setattr__(self, "timestamp", timestamp)
