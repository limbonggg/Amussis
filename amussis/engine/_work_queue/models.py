"""Core queue option and result models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from amussis.engine._work_queue.context import QueueContext
from amussis.engine.scan_path_option import (
    _SCAN_PATH_FROM_STATE,
    ScanPathOption,
)
from amussis.engine._work_queue.types import WorkQueueItem


@dataclass(frozen=True)
class QueueBuildOptions:
    """Configuration for queue construction."""

    count: int | None = 1
    explain: bool = False
    scan_path: ScanPathOption = _SCAN_PATH_FROM_STATE
    scope: str | None = None
    status: str = "open"
    chronic: bool = False
    include_subjective: bool = True
    subjective_threshold: float | None = None
    """None means "derive from state's strict target"; an explicit float wins."""
    plan: dict | None = None
    include_skipped: bool = False
    context: QueueContext | None = None


class WorkQueueResult(TypedDict):
    """Typed shape of the dict returned by queue builders."""

    items: list[WorkQueueItem]
    total: int
    grouped: dict[str, list[WorkQueueItem]]
    new_ids: set[str]


class QueueVisibility:
    """Named queue visibility modes for internal queue assembly."""

    ALL = "all"
    EXECUTION = "execution"
    BACKLOG = "backlog"


__all__ = [
    "QueueBuildOptions",
    "QueueVisibility",
    "ScanPathOption",
    "WorkQueueResult",
]
