"""Plan file singleton, locking, and shared load diagnostics."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

from amussis.base.discovery.backup_rotation import QuarantineMessages
from amussis.base.file_lock import exclusive_file_lock
from amussis.base.output.fallbacks import (
    log_best_effort,
    stderr_best_effort,
)
from amussis.base.repair import RepairReport
from amussis.base.runtime_state import current_runtime_context

logger = logging.getLogger(__name__)

_QUARANTINE_MESSAGES = QuarantineMessages(
    failure="Could not preserve a copy of corrupt plan {path}: {error_kind}",
    preserved="Preserved corrupt plan at {target}",
)

_PLAN_FILE_SENTINEL = object()
PLAN_FILE = _PLAN_FILE_SENTINEL
_INITIAL_PLAN_FILE = _PLAN_FILE_SENTINEL

_FORWARD_INCOMPATIBLE_KEY = "_forward_incompatible"



def get_plan_file() -> Path:
    """Return the default unified document path for the current runtime context."""
    from amussis.engine.state_api import get_state_file

    return current_runtime_context().plan_file or get_state_file()


def unified_document_path(path: Path) -> Path:
    """Resolve a legacy ``plan.json`` path to its sibling unified document."""
    if path.name == "plan.json":
        return path.parent / "state.json"
    return path


def _default_plan_file() -> Path:
    """Resolve the effective default plan path.

    If tests monkeypatch ``PLAN_FILE`` in this module, use the patched value.
    """
    if PLAN_FILE != _INITIAL_PLAN_FILE:
        return Path(cast(str | Path, PLAN_FILE))
    return get_plan_file()


@contextmanager
def _file_lock(lock_path: Path, *, timeout: float) -> Iterator[None]:
    """Hold the exclusive state lock; the mechanism is shared with the state door."""
    from amussis.engine.state_api import state_file_lock, state_lock_held

    if state_lock_held(lock_path):
        yield
        return
    with state_file_lock(lock_path, timeout=timeout):
        yield


@contextmanager
def plan_lock(path: Path | None = None, *, timeout: float = 30.0) -> Iterator[None]:
    """Acquire the unified document lock for plan read-modify-write safety.

    Prefer :func:`mutate_plan`, which cannot be used to save outside the lock.

    Raises ``CommandError`` (exit 1) when the lock cannot be opened or locked at
    all -- a ``state.json.lock`` that is a directory, a parent that is a file,
    an unsupported filesystem -- because ``cli.main`` only turns ``CommandError``
    into a message. Raises ``TimeoutError`` when another holder keeps it past
    ``timeout``; callers that can degrade (the import sync) catch that one.
    """
    plan_path = unified_document_path(path or _default_plan_file())
    with _file_lock(plan_path.with_suffix(".json.lock"), timeout=timeout):
        yield


def _stderr_best_effort(message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    stderr_best_effort(message)


def _log_best_effort(level: int, message: str) -> None:
    """Bind the shared emission policy to this module's logger."""
    log_best_effort(logger, level, message)


def _report_plan_repair(
    report: RepairReport, plan_path: Path, quarantine: Path | None
) -> None:
    """Make a plan repair visible. A silent repair is the same bug as a silent wipe."""
    preserved = f"; original preserved at {quarantine}" if quarantine else ""
    summary = report.summary()
    _stderr_best_effort(f"  ⚠ Plan file repaired ({summary}){preserved}.")
    _log_best_effort(
        logging.WARNING, f"Repaired plan {plan_path} ({summary}){preserved}"
    )



__all__ = [
    "PLAN_FILE",
    "logger",
    "_FORWARD_INCOMPATIBLE_KEY",
    "_INITIAL_PLAN_FILE",
    "_PLAN_FILE_SENTINEL",
    "_QUARANTINE_MESSAGES",
    "_default_plan_file",
    "_file_lock",
    "_log_best_effort",
    "_report_plan_repair",
    "_stderr_best_effort",
    "get_plan_file",
    "plan_lock",
    "unified_document_path",
]
