"""jscpd subprocess mechanics: spawn, timeout termination, child env.

Pure move out of :mod:`amussis.engine.detectors.jscpd_adapter` so the
adapter stays under the module-size ratchet. The adapter re-imports
every name below, so the ``jscpd_adapter._run_jscpd_command`` patch
seam tests rely on keeps intercepting ``detect_with_jscpd``.
"""

from __future__ import annotations

import os
import signal as signal  # noqa: F401  (patch seam: jscpd_adapter.signal)
import subprocess  # nosec B404
from pathlib import Path

from amussis.base.exec_resolution import build_child_env, prepare_spawn_command

def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """Best-effort termination for jscpd and descendants on timeout."""
    if os.name == "nt":
        # No POSIX process groups: taskkill /T walks the tree by pid.
        # Direct ``Popen`` (not ``subprocess.run``, which wraps ``Popen``
        # in a ``with`` block): a substituted ``Popen`` must not recurse
        # into the terminator's own spawn, and termination stays
        # best-effort either way.
        try:
            killer = subprocess.Popen(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=build_child_env(),
            )
            killer.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired, TypeError, AttributeError):
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        return
    except (AttributeError, ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.kill()
    except OSError:
        return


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
    cmd: list[str], *, timeout: int, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    # ``start_new_session`` is POSIX ``setsid``; on Windows CPython raises
    # ``ValueError`` for it, which the caller's arms would misread as a
    # tool failure. The Windows equivalent is a new process group so the
    # timeout path can still terminate the tree.
    popen_kwargs: dict = (
        # The constant exists only on Windows, so it is resolved dynamically:
        # a static reference fails type-checking on POSIX even though this
        # branch never executes there.
        {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    spawn_cmd = prepare_spawn_command(cmd)
    # ``env`` is a caller-built overlay (``_jscpd_env``: scrubbed env or
    # None). Scrubbing is unconditional and runs last inside
    # build_child_env(): the overlay's non-anchor entries (e.g. the npm
    # prefer-offline keys) land, but no caller — even one handing back
    # os.environ-derived content — can re-add the anchor key.
    child_env = build_child_env(env)
    proc = subprocess.Popen(  # nosec B603
        spawn_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=child_env,
        **popen_kwargs,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_tree(proc)
        stdout, stderr = proc.communicate()
        raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from exc
    result = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    if proc.returncode:
        raise subprocess.CalledProcessError(
            proc.returncode,
            cmd,
            output=stdout,
            stderr=stderr,
        )
    return result

__all__ = [
    "_jscpd_env",
    "_reason_text",
    "_run_jscpd_command",
    "_terminate_process_tree",
]
