"""Bounded child-process stream and result-shaping helpers.

Kept separate from :mod:`amussis.base.process_runner` so the cancellation-aware
runner stays under the module-size ratchet. The runner imports and re-exposes
these helpers; external callers should use ``run_bounded``.
"""

from __future__ import annotations

import logging
import subprocess  # nosec B404
import threading
from typing import Any, TypeVar

from amussis.base.log_fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

__all__ = [
    "BoundedCompletedProcess",
    "_capped_stream_value",
    "_close_stream",
    "_close_stream_nonblocking",
    "_drain_stream",
    "_sigterm_exit",
    "_universal_newlines",
    "_write_stdin",
]

_OutputT = TypeVar("_OutputT")


class BoundedCompletedProcess(subprocess.CompletedProcess[_OutputT]):
    """Completed process flagged when a captured stream hit the cap:
    callers must not parse flagged output as complete (exit code is
    unaffected); streams are ``str``/``bytes``, or ``None`` uncaptured.
    """

    output_truncated: bool
    stderr_truncated: bool

    def __init__(
        self, args: list[str] | str, returncode: int,
        stdout: _OutputT | None = None, stderr: _OutputT | None = None, *,
        output_truncated: bool = False, stderr_truncated: bool = False,
    ) -> None:
        super().__init__(args, returncode, stdout, stderr)
        self.output_truncated = output_truncated
        self.stderr_truncated = stderr_truncated

    @property
    def truncated(self) -> bool:
        return self.output_truncated or self.stderr_truncated


def _close_stream(stream: Any) -> None:
    """Close *stream*; errors are the caller's diagnostic, not a failure."""
    if stream is None:
        return
    try:
        stream.close()
    except (AttributeError, OSError, RuntimeError, ValueError) as exc:
        log_best_effort_failure(logger, "close a child-process stream", exc)


def _close_stream_nonblocking(stream: Any, grace: float) -> bool:
    """Close *stream* within *grace* seconds; ``False`` when close is stuck.

    ``BufferedReader.close`` waits for the same internal lock an in-flight
    ``read1`` holds, so a pipe a detached survivor keeps open can park the
    closing thread for as long as that survivor lives. Closing on a helper
    thread and reporting it abandoned keeps the runner's timeout honest: the
    helper is a daemon, so it dies with the process instead of stranding it.
    """
    if stream is None:
        return True
    closer = threading.Thread(
        target=_close_stream, args=(stream,), daemon=True,
        name="amussis-stream-close",
    )
    closer.start()
    closer.join(timeout=grace)
    return not closer.is_alive()


def _drain_stream(stream: Any, limit: int, state: dict[str, Any]) -> None:
    """Drain one pipe to EOF keeping only its first *limit* bytes."""
    kept = bytearray()
    truncated = False
    read_once = getattr(stream, "read1", None) or stream.read
    try:
        while True:
            chunk = read_once(65536)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", "replace")
            room = limit - len(kept)
            if room > 0:
                kept.extend(chunk[:room])
            if len(chunk) > room:
                truncated = True
            # Publish per chunk so an unfinishable drain leaves its bytes.
            state["data"] = kept
            state["truncated"] = truncated
    except (OSError, ValueError) as exc:
        log_best_effort_failure(logger, "drain a child-process stream", exc)
    state["data"] = bytes(kept)


def _write_stdin(
    stream: Any,
    payload: bytes,
    limit: int,
    state: dict[str, Any],
) -> None:
    """Feed *payload* to the child's stdin beside the drains (a full
    pipe cannot deadlock against a producing child); overflow flags
    ``state["overflow"]`` so partial input never yields a result.
    """
    written = 0
    try:
        view = memoryview(payload)
        for offset in range(0, len(view), 65536):
            chunk = view[offset : offset + 65536]
            written += len(chunk)
            if written > limit:
                state["overflow"] = True
                return
            stream.write(chunk)
        flush = getattr(stream, "flush", None)
        if callable(flush):
            flush()
    except (AttributeError, OSError, TypeError, ValueError) as exc:
        log_best_effort_failure(logger, "write child-process stdin", exc)
    finally:
        _close_stream(stream)


def _universal_newlines(text: str) -> str:
    """LF-only text: parsers assume universal newlines, but raw pipe
    bytes leak a Windows child's CRLF; restore the translation here.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sigterm_exit(signum: int, _frame: Any) -> None:
    raise SystemExit(128 + signum)


def _capped_stream_value(
    value: Any, limit: int, encoding: str, errors: str, text: bool,
) -> tuple[Any, bool]:
    """Cap one stream to its first *limit* bytes: binary untouched,
    text decoded with universal newlines (encode = injected doubles).
    """
    if value is None:
        return ("", False) if text else (b"", False)
    data = (
        value.encode(encoding, errors) if isinstance(value, str) else bytes(value)
    )
    truncated = len(data) > limit
    if not text:
        return data[:limit], truncated
    return _universal_newlines(data[:limit].decode(encoding, errors)), truncated
