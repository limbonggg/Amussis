"""Python unused detection via ruff (F401=unused imports, F841=unused vars)."""

from __future__ import annotations

import importlib.util
import re
import subprocess  # nosec B404
from pathlib import Path

from amussis.base.discovery.source import collect_exclude_dirs as _collect_exclude_dirs
from amussis.base.discovery.source import find_py_files
from amussis.base.discovery.paths import get_project_root
from amussis.base.exec_resolution import build_child_env, resolve_tool_path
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
    entries = []
    for line in lines:
        import_match = _PYFLAKES_UNUSED_IMPORT_RE.match(line)
        if import_match is not None:
            if category not in ("all", "imports"):
                continue
            filepath = import_match.group("path")
            if filepath.endswith("__init__.py"):
                continue
            entries.append(
                {
                    "file": filepath,
                    "line": int(import_match.group("line")),
                    "col": int(import_match.group("col") or 0),
                    "name": import_match.group("name"),
                    "category": "imports",
                }
            )
            continue

        var_match = _PYFLAKES_UNUSED_VARIABLE_RE.match(line)
        if var_match is not None and category in ("all", "vars"):
            entries.append(
                {
                    "file": var_match.group("path"),
                    "line": int(var_match.group("line")),
                    "col": int(var_match.group("col") or 0),
                    "name": var_match.group("name"),
                    "category": "vars",
                }
            )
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

def detect_unused_result(
    path: Path, category: str = "all"
) -> tuple[list[dict], int, str | None]:
    """Detect unused symbols, reporting why when no linter could answer.

    Returns ``(entries, total_files, reason)``. ``reason`` is ``None`` whenever
    *either* linter actually ran -- including when it ran and found nothing,
    because a genuine clean result is not a failure.
    """
    total_files = len(find_py_files(path))

    entries = _try_ruff(path, category)
    if entries is None:
        entries = _try_pyflakes(path, category)
    if entries is None:
        return (
            [],
            total_files,
            "neither ruff nor pyflakes could run, so unused symbols were never "
            "checked (install ruff or pyflakes)",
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
    tree.
    """
    if importlib.util.find_spec("pyflakes") is None:
        return None
    if tool_execution_refusal(PYFLAKES_CAPABILITIES) is not None:
        return None
    try:
        result = subprocess.run(
            [*python_module_launcher("pyflakes"), str(path)],
            capture_output=True,
            text=True,
            cwd=get_project_root(),
            timeout=60,
            env=build_child_env(),
        )  # nosec B603
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode not in (0, 1):
        return None

    stdout = result.stdout or ""
    stderr = result.stderr or ""
    launch_failed = any(
        marker in stderr
        for marker in (
            "No module named pyflakes",
            "ModuleNotFoundError",
            "ImportError",
            "Traceback (most recent call last)",
        )
    )
    if launch_failed:
        return None
    output = stdout + stderr
    if result.returncode == 1 and not output.strip():
        return None
    return _parse_pyflakes_lines(output.splitlines(), category=category)
