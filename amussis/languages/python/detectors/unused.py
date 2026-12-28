"""Python unused detection via ruff (F401=unused imports, F841=unused vars)."""

from __future__ import annotations

import importlib.util
import re
import subprocess  # nosec B404
from pathlib import Path

from amussis.base.discovery.source import collect_exclude_dirs as _collect_exclude_dirs
from amussis.base.discovery.source import find_py_files
from amussis.base.discovery.paths import get_project_root
from amussis.base.exec_resolution import UnsafeToolInvocationError, resolve_tool_path
from amussis.base.process_runner import BoundedCompletedProcess, run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.languages._framework.generic_parts.tool_exclusions import (
    drop_excluded_entries,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    python_module_launcher,
)
from amussis.languages.python.detectors import ruff_cli

# pyflakes has no configuration file concept, so it interprets no
# repository configuration; but it always runs under the -P module
# launcher, whose site-packages resolution can execute project-venv
# code, so consent gates it on executes_project_tool.
PYFLAKES_CAPABILITIES = ("executes_project_tool",)


def _selected_codes(category: str) -> list[str]:
    select = []
    if category in ("all", "imports"):
        select.append("F401")
    if category in ("all", "vars"):
        select.append("F841")
    return select


def _extract_unused_name(message: str, *, name_re: re.Pattern[str]) -> str:
    match = name_re.search(message)
    return match.group(1) if match else message.split()[0]


def _parse_ruff_diagnostics(
    diagnostics: list[dict],
    *,
    category: str,
) -> list[dict]:
    entries = []
    name_re = re.compile(r"`([^`]+)`")
    for diagnostic in diagnostics:
        code = diagnostic.get("code", "")
        filepath = diagnostic.get("filename", "")

        if code == "F401" and filepath.endswith("__init__.py"):
            continue

        cat = "imports" if code == "F401" else "vars"
        if category != "all" and cat != category:
            continue

        message = diagnostic.get("message", "")
        name = _extract_unused_name(message, name_re=name_re)
        if name.startswith("_"):
            continue

        location = diagnostic.get("location", {})
        entries.append(
            {
                "file": filepath,
                "line": location.get("row", 0),
                "col": location.get("column", 0),
                "name": name,
                "category": cat,
            }
        )
    return entries


_PYFLAKES_LOCATION = (
    r"^(?P<path>.+?):(?P<line>\d+)(?::(?P<col>\d+))?(?::|\s)\s*"
)

_PYFLAKES_UNUSED_IMPORT_RE = re.compile(
    _PYFLAKES_LOCATION + r"'(?P<name>[^']+)' imported but unused\s*$"
)
_PYFLAKES_UNUSED_VARIABLE_RE = re.compile(
    _PYFLAKES_LOCATION
    + r"local variable '(?P<name>[^']+)' is assigned to but never used\s*$"
)


def _pyflakes_import_entry(line: str, category: str) -> dict | None:
    match = _PYFLAKES_UNUSED_IMPORT_RE.match(line)
    if match is None or category not in ("all", "imports"):
        return None
    filepath = match.group("path")
    if filepath.endswith("__init__.py"):
        return None
    return {
        "file": filepath,
        "line": int(match.group("line")),
        "col": int(match.group("col") or 0),
        "name": match.group("name"),
        "category": "imports",
    }


def _pyflakes_variable_entry(line: str, category: str) -> dict | None:
    match = _PYFLAKES_UNUSED_VARIABLE_RE.match(line)
    if match is None or category not in ("all", "vars"):
        return None
    return {
        "file": match.group("path"),
        "line": int(match.group("line")),
        "col": int(match.group("col") or 0),
        "name": match.group("name"),
        "category": "vars",
    }


def _parse_pyflakes_lines(
    lines: list[str],
    *,
    category: str,
) -> list[dict]:
    """Extract unused imports/variables from a pyflakes report.

    A message this detector does not recognise (``undefined name``, a
    redefinition, a syntax error) matches neither pattern, so a completed run
    that found only those stays a clean result rather than a refusal.
    """
    entries: list[dict] = []
    for line in lines:
        entry = _pyflakes_import_entry(line, category)
        if entry is None:
            entry = _pyflakes_variable_entry(line, category)
        if entry is not None:
            entries.append(entry)
    return entries


def detect_unused(path: Path, category: str = "all") -> tuple[list[dict], int]:
    """Detect unused imports and variables using ruff.

    Falls back to pyflakes if ruff is not available.
    Returns (entries, total_files_checked). The total comes from file
    discovery, which already prunes excluded paths, so an excluded file never
    inflates the population this detector is scored against.

    Stays tolerant of a missing linter: ``phases.py`` runs this inside a scan
    that must not die because ruff is absent. ``cmd_unused`` uses
    :func:`detect_unused_result` to tell "no unused symbols" from "no linter".
    """
    entries, total_files, _ = detect_unused_result(path, category)
    return entries, total_files


