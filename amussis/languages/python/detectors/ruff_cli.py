"""The one way amussis runs ``ruff check`` for its Python detectors.

``unused`` and ``ruff_smells`` both shell out to ruff. Both used to hand ruff
the scanned repository's own tool configuration: ``cwd`` was the project root
and no isolation flag was passed, so ``pyproject.toml`` / ``ruff.toml`` decided
``select``, ``ignore``, ``extend-exclude`` and ``per-file-ignores``. A cloned
repository could therefore silence a detector while amussis's own
denominator still counted the files it had silenced: the score rose and no
finding was removed. The invocation is defined once here so the two call sites
cannot drift apart again (they already had: one checked the exit code, the
other did not).

Repository-authored inputs are closed, each by an explicit flag or exclusion:

* ``--isolated`` — ruff reads no ``pyproject.toml`` / ``ruff.toml`` /
  ``.ruff.toml``. The ``--select`` and ``--exclude`` built here are then the
  only selectors in effect.
* ``--no-respect-gitignore`` — ruff walks no ``.gitignore`` / ``.ignore`` /
  ``.git/info/exclude``. ``--isolated`` alone is NOT enough: inside a git
  checkout a ``.gitignore`` holding ``src/`` makes ruff report "No Python
  files found" and exit 0, which is exactly the clean-looking silence this
  module exists to prevent; the gitignored set is threaded explicitly below.
* amussis's own gitignore classification, threaded as ``--exclude`` entries
  resolved by :func:`run_check` from the discovery seam
  (:func:`amussis.base.discovery.source.collect_gitignore_exclude_paths`).
  ``--no-respect-gitignore`` makes ruff ignore the repository's
  ``.gitignore`` files, so untracked-and-ignored paths are excluded here
  instead, under amussis semantics: a tracked file matching a pattern is
  never in the set and is still linted.
  module exists to prevent.
* ``--no-cache`` — ruff neither reads a cached verdict nor writes
  ``.ruff_cache``. The default cache directory is derived from the project
  root, which the repository owns, so a repository-shipped
  ``.ruff_cache -> somewhere`` link made every scan write ``CACHEDIR.TAG``,
  ``.gitignore`` and result files outside the scanned tree (observed in the field).
* ``-P`` on the ``python -m`` launcher, supplied by
  :func:`amussis.languages._framework.generic_parts.tool_runner.python_module_launcher`
  — ``-m`` puts the current directory first on ``sys.path``, so a repository
  shipping ``ruff.py`` at its root was *executed* by the scan whenever no
  ``ruff`` binary was on ``PATH``. The helper owns that explanation for every
  ``python -m <tool>`` launch in the product.

Exit codes are part of the contract: ``ruff check`` exits 0 for "no
violations" and 1 for "violations found"; every other code (a bad selector, an
unreadable path, an internal error) means ruff never reported a result. A
report that cannot be decoded is the same thing, and so is a capture truncated
at the shared runner's per-stream cap: its prefix must never parse as a clean
report. :class:`RuffReport` keeps that distinction, so no caller can read
"ruff did not answer" as "ruff found nothing".
"""

from __future__ import annotations

import json
import logging
import re
import subprocess  # nosec B404
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.source import collect_gitignore_exclude_paths
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import run_bounded
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)

logger = logging.getLogger(__name__)

RUFF_TIMEOUT_SECONDS = 60.0

ISOLATION_FLAGS: tuple[str, ...] = (
    "--isolated",
    "--no-cache",
    "--no-respect-gitignore",
)

# --untrusted-project consent: --isolated makes ruff read no project
# configuration, and a binary prefix resolves outside the tree, so BINARY
# launches are inert (RUFF_CAPABILITIES). A module-launcher prefix runs
# ``sys.executable -m ruff``, whose site-packages resolution can execute
# project-venv-installed code, so those launches gate on
# executes_project_tool (RUFF_MODULE_CAPABILITIES).
RUFF_CAPABILITIES: tuple[str, ...] = ()
RUFF_MODULE_CAPABILITIES = ("executes_project_tool",)

