"""The one shared ``safe_write_text``-based writer helper.

Artifact writers across the command surface used to carry private copies of
the same write-plus-translation: write atomically, report success as
``OutputResult(ok=True, status="written")``, translate ``OSError`` into
``OutputResult(ok=False, status="error")`` carrying the caller-owned
``error_kind`` and the exception text as the message.  This module owns that
shape once.  Callers whose contract is exception-propagating instead (a fixer
that must surface the write failure, a packet snapshot that verifies after
writing) keep their deliberate variance at the call site — this helper is for
the result contract, not a replacement for raising doors.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.output.contract import OutputResult


def write_text_result(
    filepath: str | Path,
    content: str,
    *,
    error_kind: str,
    written_message: str | None = None,
    write_fn: Callable[[str | Path, str], None] = safe_write_text,
) -> OutputResult:
    """Write *content* atomically and translate write failure into a result.

    The writer defaults to :func:`safe_write_text` (temp file + ``os.replace``,
    parent directories created); pass ``write_fn`` only where a caller already
    injects its writer seam. On ``OSError`` the result carries ``str(exc)``
    as the message and the caller-owned ``error_kind``; the original path is
    never partially written because the underlying writer is atomic.
    """
    try:
        write_fn(filepath, content)
    except OSError as exc:
        return OutputResult(
            ok=False,
            status="error",
            message=str(exc),
            error_kind=error_kind,
        )
    return OutputResult(
        ok=True,
        status="written",
        message=written_message or f"wrote {filepath}",
    )


__all__ = ["write_text_result"]
