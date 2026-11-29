"""Central logging configuration for the ``amussis`` package.

Before this module existed the package called ``getLogger`` in ~126 modules but
never configured a handler, so:

* every ``logger.debug`` / ``logger.info`` call was unreachable, and
* ``logger.warning`` / ``logger.error`` fell through to
  ``logging.lastResort`` (stderr, bare message, no module or timestamp).

``configure_logging`` is called once from ``amussis.cli.main`` so that the
diagnostic channel the rest of the package writes to actually exists.

Design rules (see PLAN-A §9):

* ``print`` is for what the *user* must act on; ``logger`` is for what a
  *maintainer* needs. Both are kept where both are warranted.
* Output goes to **stderr** so stdout stays machine-parseable (``query.json``,
  badge paths, ``next`` payloads).
* No file handler: a log file in ``.amussis/`` would be one more artifact to
  rotate and garbage-collect. Shell redirection is the right default for a CLI.
"""

from __future__ import annotations

import logging
import os
import sys

__all__ = [
    "LOG_LEVEL_ENV",
    "LOG_LEVEL_NAMES",
    "configure_logging",
    "resolve_log_level",
    "PACKAGE_LOGGER_NAME",
]

PACKAGE_LOGGER_NAME = "amussis"

LOG_LEVEL_ENV = "AMUSSIS_LOG_LEVEL"

LOG_LEVEL_NAMES: tuple[str, ...] = ("debug", "info", "warning", "error")

_LOG_LEVELS: dict[str, int] = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
}

_VERBOSE_FORMAT = "%(levelname)s %(name)s: %(message)s"
_DEFAULT_FORMAT = "%(levelname)s: %(message)s"


def resolve_log_level(
    explicit: str | int | None = None,
    *,
    verbose: bool = False,
    quiet: bool = False,
) -> int:
    """Resolve the effective log level.

    Precedence, highest first:

    1. *explicit* (``--log-level``) — accepts a name from :data:`LOG_LEVEL_NAMES`
       or a :mod:`logging` integer.
    2. ``AMUSSIS_LOG_LEVEL`` — same vocabulary, so CI and one-off runs do not
       need to remember a flag.
    3. ``quiet`` → ``ERROR`` / ``verbose`` → ``DEBUG`` (legacy flags).
    4. ``WARNING``.

    ``quiet`` is checked before ``verbose`` so that asking for less output can
    never produce more, even if both flags are passed.

    Unknown names are ignored rather than fatal: a typo in an environment
    variable must not stop a scan.
    """
    if isinstance(explicit, int) and not isinstance(explicit, bool):
        return explicit
    for candidate in (explicit, os.environ.get(LOG_LEVEL_ENV)):
        if not isinstance(candidate, str):
            continue
        normalized = candidate.strip().lower()
        if normalized in _LOG_LEVELS:
            return _LOG_LEVELS[normalized]
    if quiet:
        return logging.ERROR
    if verbose:
        return logging.DEBUG
    return logging.WARNING


def configure_logging(
    *,
    level: str | int | None = None,
    verbose: bool = False,
    quiet: bool = False,
) -> None:
    """Configure the package logger exactly once. Idempotent.

    Levels:

    * default ``WARNING`` -- degradation and data loss
    * ``--log-level debug`` / ``AMUSSIS_LOG_LEVEL=debug`` -- every
      best-effort fallback, every skipped file
    * ``--log-level error`` -- data loss only

    Idempotency matters for tests: calling this again replaces the handler
    instead of stacking a second one, so output never doubles.
    """
    resolved = resolve_log_level(level, verbose=verbose, quiet=quiet)
    detailed = resolved <= logging.INFO
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter(_VERBOSE_FORMAT if detailed else _DEFAULT_FORMAT)
    )

    package_logger = logging.getLogger(PACKAGE_LOGGER_NAME)
    # Replace, do not append: a previous call (or a test that configured
    # logging itself) must not leave a duplicate handler behind.
    for existing in list(package_logger.handlers):
        package_logger.removeHandler(existing)
    package_logger.addHandler(handler)
    package_logger.setLevel(resolved)
    # Do not double-print through the root logger's own handlers.
    package_logger.propagate = False