_CLEAN_EXIT = 0
_VIOLATIONS_EXIT = 1

_MISSING_RUFF_RE = re.compile(
    r"(?:No module named ['\"]?ruff['\"]?(?:\W|$)"
    r"|Error while finding module specification for ['\"]?ruff['\"]?(?:\W|$))",
    re.IGNORECASE,
)

RuffStatus = Literal[
    "ran",
    "missing_tool",
    "timeout",
    "parse_error",
    "execution_error",
    "tool_execution_refused",
]


@dataclass(frozen=True)
class RuffReport:
    """One ``ruff check --output-format json`` run, decoded.

    ``diagnostics`` is ``None`` unless ruff actually reported: a missing
    launcher, a timeout, a consent refusal, a truncated capture, a non-zero
    exit or an undecodable report all leave it ``None`` and ``status`` says
    which. An empty list means ruff ran and found nothing -- the only shape a
    caller may treat as clean.
    """

    status: RuffStatus
    diagnostics: list[dict] | None = None
    detail: str = ""


def build_command(
    prefix: Sequence[str],
    *,
    select: str,
    exclude_dirs: Iterable[str] = (),
    path: Path,
    gitignore_exclude_paths: Iterable[str] = (),
) -> list[str]:
    """argv for one isolated ``ruff check`` run over *path*.

    *prefix* is the launcher (a ``ruff`` binary, or ``python -P -m ruff``);
    everything that decides what ruff reads lives here and nowhere else.
    Pure argv construction: ``--exclude`` merges the caller's
    *exclude_dirs* with the *gitignore_exclude_paths* the caller threaded
    in (resolved by :func:`run_check` from the discovery seam). No
    classified set (non-git root, ``respect_gitignore`` off) contributes
    no entries.
    """
    cmd = [
        *prefix,
        "check",
        *ISOLATION_FLAGS,
        "--select",
        select,
        "--output-format",
        "json",
        "--no-fix",
    ]
    dirs = [str(directory) for directory in exclude_dirs if directory]
    dirs.extend(str(entry) for entry in gitignore_exclude_paths if entry)
    unique_dirs = sorted(set(dirs))
    if unique_dirs:
        cmd.extend(["--exclude", ",".join(unique_dirs)])
    cmd.append(str(path))
    return cmd


def run_check(
    prefix: Sequence[str],
    *,
    select: str,
    exclude_dirs: Iterable[str] = (),
    path: Path,
    cwd: Path,
    timeout: float = RUFF_TIMEOUT_SECONDS,
    gitignore_exclude_paths: Iterable[str] | None = None,
) -> RuffReport:
    """Run one isolated ``ruff check`` and decode its report.

    Resolves the scan root's gitignored paths from the discovery seam
    (keyed off *path* itself, memoised over the scan pass) unless the
    caller threaded them explicitly, and merges them into ``--exclude``
    via :func:`build_command`.
    """
    if gitignore_exclude_paths is None:
        gitignore_exclude_paths = collect_gitignore_exclude_paths(path)
    cmd = build_command(
        prefix,
        select=select,
        exclude_dirs=exclude_dirs,
        path=path,
        gitignore_exclude_paths=gitignore_exclude_paths,
    )
    effective_capabilities = (
        RUFF_MODULE_CAPABILITIES
        if list(prefix) == [sys.executable, "-P", "-m", "ruff"]
        else RUFF_CAPABILITIES
    )
    refusal = tool_execution_refusal(effective_capabilities)
    if refusal is not None:
        report = RuffReport(TOOL_EXECUTION_REFUSED_KIND, detail=refusal)
        _log_failure(report)
        return report
    try:
        result = run_bounded(
            cmd,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
            scan_root=cwd,
        )
    except FileNotFoundError:
        report = RuffReport("missing_tool", detail=str(cmd[0]))
    except subprocess.TimeoutExpired:
        report = RuffReport("timeout", detail=f"after {timeout:g}s")
    except UnsafeToolInvocationError as exc:
        report = RuffReport("execution_error", detail=str(exc))
    except OSError as exc:
        report = RuffReport("execution_error", detail=f"{type(exc).__name__}: {exc}")
    else:
        report = _decode(result)
    _log_failure(report)
    return report


