"""Shared helpers for consistent best-effort fallback behavior."""

from __future__ import annotations

import contextlib
import logging
import sys
from collections.abc import Callable, Mapping

from amussis.base.log_fallbacks import log_best_effort, log_best_effort_failure
from amussis.base.output.terminal import colorize

logger = logging.getLogger(__name__)


def stderr_best_effort(message: str) -> None:
    """Write one user-facing diagnostic; a dead stderr must not fail the caller.

    Load diagnostics are emitted from inside failure guards, so an exception
    from the emission is indistinguishable from an exception from the load:
    with stderr closed (``amussis ... 2>&1 | head``) ``print`` raises
    ``BrokenPipeError``/``ValueError``, the guard catches it, and a document
    that had just been repaired is discarded in favour of the backup or an
    empty one. Only the emission is wrapped, so a genuine load error still
    reaches the existing recovery logic. The message and its destination are
    unchanged whenever the emission succeeds.
    """
    try:
        print(message, file=sys.stderr)
    except Exception as exc:
        with contextlib.suppress(Exception):
            log_best_effort_failure(logger, "write a diagnostic to stderr", exc)


def print_error(message: str) -> None:
    """Print a user-facing error message to stderr in a consistent format."""
    print(colorize(f"  Error: {message}", "red", stream=sys.stderr), file=sys.stderr)


def warn_best_effort(message: str) -> None:
    """Emit a consistent user-facing warning for non-fatal fallback failures."""
    print(colorize(f"  WARNING: {message}", "yellow", stream=sys.stderr), file=sys.stderr)


def restore_files_best_effort(
    snapshots: Mapping[str, str],
    write_fn: Callable[[str, str], None],
) -> list[str]:
    """Attempt restoring a set of files and return paths that failed to restore."""
    failed: list[str] = []
    for filepath, original in snapshots.items():
        try:
            write_fn(filepath, original)
        except OSError:
            failed.append(filepath)
    return failed


__all__ = [
    "log_best_effort",
    "log_best_effort_failure",
    "print_error",
    "restore_files_best_effort",
    "stderr_best_effort",
    "warn_best_effort",
]
