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

Four repository-authored inputs are closed, each by an explicit flag:

* ``--isolated`` — ruff reads no ``pyproject.toml`` / ``ruff.toml`` /
  ``.ruff.toml``. The ``--select`` and ``--exclude`` built here are then the
  only selectors in effect.
* ``--no-respect-gitignore`` — ruff walks no ``.gitignore`` / ``.ignore`` /
  ``.git/info/exclude``. ``--isolated`` alone is NOT enough: inside a git
  checkout a ``.gitignore`` holding ``src/`` makes ruff report "No Python
  files found" and exit 0, which is exactly the clean-looking silence this
  module exists to prevent.
* ``--no-cache`` — ruff neither reads a cached verdict nor writes
  ``.ruff_cache``. The default cache directory is derived from the project
  root, which the repository owns, so a repository-shipped
  ``.ruff_cache -> somewhere`` link made every scan write ``CACHEDIR.TAG``,
  ``.gitignore`` and result files outside the scanned tree (wave-67 D1b
  recorded that artifact).
* ``-P`` on the ``python -m`` launcher, supplied by
  :func:`amussis.languages._framework.generic_parts.tool_runner.python_module_launcher`
  — ``-m`` puts the current directory first on ``sys.path``, so a repository
  shipping ``ruff.py`` at its root was *executed* by the scan whenever no
  ``ruff`` binary was on ``PATH``. The helper owns that explanation for every
  ``python -m <tool>`` launch in the product.

Exit codes are part of the contract: ``ruff check`` exits 0 for "no
violations" and 1 for "violations found"; every other code (a bad selector, an
unreadable path, an internal error) means ruff never reported a result. A
report that cannot be decoded is the same thing. :class:`RuffReport` keeps that
distinction, so no caller can read "ruff did not answer" as "ruff found
nothing".
"""

from __future__ import annotations

import json
import logging
import re
import subprocess  # nosec B404
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

#: Wall-clock budget for one run. The detectors lint the whole scan tree in a
#: single invocation, so the budget is per detector; it matches the other
#: external tool adapters in this package (bandit, import-linter, pyflakes).
RUFF_TIMEOUT_SECONDS = 60.0

#: What makes the run a function of the source tree alone. See the docstring.
ISOLATION_FLAGS: tuple[str, ...] = (
    "--isolated",
    "--no-cache",
    "--no-respect-gitignore",
)

#: Exit codes that mean "ruff completed": 0 = no violations, 1 = violations.
#: Anything else is a run that reported nothing.
_CLEAN_EXIT = 0
_VIOLATIONS_EXIT = 1

#: The interpreter's own refusal when ``-m ruff`` cannot import the module.
#: The parent's availability check can be satisfied by a repo-shipped
#: ``ruff.py`` while the ``-P`` child -- which does not put the scanned tree on
#: ``sys.path`` -- cannot import it. That is an absent tool, not a report ruff
#: failed to produce. CPython prints the first form for a missing top-level
#: module and the second when spec lookup itself fails; the trailing boundary
#: keeps ``ruff_something`` from matching.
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
]


@dataclass(frozen=True)
class RuffReport:
    """One ``ruff check --output-format json`` run, decoded.

    ``diagnostics`` is ``None`` unless ruff actually reported: a missing
    launcher, a timeout, a non-zero exit or an undecodable report all leave it
    ``None`` and ``status`` says which. An empty list means ruff ran and found
    nothing -- the only shape a caller may treat as clean.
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
) -> list[str]:
    """argv for one isolated ``ruff check`` run over *path*.

    *prefix* is the launcher (a ``ruff`` binary, or ``python -P -m ruff``);
    everything that decides what ruff reads lives here and nowhere else.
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
    if dirs:
        cmd.extend(["--exclude", ",".join(dirs)])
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
) -> RuffReport:
    """Run one isolated ``ruff check`` and decode its report."""
    cmd = build_command(prefix, select=select, exclude_dirs=exclude_dirs, path=path)
    try:
        result = subprocess.run(  # nosec B603
            cmd,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
        )
    except FileNotFoundError:
        report = RuffReport("missing_tool", detail=str(cmd[0]))
    except subprocess.TimeoutExpired:
        report = RuffReport("timeout", detail=f"after {timeout:g}s")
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


def _decode(result: subprocess.CompletedProcess[str]) -> RuffReport:
    """Classify one completed run. Only a decoded report may read as clean."""
    stdout = (result.stdout or "").strip()
    stderr = _stderr_note(result.stderr)
    exit_note = f"exit {result.returncode}{stderr}"

    if _missing_ruff_module(result.stderr):
        # The parent's availability check can see a repo-shipped ``ruff.py``
        # that the isolated child cannot import. The tool was absent for this
        # run, so nothing the process wrote to stdout is a trustworthy report.
        return RuffReport("missing_tool", detail="ruff module is not importable")
    if result.returncode not in (_CLEAN_EXIT, _VIOLATIONS_EXIT):
        return RuffReport("execution_error", detail=exit_note)
    if not stdout:
        # Exit 0 means ruff itself asserts "no violations", so an empty report
        # is a genuine clean result. Exit 1 asserts violations were found; an
        # empty report then contradicts the exit code (a truncated capture, a
        # half-broken install), and reading it as clean is the bug this module
        # fixes -- ``detect_unused_checked`` falls back to pyflakes instead.
        if result.returncode == _CLEAN_EXIT:
            return RuffReport("ran", diagnostics=[])
        return RuffReport("parse_error", detail=f"no report on {exit_note}")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return RuffReport("parse_error", detail=f"{exc} on {exit_note}")
    if not isinstance(payload, list) or not all(
        isinstance(item, dict) for item in payload
    ):
        return RuffReport("parse_error", detail=f"unexpected JSON shape on {exit_note}")
    if result.returncode == _VIOLATIONS_EXIT and not payload:
        # The exit code says a violation exists and the report names none:
        # reporting "clean" here would discard a finding ruff counted.
        return RuffReport("parse_error", detail=f"empty report on {exit_note}")
    return RuffReport("ran", diagnostics=payload)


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
        # Expected on an install without ruff; the caller falls back or records
        # the gap, so this is not a warning-level event on every scan.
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