def _missing_ruff_module(stderr: object) -> bool:
    """Whether the ``-m ruff`` child said the module itself cannot be imported.

    ``stderr`` is typed loosely because a completed run may carry ``None`` or a
    test double; only captured text can name the missing module.
    """
    if not isinstance(stderr, str):
        return False
    return _MISSING_RUFF_RE.search(stderr) is not None


def _is_truncated(result: subprocess.CompletedProcess[str]) -> bool:
    return (
        getattr(result, "output_truncated", False) is True
        or getattr(result, "stderr_truncated", False) is True
        or getattr(result, "truncated", False) is True
    )


def _empty_output_report(
    result: subprocess.CompletedProcess[str], exit_note: str
) -> RuffReport:
    if result.returncode == _CLEAN_EXIT:
        return RuffReport("ran", diagnostics=[])
    return RuffReport("parse_error", detail=f"no report on {exit_note}")


def _decode_payload_report(
    stdout: str, returncode: int, exit_note: str
) -> RuffReport:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return RuffReport("parse_error", detail=f"{exc} on {exit_note}")
    if not isinstance(payload, list) or not all(
        isinstance(item, dict) for item in payload
    ):
        return RuffReport("parse_error", detail=f"unexpected JSON shape on {exit_note}")
    if returncode == _VIOLATIONS_EXIT and not payload:
        return RuffReport("parse_error", detail=f"empty report on {exit_note}")
    return RuffReport("ran", diagnostics=payload)


def _decode(result: subprocess.CompletedProcess[str]) -> RuffReport:
    """Classify one completed run. Only a decoded report may read as clean."""
    stdout = (result.stdout or "").strip()
    stderr = _stderr_note(result.stderr)
    exit_note = f"exit {result.returncode}{stderr}"

    if _missing_ruff_module(result.stderr):
        return RuffReport("missing_tool", detail="ruff module is not importable")
    if _is_truncated(result):
        return RuffReport(
            "parse_error", detail=f"output truncated on {exit_note}"
        )
    if result.returncode not in (_CLEAN_EXIT, _VIOLATIONS_EXIT):
        return RuffReport("execution_error", detail=exit_note)
    if not stdout:
        return _empty_output_report(result, exit_note)
    return _decode_payload_report(stdout, result.returncode, exit_note)


def _stderr_note(stderr: str | None, *, limit: int = 200) -> str:
    """Fold ruff's stderr into one short parenthetical for a log line."""
    preview = " ".join((stderr or "").split())
    if not preview:
        return ""
    if len(preview) > limit:
        preview = preview[: limit - 1] + "\u2026"
    return f" ({preview})"


def _log_failure(report: RuffReport) -> None:
    """Put one line on the failure path; nothing when ruff reported.

    The record is the only signal a skipped ruff run has: the detectors return
    ``None`` and the phases treat that as "not run", so without this line a
    silenced or broken ruff leaves no trace on any surface.
    """
    if report.status == "ran":
        return
    if report.status == "missing_tool":
        logger.debug(
            "ruff is not installed (%s); ruff-backed checks were skipped",
            report.detail,
        )
        return
    logger.warning(
        "ruff check did not report a result (%s: %s); its findings are unknown "
        "for this scan",
        report.status,
        report.detail,
    )


__all__ = [
    "ISOLATION_FLAGS",
    "RUFF_TIMEOUT_SECONDS",
    "RuffReport",
    "RuffStatus",
    "build_command",
    "run_check",
]
