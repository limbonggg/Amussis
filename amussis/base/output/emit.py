"""The single funnel that owns stdout for machine-readable payloads.

Why this module exists: the CLI prints through ~1,700 ``print()``
call sites, so "nothing but the payload reaches stdout" was a discipline, not a
guarantee. One verified violation was enough to corrupt a JSON document —
``cli.py`` printed ``"\\nInterrupted."`` to *stdout* with no ``file=`` argument.

The rule this module encodes:

* **stdout** carries the command's payload and nothing else.
* **stderr** carries diagnostics: progress, warnings, errors, log records.
* A machine payload is written through :func:`emit_document` so that "exactly
  one document" is enforced in one place instead of assumed in many.

This is deliberately a *skeleton*: the exit paths and the JSON envelope use it
today, and the ``--format`` work grows into it. Adding a helper here
is cheap; auditing 1,700 ``print()`` sites is not, which is why the funnel has
to exist before the surface grows.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from typing import Any

from amussis.base.log_fallbacks import log_best_effort_failure
from amussis.base.output.colors import colorize

logger = logging.getLogger(__name__)


def _stderr_best_effort(text: str) -> None:
    """Write one stderr diagnostic; a dead stderr must never fail the caller.

    Mirrors ``fallbacks.stderr_best_effort`` for the emit funnel: with stderr
    closed or redirected to a full device, ``print`` raises
    ``BrokenPipeError``/``OSError(ENOSPC)`` and the diagnostic would escape
    the funnel's ``CommandError`` handler, masking the taxonomy exit code
    with interpreter rc 1 (convoy-cli C12). Stderr prose is best-effort by
    definition; the exit code and any stdout document carry the contract.
    """
    try:
        print(text, file=sys.stderr)
    except Exception as exc:
        with contextlib.suppress(Exception):
            log_best_effort_failure(logger, "write a diagnostic to stderr", exc)

__all__ = [
    "emit_document",
    "emit_error",
    "emit_interrupted",
    "emit_line",
    "emit_warning",
]


def emit_line(text: str = "", *, end: str = "\n") -> None:
    """Write one line of payload text to stdout.

    ``end`` is explicit rather than implied so callers that need to build a
    stream cannot accidentally rely on ``print`` semantics.
    """
    sys.stdout.write(f"{text}{end}")
    sys.stdout.flush()


def emit_document(payload: Any, *, indent: int | None = 2) -> None:
    """Write exactly one JSON document to stdout, newline-terminated.

    Raises ``TypeError`` for a non-serialisable payload *before* writing
    anything, so a failure can never leave a half-written document behind.
    A circular reference (which ``json.dumps`` reports as ``ValueError``) is
    reported as the same ``TypeError``: callers need one catch for "this
    payload cannot be serialised".
    """
    try:
        serialized = json.dumps(payload, indent=indent)
    except ValueError as exc:
        raise TypeError(f"document is not JSON-serialisable: {exc}") from exc
    sys.stdout.write(serialized)
    sys.stdout.write("\n")
    sys.stdout.flush()


def emit_error(message: str) -> None:
    """Write a user-facing error to **stderr**.

    The CLI's ``CommandError`` funnel delegates here so every command-level
    error shares one emitter. Colour follows the shared ``colorize`` policy
    (TTY-gated, ``NO_COLOR`` honoured), so piped output stays clean.
    """
    _stderr_best_effort(colorize(f"  {message}", "red", stream=sys.stderr))


def emit_warning(message: str) -> None:
    """Write a tool-self-diagnostic to **stderr**.

    Skill-version and config-staleness notices are about *this tool's own
    install*, not about the scanned project's payload, so they belong on
    stderr. They used to be bare ``print()`` calls in ``next``/``backlog``/
    ``show``, which meant a repository shipping a stale ``AGENTS.md`` marker or
    ``"needs_rescan": true`` in its own ``.amussis/config.json`` could put a
    prose line ahead of the JSON document and make ``next --format json``
    unparseable. Repository-supplied input must not be able to corrupt the
    machine channel.
    """
    _stderr_best_effort(colorize(f"  {message}", "yellow", stream=sys.stderr))


def emit_interrupted() -> None:
    """Report SIGINT on **stderr**.

    This used to print to stdout (``cli.py``), which corrupted any machine
    payload being emitted when the user pressed Ctrl-C.
    """
    _stderr_best_effort("\nInterrupted.")
