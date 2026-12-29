"""TypeScript/React code smell detection orchestration."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.languages._framework.base.pattern_smells import (
    SEVERITY_ORDER,
    build_sorted_entries,
)
from .detector_flow import (
    _detect_async_no_await,
    _detect_empty_if_chains,
    _detect_error_no_throw,
    _detect_high_cyclomatic_complexity,
    _detect_monster_functions,
    _detect_nested_closures,
    _detect_stub_functions,
)
from .detector_safety import (
    _detect_catch_return_default,
    _detect_dead_useeffects,
    _detect_swallowed_errors,
    _detect_switch_no_default,
    _detect_window_globals,
)
from .helpers import (
    _FileContext,
    _build_ts_line_state,
    _ts_match_is_in_string,
)
from .assets import (
    detect_non_ts_asset_smells,
)
from .catalog import TS_SMELL_CHECKS
from amussis.languages.typescript.detectors.io import (
    list_typescript_sources,
    resolve_typescript_source,
)

logger = logging.getLogger(__name__)

_URL_CONST_ASSIGN_RE = re.compile(
    r"^(?:export\s+)?(?:const|let|var)\s+[A-Z_][A-Z0-9_]*\s*="
)

_MULTI_LINE_DETECTORS = (
    _detect_async_no_await,
    _detect_catch_return_default,
    _detect_dead_useeffects,
    _detect_empty_if_chains,
    _detect_error_no_throw,
    _detect_high_cyclomatic_complexity,
    _detect_monster_functions,
    _detect_nested_closures,
    _detect_stub_functions,
    _detect_swallowed_errors,
    _detect_switch_no_default,
    _detect_window_globals,
)


def _read_candidate(filepath: str) -> tuple[str, list[str]] | None:
    try:
        content = resolve_typescript_source(filepath).read_text()
        return content, content.splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(logger, f"read TypeScript smell candidate {filepath}", exc)
        return None


def _is_smell_line_match(
    line: str,
    compiled: re.Pattern[str],
    *,
    is_hardcoded_url: bool,
) -> bool:
    m = compiled.search(line)
    if not m:
        return False
    if _ts_match_is_in_string(line, m.start()):
        return False
    if is_hardcoded_url and _URL_CONST_ASSIGN_RE.match(line.strip()):
        return False
    return True


def _collect_single_line_smells(
    filepath: str,
    lines: list[str],
    line_state: dict[int, str],
    checks: list[dict],
    smell_counts: dict[str, list[dict]],
) -> None:
    for check in checks:
        pattern = check["pattern"]
        if pattern is None:
            continue
        compiled = re.compile(pattern)
        check_id = check["id"]
        is_hardcoded_url = check_id == "hardcoded_url"
        for i, line in enumerate(lines):
            if i in line_state:
                continue
            if not _is_smell_line_match(
                line, compiled, is_hardcoded_url=is_hardcoded_url
            ):
                continue
            smell_counts[check_id].append(
                {
                    "file": filepath,
                    "line": i + 1,
                    "content": line.strip()[:100],
                }
            )


def detect_smells(path: Path) -> tuple[list[dict], int]:
    """Detect TypeScript/React smell patterns across project sources."""
    checks = TS_SMELL_CHECKS
    smell_counts: dict[str, list[dict]] = {s["id"]: [] for s in checks}
    files = list_typescript_sources(path)

    for filepath in files:
        candidate = _read_candidate(filepath)
        if candidate is None:
            continue
        content, lines = candidate
        line_state = _build_ts_line_state(lines)
        ctx = _FileContext(filepath, content, lines, line_state)
        _collect_single_line_smells(
            filepath, lines, line_state, checks, smell_counts
        )
        for detector in _MULTI_LINE_DETECTORS:
            detector(ctx, smell_counts)

    non_ts_files = detect_non_ts_asset_smells(path, smell_counts)

    entries = build_sorted_entries(checks, smell_counts, SEVERITY_ORDER)
    return entries, len(files) + non_ts_files


__all__ = ["TS_SMELL_CHECKS", "detect_smells"]
