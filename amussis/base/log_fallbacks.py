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
    """Record non-fatal fallback failures in a consistent debug format.

    ``exc_info=exc`` keeps the exception type and traceback in the debug
    record; ``str(exc)`` alone loses both. Passing the exception explicitly
    (rather than ``exc_info=True``) also covers callers that hand over an
    exception no longer being handled.
    """
    logger.debug(
        "Best-effort fallback failed while trying to %s: %s",
        action,
        exc,
        exc_info=exc,
    )


def log_best_effort(logger: logging.Logger, level: int, message: str) -> None:
    """Log one diagnostic without letting a log handler decide the load."""
    try:
        logger.log(level, message)
    except Exception as exc:
        with contextlib.suppress(Exception):
            log_best_effort_failure(logger, "log a diagnostic", exc)


__all__ = [
    "log_best_effort",
    "log_best_effort_failure",
]
