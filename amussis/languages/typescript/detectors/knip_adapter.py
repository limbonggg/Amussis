"""Knip adapter — dead exports detection via Knip.

Runs ``npx knip --reporter json`` as a subprocess and parses its JSON output
into the entry dicts expected by detect_dead_exports().

Knip understands re-exports, barrel files, dynamic imports, and entry points —
far more accurate than the old grep-based approach.

``detect_with_knip_result`` returns both the entries and *why* nothing ran, so
``detect exports`` can refuse instead of printing "No dead exports found." over
a tree Knip never actually read. ``[]`` entries with an ``ok`` status is the
only clean result.
"""

from __future__ import annotations

import json
import logging
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.file_paths import rel
from amussis.base.exec_resolution import resolve_tool_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES, run_bounded
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.base.types import DetectorCoverageStatus

logger = logging.getLogger(__name__)

_EXPORTS_IMPACT = (
    "Dead exports are missing from this scan, so an empty exports result does "
    "not mean the tree's exports are all used."
)


KnipRunState = Literal[
    "ok",
    "missing_npx",
    "missing_tool",
    "timeout",
    "error",
    "empty_output",
    "parse_error",
    "scan_path_missing",
    "refused",
]

# Knip runs from the project's own node_modules (project-installed code)
# and interprets project configuration (knip config / package.json) that
# can steer which project code it loads and executes.
KNIP_CAPABILITIES = ("executes_project_tool", "reads_project_config")

@dataclass(frozen=True)
class KnipRunStatus:
    """Typed execution status for one Knip invocation.

    Only ``ok`` means Knip produced a report. Every other state means the tree
    was never checked, so an empty entry list is not a clean result.

    The generic ``ToolRunResult`` vocabulary (``_framework/generic_parts``) is
    not reused: its ``tool_not_found`` folds "no npx" into "no knip", and those
    need different install instructions ("install Node.js" vs "npm install
    --save-dev knip"), which is the whole value of the refusal message. The
    caller-side contract mirrors ``python/detectors/unused.py``'s
    ``detect_unused_result``: tolerant ``detect_*`` and a reason string.
    """

    state: KnipRunState
    detail: str = ""
    tool: str = "knip"

    @property
    def ran(self) -> bool:
        return self.state == "ok"

    def refusal_reason(self) -> str | None:
        """Why exports were never checked, or None when Knip actually ran."""
        if self.ran:
            return None
        if self.state == "scan_path_missing":
            return self.detail
        return (
            "knip could not run, so this tree's exports were never checked "
            f"({self.detail or self.state})"
        )

    def coverage(self) -> DetectorCoverageStatus | None:
        """Coverage gap for a run that did not check this tree's exports.

        Returns ``None`` for ``ok`` — including a run that found nothing, because
        a genuine clean result is full coverage — and for ``scan_path_missing``,
        where nothing is wrong with Knip: there was no tree to read, so there is
        nothing whose absence could be reported (the same carve-out
        ``ImportLinterRunStatus.coverage()`` gives ``no_config``).

        Every other state means the tree was never read, so the score must say
        so instead of presenting zero export findings as a clean result.
        """
        if self.state in ("ok", "scan_path_missing"):
            return None

        if self.state == "refused":
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.6,
                summary=(
                    "knip was not run in --untrusted-project mode because its "
                    "required tool capabilities are not allowed — this tree's "
                    "dead exports were not checked."
                ),
                impact=_EXPORTS_IMPACT,
                remediation=self.detail,
                tool=self.tool,
                reason=TOOL_EXECUTION_REFUSED_KIND,
            )

        if self.state == "missing_tool":
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.6,
                summary=(
                    "knip is not installed — this tree's dead exports were not checked."
                ),
                impact=_EXPORTS_IMPACT,
                remediation="Install knip: npm install --save-dev knip",
                tool=self.tool,
                reason="missing_dependency",
            )

        if self.state == "missing_npx":
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.6,
                summary=(
                    "`npx` is unavailable, so knip could not be launched and this "
                    "tree's dead exports were not checked."
                ),
                impact=_EXPORTS_IMPACT,
                remediation="Install Node.js (which provides npx), then rerun the scan.",
                tool=self.tool,
                reason="missing_dependency",
            )

        if self.state == "timeout":
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.75,
                summary=(
                    f"knip timed out — this tree's dead exports were not checked "
                    f"this scan ({self.detail})."
                ),
                impact=_EXPORTS_IMPACT,
                remediation=(
                    "Run `npx knip` manually to see why it is slow, then rerun the scan."
                ),
                tool=self.tool,
                reason="timeout",
            )

        if self.state == "parse_error":
            detail = f" ({self.detail})" if self.detail else ""
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.75,
                summary=(
                    "knip produced output that could not be parsed — dead exports "
                    f"may exist and were not reported{detail}."
                ),
                impact=_EXPORTS_IMPACT,
                remediation="Run `npx knip --reporter json` manually and inspect its output.",
                tool=self.tool,
                reason="parse_error",
            )

        if self.state == "empty_output":
            detail = f" ({self.detail})" if self.detail else ""
            return DetectorCoverageStatus(
                detector="exports",
                status="reduced",
                confidence=0.75,
                summary=(
                    "knip returned no JSON report — this tree's dead exports were "
                    f"not checked{detail}."
                ),
                impact=_EXPORTS_IMPACT,
                remediation="Run `npx knip --reporter json` manually to see its error output.",
                tool=self.tool,
                reason="empty_output",
            )

        detail = f" ({self.detail})" if self.detail else ""
        return DetectorCoverageStatus(
            detector="exports",
            status="reduced",
            confidence=0.75,
            summary=(
                f"knip failed to execute — dead exports were not checked{detail}."
            ),
            impact=_EXPORTS_IMPACT,
            remediation="Run `npx knip` manually, then rerun the scan.",
            tool=self.tool,
            reason="execution_error",
        )

