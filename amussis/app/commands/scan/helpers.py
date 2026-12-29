"""Shared helpers for scan command orchestration."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from amussis import state as state_mod
from amussis.base.discovery.file_paths import count_lines, resolve_scan_file
from amussis.base.git_context import git_ignored_paths
from amussis.base.discovery.source import (
    DEFAULT_EXCLUSIONS,
    read_file_text,
)
from amussis.base.output.terminal import colorize
from amussis.languages import framework as lang_api

logger = logging.getLogger(__name__)


class _ScanLang(Protocol):
    """The language surface scan helpers read.

    Both ``LangConfig`` (resolve_scan_profile) and ``LangRun`` (collect /
    warn) forward to the config, so the helpers annotate the narrow
    protocol instead of naming only the config type.
    """

    name: str
    file_finder: Callable[[Path], list[str]] | None
    default_scan_profile: str


def _candidate_exclusion_dirs(
    exclusions: tuple[str, ...], project_root: Path
) -> list[str]:
    candidates = [
        ex_dir
        for ex_dir in exclusions
        if ex_dir not in DEFAULT_EXCLUSIONS and (project_root / ex_dir).is_dir()
    ]
    ignored = git_ignored_paths(candidates, str(project_root))
    return [ex_dir for ex_dir in candidates if ex_dir not in ignored]


def _unreferenced_dirs(
    candidate_dirs: list[str],
    scanned_files: list[str],
    project_root: Path,
) -> set[str]:
    unresolved = set(candidate_dirs)
    for filepath in scanned_files:
        if not unresolved:
            break
        abs_path = (
            filepath if Path(filepath).is_absolute() else str(project_root / filepath)
        )
        content = read_file_text(abs_path)
        if content is None:
            logger.debug(
                "Skipping unreadable file %s while auditing exclusions", filepath
            )
            continue

        matched = {ex_dir for ex_dir in unresolved if ex_dir in content}
        if matched:
            unresolved.difference_update(matched)
    return unresolved


def _stale_exclude_issue(ex_dir: str) -> dict:
    return state_mod.make_issue(
        "stale_exclude",
        ex_dir,
        ex_dir,
        tier=4,
        confidence="low",
        summary=(
            f"Excluded directory '{ex_dir}' has 0 references from scanned code — "
            "may be stale"
        ),
        detail={"directory": ex_dir, "references": 0},
    )


def audit_excluded_dirs(
    exclusions: tuple[str, ...],
    scanned_files: list[str],
    project_root: Path,
) -> list[dict]:
    """Check if any --exclude directory has zero references from scanned code.

    Returns issues for directories that appear stale (no file references them).
    """
    if not exclusions:
        return []

    root = Path(project_root)
    candidate_dirs = _candidate_exclusion_dirs(exclusions, root)
    if not candidate_dirs:
        return []

    unresolved = _unreferenced_dirs(candidate_dirs, scanned_files, root)
    return [
        _stale_exclude_issue(ex_dir)
        for ex_dir in candidate_dirs
        if ex_dir in unresolved
    ]


def collect_codebase_metrics(
    lang: _ScanLang | None,
    path: Path,
    *,
    files: list[str] | None = None,
) -> dict[str, int] | None:
    """Collect LOC/file/directory counts for the configured language."""
    if not lang:
        return None
    if files is None and not lang.file_finder:
        return None
    scan_root = Path(path)
    files = _resolve_scan_files(lang, scan_root, files=files)
    total_loc = 0
    dirs = set()
    for filepath in files:
        try:
            abs_path = resolve_scan_file(filepath, scan_root=scan_root)
            content = read_file_text(str(abs_path))
            if content is not None:
                total_loc += len(content.splitlines())
            else:
                total_loc += count_lines(abs_path)
            dirs.add(str(Path(filepath).parent))
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug(
                "Skipping unreadable file %s while collecting scan metrics: %s",
                filepath,
                exc,
            )
    return {
        "total_files": len(files),
        "total_loc": total_loc,
        "total_directories": len(dirs),
    }


def _resolve_scan_files(
    lang: _ScanLang, path: Path, *, files: list[str] | None = None
) -> list[str]:
    """Return discovered source files, preferring an explicit precomputed list."""
    if files is not None:
        return files
    file_finder = lang.file_finder
    if file_finder is None:
        return []
    return file_finder(path)


def resolve_scan_profile(profile: str | None, lang: _ScanLang | None) -> str:
    """Resolve effective scan profile from CLI and language defaults."""
    if profile in {"objective", "full", "ci"}:
        return profile
    default_profile = getattr(lang, "default_scan_profile", "full") if lang else "full"
    if default_profile in {"objective", "full", "ci"}:
        return default_profile
    return "full"


def effective_include_slow(include_slow: bool, profile: str) -> bool:
    """Determine whether slow phases should run for this profile."""
    return include_slow and profile != "ci"


def _format_hidden_by_detector(hidden_by_detector: dict[str, int]) -> str:
    """Format hidden issues counts for terminal output."""
    return ", ".join(f"{det}: +{count}" for det, count in hidden_by_detector.items())


def _print_coverage_warning(entry: object) -> None:
    if not isinstance(entry, dict):
        return
    summary = str(entry.get("summary", "")).strip()
    impact = str(entry.get("impact", "")).strip()
    remediation = str(entry.get("remediation", "")).strip()
    detector = str(entry.get("detector", "")).strip() or "detector"
    headline = summary or f"Coverage reduced for `{detector}`."
    print(colorize(f"  * Coverage preflight: {headline}", "yellow"))
    if impact:
        print(colorize(f"    Repercussion: {impact}", "dim"))
    if remediation:
        print(colorize(f"    Fix: {remediation}", "dim"))


def _show_coverage_preflight(runtime) -> None:
    """Print preflight warnings when scan coverage confidence is reduced."""
    warnings = getattr(runtime, "coverage_warnings", []) or []
    if not isinstance(warnings, list) or not warnings:
        return
    for entry in warnings:
        _print_coverage_warning(entry)


def _missing_lang_suggestion(root: Path, lang_name: str) -> str:
    suggestion = " Omit `--lang` to auto-detect."
    try:
        detected = lang_api.auto_detect_lang(root)
    except ValueError as exc:
        logger.debug(
            "Auto-detect failed while warning for explicit lang on %s: %s", root, exc
        )
    else:
        if detected and detected != lang_name:
            suggestion = (
                f" Detected `{detected}` for this path — use `--lang {detected}` "
                "or omit `--lang`."
            )
    return suggestion


def warn_explicit_lang_with_no_files(
    args: argparse.Namespace,
    lang: _ScanLang | None,
    path: Path,
    metrics: dict[str, int] | None,
) -> None:
    """Warn when user explicitly selected a language but scan found zero files."""
    explicit_lang = getattr(args, "lang", None)
    if not explicit_lang or not lang or not metrics:
        return
    if metrics.get("total_files", 0) > 0:
        return

    root = path if path.is_dir() else path.parent
    suggestion = _missing_lang_suggestion(root, lang.name)
    print(
        colorize(
            f"  ⚠ No {lang.name} source files found under `{path}`.{suggestion}",
            "yellow",
        )
    )


__all__ = [
    "audit_excluded_dirs",
    "collect_codebase_metrics",
    "effective_include_slow",
    "_format_hidden_by_detector",
    "resolve_scan_profile",
    "warn_explicit_lang_with_no_files",
]
