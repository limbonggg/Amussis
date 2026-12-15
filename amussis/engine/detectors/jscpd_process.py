"""jscpd subprocess mechanics: spawn, timeout termination, child env.

Pure move out of :mod:`amussis.engine.detectors.jscpd_adapter` so the
adapter stays under the module-size ratchet. The adapter re-imports
every name below, so the ``jscpd_adapter._run_jscpd_command`` patch
seam tests rely on keeps intercepting ``detect_with_jscpd_result``,
the adapter's status-carrying entry point (its ``JscpdResult``
carrier separates "ran, no duplicates" from "not measured"). The
bounded spawn itself is owned by
:func:`amussis.base.process_runner.run_bounded`; this module only
adapts its result to ``subprocess.CompletedProcess`` and raises on a
nonzero exit for the adapter's existing handlers.
"""

from __future__ import annotations

import os
import signal as signal  # noqa: F401  (patch seam: jscpd_adapter.signal)
import subprocess  # nosec B404
from pathlib import Path

from amussis.base.exec_resolution import build_child_env
from amussis.base.process_runner import (
    DEFAULT_MAX_OUTPUT_BYTES,
    run_bounded,
    terminate_process_tree,
)

def _terminate_process_tree(
    proc: subprocess.Popen[str],
    *,
    scan_root: str | os.PathLike[str] | None = None,
) -> None:
    """Best-effort termination for jscpd and descendants on timeout.

    Delegates to the shared terminator: POSIX ``killpg`` on the
    session group, Windows ``taskkill /T`` resolved outside
    *scan_root* (default: the current directory).
    """
    terminate_process_tree(proc, scan_root=scan_root)


def _reason_text(exc: BaseException) -> str:
    """One-line failure reason for user-facing warnings: strerror only.

    Reduced-coverage honesty: a skipped optional tool must name *why* it
    skipped, or the warning teaches nothing. The text is the exception's
    ``strerror`` only — never ``str(exc)`` (for ``CalledProcessError``
    that embeds the full command line: scan paths and ``--ignore``
    globs), never a traceback, never raw tool output (same discipline
    as ``log_best_effort_failure``). Exceptions without a ``strerror``
    contribute their type name only; callers fold in richer facts
    (exit codes) themselves.
    """
    strerror = getattr(exc, "strerror", None)
    if isinstance(strerror, str) and strerror:
        return " ".join(strerror.split())[:200]
    return type(exc).__name__


def _jscpd_env(cmd_prefix: list[str]) -> dict[str, str] | None:
    """Child env for the npx path: skip npm's per-invocation registry re-check.

    Warm-cache npx overhead measured ~0.27s of a ~0.30s invocation (the
    direct binary runs in ~0.03s); `prefer-offline` cuts that by a third
    and still downloads on a cold cache (`prefer`, never `offline`). A
    user-set value in any spelling wins; the installed-binary path and
    non-jscpd commands are untouched (inherit parent env exactly).
    """
    if not cmd_prefix or "jscpd" not in Path(cmd_prefix[-1]).name:
        return None
    if not any(Path(part).name.lower().startswith("npx") for part in cmd_prefix):
        return None
    for key in os.environ:
        if key.upper().replace("-", "_") == "NPM_CONFIG_PREFER_OFFLINE":
            return None
    return build_child_env(
        {"NPM_CONFIG_PREFER_OFFLINE": "true", "npm_config_prefer_offline": "true"}
    )


def _run_jscpd_command(
    cmd: list[str],
    *,
    timeout: int,
    env: dict[str, str] | None = None,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> subprocess.CompletedProcess[str]:
    # Bounded shared runner: prepared spawn, scrubbed env (``env`` is a
    # caller-built overlay — ``_jscpd_env`` scrubbed env or None — and
    # scrubbing runs last inside the runner, so no caller can re-add
    # the anchor key), session/process-group spawn, capped streams,
    # and tree termination on timeout. jscpd's JSON verdict comes
    # from its report file, not stdout, so a capped stdout stream
    # cannot make the adapter parse partial JSON as a verdict; a
    # nonzero exit still raises below with the capped stderr prefix,
    # so error detection rides on the exit code, not stream length.
    result = run_bounded(
        cmd,
        timeout=timeout,
        env=env,
        max_output_bytes=max_output_bytes,
    )
    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode,
            cmd,
            output=result.stdout,
            stderr=result.stderr,
        )
    return result

__all__ = [
    "_jscpd_env",
    "_reason_text",
    "_run_jscpd_command",
    "_terminate_process_tree",
]