def _knip_install_root(path: Path) -> Path | None:
    """Return the nearest directory at or above *path* that owns a local knip.

    ``detect`` hands detectors the language source root — ``<root>/src`` for a
    conventional layout — while npm installs knip next to ``package.json`` at the
    project root. Probing only *path* missed every conventional project, so knip
    never ran. The walk stops at the project root (or at *path* itself when it
    lies outside the project) so an unrelated ``node_modules`` further up cannot
    be adopted.
    """
    project_root = get_project_root()
    candidate = path.resolve()
    try:
        candidate.relative_to(project_root)
        bounded = True
    except ValueError:
        bounded = False
    while True:
        if (candidate / "node_modules" / ".bin" / "knip").exists():
            return candidate
        if not bounded or candidate == project_root or candidate.parent == candidate:
            return None
        candidate = candidate.parent

def _is_missing_knip_binary(output: str) -> bool:
    """True when *output* says npx could not run a local knip executable.

    ``npx --no-install`` never downloads, so this failure means the
    package binary is missing at spawn time (deleted between the local
    probe and the spawn, or npx cannot see the local install from the
    run cwd). That is the installable case: the remedy is installing
    knip as a dev dependency, not re-running npx and hoping an install
    prompt answers itself in an unattended scan.
    """
    return (
        "could not determine executable" in output
        or "knip: command not found" in output
        or "knip.cmd" in output and "not found" in output
    )


def _run_knip(
    path: Path, timeout: int = 120
) -> tuple[dict | None, KnipRunStatus, Path | None]:
    """Run ``npx --no-install knip --reporter json``; return report, status, cwd.

    ``--no-install`` (never ``--yes``): a scan must not auto-confirm a
    registry download of unpinned knip code, unattended or otherwise.
    ``run_root`` is the directory knip ran in — the one that owns
    ``node_modules``, *not* necessarily the scan path. Knip reports paths
    relative to it, so parsing needs it. It is ``None`` when knip never started.
    """
    npx_path = resolve_tool_path("npx", path)
    if not npx_path:
        logger.debug("knip: npx not found")
        return (
            None,
            KnipRunStatus(
                "missing_npx",
                "`npx` was not found on PATH - install Node.js so knip can be launched",
            ),
            None,
        )
    run_root = _knip_install_root(path)
    if run_root is None:
        logger.debug("knip: not installed in node_modules, skipping")
        return (
            None,
            KnipRunStatus(
                "missing_tool",
                f"no local knip install was found at or above {path} "
                "within the project (npm install --save-dev knip)",
            ),
            None,
        )
    refusal = tool_execution_refusal(KNIP_CAPABILITIES)
    if refusal is not None:
        logger.debug("knip: %s", refusal)
        return None, KnipRunStatus("refused", refusal), None
    try:
        # Bounded runner: direct argv (shim wrapping and env scrubbing
        # happen inside), stdin DEVNULL when no input is fed, per-stream
        # caps, ambient scan deadline, tree termination on timeout.
        # ``scan_root`` is *run_root*, not the scanned subdir *path*:
        # Windows taskkill resolution excludes only ``scan_root``, and
        # excluding the broader run root (the cwd) also excludes a
        # planted killer sitting in run_root outside the scanned subdir.
        result = run_bounded(
            [
                npx_path,
                "--no-install",
                "knip",
                "--reporter",
                "json",
                "--no-gitignore",
            ],
            cwd=str(run_root),
            timeout=timeout,
            max_output_bytes=LARGE_MAX_OUTPUT_BYTES,
            scan_root=run_root,
        )
    except FileNotFoundError:
        logger.debug("knip: npx not found")
        return None, KnipRunStatus("missing_npx", "npx could not be executed"), None
    except subprocess.TimeoutExpired:
        logger.debug("knip: timed out after %ds", timeout)
        return None, KnipRunStatus("timeout", f"knip timed out after {timeout}s"), None
    except OSError as exc:
        logger.debug("knip: OSError: %s", exc)
        return None, KnipRunStatus("error", str(exc)), None

    # A capped stream is an incomplete report (or incomplete error
    # output): parsing the kept prefix could read a cut JSON document
    # as a clean or error verdict, so truncation is its own execution
    # failure — the tree's exports were not checked.
    if getattr(result, "truncated", False):
        logger.debug("knip: output truncated at the size cap")
        return (
            None,
            KnipRunStatus(
                "error", "knip output exceeded the size cap and was truncated"
            ),
            None,
        )

    stdout = result.stdout.strip()
    combined_output = f"{getattr(result, 'stdout', '') or ''}\n{getattr(result, 'stderr', '') or ''}"
    if not stdout:
        returncode = getattr(result, "returncode", None)
        if _is_missing_knip_binary(combined_output):
            return (
                None,
                KnipRunStatus(
                    "missing_tool",
                    "npx could not run a local knip executable "
                    f"(exit code {returncode})",
                ),
                None,
            )
        detail = "knip printed no JSON report"
        if isinstance(returncode, int) and returncode != 0:
            detail = f"knip printed no JSON report (exit code {returncode})"
        return None, KnipRunStatus("empty_output", detail), None

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        logger.debug("knip: JSON parse error: %s", exc)
        return (
            None,
            KnipRunStatus("parse_error", f"knip output was not valid JSON: {exc}"),
            None,
        )
    if not isinstance(data, dict):
        return (
            None,
            KnipRunStatus(
                "parse_error",
                f"knip report was not a JSON object (got {type(data).__name__})",
            ),
            None,
        )
    returncode = getattr(result, "returncode", None)
    if isinstance(returncode, int) and returncode > 1:
        if _is_missing_knip_binary(combined_output):
            return (
                None,
                KnipRunStatus(
                    "missing_tool",
                    f"npx could not run a local knip executable "
                    f"(exit code {returncode})",
                ),
                None,
            )
        detail = f"knip exited with code {returncode}"
        stderr = getattr(result, "stderr", None)
        if isinstance(stderr, str):
            interesting = [
                line.strip()
                for line in stderr.splitlines()
                if line.strip() and not line.strip().startswith("npm notice")
            ]
            if interesting:
                detail = f"{detail}: {' '.join(interesting)[:200]}"
        return None, KnipRunStatus("error", detail), None
    return data, KnipRunStatus("ok"), run_root


