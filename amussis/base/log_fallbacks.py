"""Best-effort logging helpers shared across foundation subpackages.

They live at the ``base`` root rather than under ``base.output`` so
``base.discovery.backup_rotation`` can log without importing ``base.output``:
``base.output.write_result`` already imports ``base.discovery``, and the two
subpackages must not depend on each other.
"""

from __future__ import annotations

import contextlib
import logging


def log_best_effort_failure(
    logger: logging.Logger, action: str, exc: Exception
) -> None:
    """Record a fallback failure at debug level by action and type only.

    Neither the exception message nor its traceback is attached: Amussis
    scans untrusted repositories, and load/parse paths can embed scanned
    content (file bytes, paths, or credentials from connection strings) in
    exception text, which ``exc_info`` formatting would reproduce verbatim
    whenever debug logging is on. The record therefore carries only the
    failing action and the exception type name -- enough to locate the
    failure without reproducing scanned content in CI logs. Callers that
    need the exception object keep it themselves; this helper only reports.
    Only logging I/O failures (``OSError``/``ValueError``) are tolerated;
    other exceptions still propagate to the caller.
    """
    try:
        logger.debug(
            "Best-effort fallback failed while trying to %s (%s)",
            action,
            type(exc).__name__,
        )
    except (OSError, ValueError):
        with contextlib.suppress(OSError, ValueError):
            logger.debug("Best-effort fallback failed")


def log_best_effort(logger: logging.Logger, level: int, message: str) -> None:
    """Log one diagnostic without letting a log handler's I/O decide the load."""
    try:
        logger.log(level, message)
    except (OSError, ValueError) as exc:
        with contextlib.suppress(OSError, ValueError):
            log_best_effort_failure(logger, "log a diagnostic", exc)


__all__ = [
    "log_best_effort",
    "log_best_effort_failure",
]