def _consent_refusal_detail() -> str | None:
    """The consent refusal that kept a fallback linter from running, if any.

    Re-evaluates the same gate each fallback applies at its launch seam, for
    the launcher that fallback would choose: the ruff module launcher gates
    on ``executes_project_tool`` (a resolved ruff binary is inert), and
    pyflakes always launches as a module. A refusal is only reported when
    the corresponding module is present, so an absent tool still reads as
    missing rather than refused.
    """
    try:
        ruff_is_module = importlib.util.find_spec("ruff") is not None
    except (ImportError, ValueError):
        ruff_is_module = False
    if ruff_is_module:
        refusal = tool_execution_refusal(ruff_cli.RUFF_MODULE_CAPABILITIES)
        if refusal is not None:
            return refusal
    try:
        pyflakes_present = importlib.util.find_spec("pyflakes") is not None
    except (ImportError, ValueError):
        pyflakes_present = False
    if pyflakes_present:
        return tool_execution_refusal(PYFLAKES_CAPABILITIES)
    return None


def detect_unused_result(
    path: Path, category: str = "all"
) -> tuple[list[dict], int, str | None]:
    """Detect unused symbols, reporting why when no linter could answer.

    Returns ``(entries, total_files, reason)``. ``reason`` is ``None`` whenever
    *either* linter actually ran -- including when it ran and found nothing,
    because a genuine clean result is not a failure. When a consent refusal
    is what kept both linters from running, ``reason`` carries that refusal
    detail verbatim (naming the exact ``--allow-tool-execution`` flag) instead
    of install advice.
    """
    total_files = len(find_py_files(path))

    entries = _try_ruff(path, category)
    if entries is None:
        entries = _try_pyflakes(path, category)
    if entries is None:
        refusal = _consent_refusal_detail()
        if refusal is not None:
            return ([], total_files, refusal)
        return (
            [],
            total_files,
            "neither ruff nor pyflakes could run, so unused symbols were never "
            "checked (install ruff: pip install ruff, or pyflakes: "
            "pip install pyflakes; verify with `ruff check --select F401,F841 .` "
            "or `python -m pyflakes .`, then rerun the scan)",
        )

    return (
        drop_excluded_entries(entries, get_project_root()),
        total_files,
        None,
    )


def _try_ruff(path: Path, category: str) -> list[dict] | None:
    """Try ruff for unused detection.

    Returns ``None`` -- never ``[]`` -- when ruff did not report a result, so
    the caller falls back to pyflakes and, failing that, records the gap. The
    invocation, its isolation from the scanned repository's ruff configuration
    and the exit-code contract live in :mod:`ruff_cli`.
    """
    select = _selected_codes(category)
    if not select:
        return []

    exclude_dirs = _collect_exclude_dirs(path)
    if importlib.util.find_spec("ruff") is not None:
        prefix = python_module_launcher("ruff")
    else:
        ruff_executable = resolve_tool_path("ruff", get_project_root())
        if ruff_executable is None:
            return None
        prefix = [ruff_executable]

    report = ruff_cli.run_check(
        prefix,
        select=",".join(select),
        exclude_dirs=exclude_dirs,
        path=path,
        cwd=get_project_root(),
    )
    if report.diagnostics is None:
        return None
    return _parse_ruff_diagnostics(report.diagnostics, category=category)


def _pyflakes_unavailable() -> bool:
    if importlib.util.find_spec("pyflakes") is None:
        return True
    return tool_execution_refusal(PYFLAKES_CAPABILITIES) is not None


def _run_pyflakes_process(path: Path) -> BoundedCompletedProcess[str] | None:
    try:
        return run_bounded(
            [*python_module_launcher("pyflakes"), str(path)],
            capture_output=True,
            text=True,
            cwd=get_project_root(),
            timeout=60,
            scan_root=get_project_root(),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, UnsafeToolInvocationError):
        return None


def _pyflakes_truncated(result: BoundedCompletedProcess[str]) -> bool:
    return (
        getattr(result, "output_truncated", False) is True
        or getattr(result, "stderr_truncated", False) is True
        or getattr(result, "truncated", False) is True
    )


def _pyflakes_launch_failed(stderr: str) -> bool:
    return any(
        marker in stderr
        for marker in (
            "No module named pyflakes",
            "ModuleNotFoundError",
            "ImportError",
            "Traceback (most recent call last)",
        )
    )


def _pyflakes_output(result: BoundedCompletedProcess[str]) -> str | None:
    if result.returncode not in (0, 1):
        return None
    if _pyflakes_truncated(result):
        return None
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    if _pyflakes_launch_failed(stderr):
        return None
    output = stdout + stderr
    if result.returncode == 1 and not output.strip():
        return None
    return output


def _try_pyflakes(path: Path, category: str) -> list[dict] | None:
    """Fallback: try pyflakes for unused detection.

    Returns ``None`` -- never ``[]`` -- when the run did not report. Exit 1
    alone cannot mean "clean": ``python -P -m pyflakes`` exits 1 both for
    "problems found" and for a launch that failed before any analysis (the
    module missing where it runs, a shadowing ``PYTHONPATH``, a broken
    install printing a traceback), and a truncated capture exits 1 with no
    output at all. ``[]`` is reserved for a run that answered: exit 0, or
    exit 1 with output -- pyflakes reports many messages this detector does
    not extract (``undefined name``, redefinitions, syntax errors), and a
    category filter that dropped every finding still means it checked the
    tree. A capture truncated at the shared runner's cap is likewise a
    refusal: its prefix is not the full report.
    """
    if _pyflakes_unavailable():
        return None
    result = _run_pyflakes_process(path)
    if result is None:
        return None
    output = _pyflakes_output(result)
    if output is None:
        return None
    return _parse_pyflakes_lines(output.splitlines(), category=category)