def _normalize_path(raw: str, *, cwd: Path, scan_path: Path) -> str:
    """Return a path relative to PROJECT_ROOT, scoped to scan_path.

    ``raw`` is relative to *cwd* — the directory knip ran in — which is the
    project root that owns ``node_modules``, not necessarily *scan_path*.
    """
    p = Path(raw)
    if not p.is_absolute():
        p = (cwd / p).resolve()
    try:
        p.relative_to(scan_path.resolve())
    except ValueError:
        return ""
    return rel(str(p))


def detect_with_knip_result(path: Path) -> tuple[list[dict] | None, KnipRunStatus]:
    """Run Knip; return ``(entries, status)``.

    ``entries`` is ``None`` when Knip produced no usable report at all, and
    ``[]`` when it ran and found nothing. Only the latter is a clean result.
    """
    if not path.is_dir():
        suggestion = path.parent if path.parent.is_dir() else None
        if suggestion is None:
            root = get_project_root()
            suggestion = root if root.is_dir() and root != path.resolve() else None
        hint = f"; pass `--path {suggestion}` to check that tree" if suggestion else ""
        return None, KnipRunStatus(
            "scan_path_missing", f"{path} is not a directory{hint}"
        )
    data, status, run_root = _run_knip(path)
    if data is None:
        return None, status
    return _parse_knip_issues(data, cwd=run_root or path, scan_path=path), status

def _symbol_line(symbol: dict) -> int:
    """Return the 1-based line of one reported symbol, or 0 when absent.

    knip's json reporter puts ``line``/``col``/``pos`` flat on each symbol --
    ``pos`` is a character offset, not a line. Reading only a nested
    ``pos.start.line`` gave every entry from a current knip ``line: 0``, and
    treating an integer ``pos`` as a line pointed at a character offset. Read
    the flat field first; keep the nested shape as a fallback so an older
    report still yields the line it states.
    """
    line = symbol.get("line")
    if isinstance(line, int) and line > 0:
        return line
    pos = symbol.get("pos")
    if isinstance(pos, dict):
        start = pos.get("start")
        if isinstance(start, dict):
            nested = start.get("line")
            if isinstance(nested, int) and nested > 0:
                return nested
    return 0

def _parse_knip_issues(data: dict, *, cwd: Path, scan_path: Path) -> list[dict]:
    """Normalize a knip report object into dead-export entries."""
    entries: list[dict] = []

    for issue in data.get("issues", []):
        raw_file = issue.get("file", "")
        norm = _normalize_path(raw_file, cwd=cwd, scan_path=scan_path)
        if not norm:
            continue

        for export in issue.get("exports", []):
            name = export.get("name", "")
            if not name:
                continue
            entries.append(
                {
                    "file": norm,
                    "name": name,
                    "line": _symbol_line(export),
                    "kind": "export",
                }
            )

        for export in issue.get("types", []):
            name = export.get("name", "")
            if not name:
                continue
            entries.append(
                {
                    "file": norm,
                    "name": name,
                    "line": _symbol_line(export),
                    "kind": "type",
                }
            )

    logger.debug("knip: %d dead exports", len(entries))
    return entries
