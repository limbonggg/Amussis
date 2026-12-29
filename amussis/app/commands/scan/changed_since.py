"""Helpers for ``amussis scan --changed-since <git-ref>`` partial inner-loop scans."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import os
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import normalize_path_separators, safe_relpath
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import EXIT_USAGE, CommandError, UsageError
from amussis.base.git_context import (
    GitChangedFilesError,
    list_changed_files_since,
    validate_git_ref,
)
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.runtime_state import current_runtime_context, scoped_files_scope
from amussis.base.tool_execution_policy import (
    UNTRUSTED_PROJECT_ENV,
    parse_untrusted_project_env,
)
from amussis.languages.framework import available_langs, get_lang


class NoChangedFilesError(Exception):
    """Signal raised when 0 supported source files changed since ``--changed-since``."""

    def __init__(self, ref: str) -> None:
        super().__init__(f"No supported source files changed since {ref}")
        self.ref = ref


class ChangedSinceDiscoveryError(Exception):
    """Raised when language file discovery fails while filtering changed files."""


def validate_changed_since_arg(args: argparse.Namespace) -> str | None:
    """Validate ``args.changed_since`` if provided; raise ``UsageError`` (exit 2) if invalid."""
    raw = getattr(args, "changed_since", None)
    if raw is None:
        return None
    try:
        return validate_git_ref(raw)
    except ValueError as exc:
        raise UsageError(f"--changed-since: {exc}") from exc


def _is_untrusted_project(args: argparse.Namespace) -> bool:
    if bool(getattr(args, "untrusted_project", False)):
        return True
    if bool(current_runtime_context().untrusted_project):
        return True
    try:
        return parse_untrusted_project_env(os.environ.get(UNTRUSTED_PROJECT_ENV))
    except ValueError as exc:
        raise CommandError(str(exc), exit_code=EXIT_USAGE) from exc


def _resolve_scan_path(scan_path: Path, resolved_root: Path) -> Path:
    if scan_path.is_absolute():
        return scan_path.resolve()
    return (resolved_root / scan_path).resolve()


def _normalized_in_scan(rel_file: str, scan_prefix: str) -> str | None:
    normalized = normalize_path_separators(rel_file).removeprefix("./")
    if not normalized:
        return None
    if scan_prefix and not normalized.startswith(scan_prefix):
        return None
    return normalized


def _resolved_candidate(
    normalized: str, resolved_root: Path, resolved_scan: Path
) -> Path | None:
    try:
        candidate = (resolved_root / normalized).resolve()
    except OSError:
        return None
    if not candidate.is_relative_to(resolved_root):
        return None
    if not candidate.is_relative_to(resolved_scan):
        return None
    return candidate


def _kept_changed_paths(
    changed: Sequence[str],
    resolved_root: Path,
    resolved_scan: Path,
    scan_prefix: str,
) -> set[str]:
    kept: set[str] = set()
    for rel_file in changed:
        normalized = _normalized_in_scan(rel_file, scan_prefix)
        if normalized is None:
            continue
        candidate = _resolved_candidate(normalized, resolved_root, resolved_scan)
        if candidate is None:
            continue
        # Vanished in-scope tracked paths (deletions and rename sources) must
        # survive to drive disappearance resolution and deletion-only runtime.
        if candidate.is_file() or not candidate.exists():
            kept.add(normalized)
    return kept


def resolve_changed_since_files(
    args: argparse.Namespace,
    project_root: Path,
    scan_path: Path,
) -> tuple[str | None, frozenset[str] | None]:
    """Resolve ``--changed-since REF`` into ``(ref, project_relative_files)``.

    Returns ``(None, None)`` when ``--changed-since`` is omitted.
    Raises ``UsageError`` / ``CommandError(exit_code=2)`` on invalid refs or git failures.
    """
    ref = validate_changed_since_arg(args)
    if ref is None:
        return None, None
    untrusted_project = _is_untrusted_project(args)
    try:
        changed = list_changed_files_since(
            project_root, ref, untrusted_project=untrusted_project
        )
    except (ValueError, GitChangedFilesError) as exc:
        raise CommandError(
            f"--changed-since {ref!r} failed: {exc}",
            exit_code=EXIT_USAGE,
        ) from exc

    resolved_root = project_root.resolve()
    resolved_scan = _resolve_scan_path(scan_path, resolved_root)
    scan_rel = normalize_path_separators(safe_relpath(str(resolved_scan), resolved_root))
    scan_prefix = "" if scan_rel in ("", ".") else scan_rel.rstrip("/") + "/"
    kept = _kept_changed_paths(changed, resolved_root, resolved_scan, scan_prefix)
    return ref, frozenset(kept)


def _discover_supported_changed(
    lang_config: Any,
    scan_path: Path,
    changed_files: frozenset[str],
) -> set[str] | None:
    finder = getattr(lang_config, "file_finder", None)
    if finder is None:
        return None
    with scoped_files_scope(changed_files):
        try:
            discovered = finder(scan_path)
        except (OSError, ValueError, RuntimeError, AttributeError) as exc:
            language = getattr(lang_config, "name", "selected language")
            raise ChangedSinceDiscoveryError(
                f"File discovery failed while filtering {language} files for "
                f"--changed-since: {exc}"
            ) from exc
    return {
        normalize_path_separators(item).removeprefix("./")
        for item in discovered
        if isinstance(item, str) and item
    }


def _language_extensions(lang_config: Any) -> tuple[str, ...]:
    return tuple(
        ext
        for ext in (getattr(lang_config, "extensions", None) or ())
        if isinstance(ext, str) and ext
    )


def _supported_deleted_path(
    item: str,
    *,
    supported: set[str],
    extensions: tuple[str, ...],
    resolved_root: Path,
    resolved_scan: Path,
) -> str | None:
    normalized = normalize_path_separators(item).removeprefix("./")
    if not normalized:
        return None
    if normalized in supported:
        return None
    if not normalized.endswith(extensions):
        return None
    candidate = _resolved_candidate(normalized, resolved_root, resolved_scan)
    if candidate is None:
        return None
    if candidate.exists():
        return None
    return normalized


def filter_supported_changed_files(
    lang_config: Any,
    scan_path: Path,
    changed_files: frozenset[str],
    *,
    project_root: Path | None = None,
) -> frozenset[str]:
    """Return the supported subset of *changed_files* for *lang_config*.

    Live files are proven by the language's finder, preserving the old
    discovery-filtered contract. Tracked paths that vanished from the worktree
    are no longer discoverable, so they are retained when their extension
    belongs to *lang_config* and their resolved parent stays inside the scan
    path (deleted files and rename sources must reach disappearance handling).
    """
    if not changed_files:
        return frozenset()
    supported = _discover_supported_changed(lang_config, scan_path, changed_files)
    if supported is None:
        return changed_files
    extensions = _language_extensions(lang_config)
    if not extensions:
        return frozenset(supported)
    root = Path(project_root) if project_root is not None else get_project_root()
    resolved_root = root.resolve()
    resolved_scan = _resolve_scan_path(scan_path, resolved_root)
    for item in changed_files:
        normalized = _supported_deleted_path(
            item,
            supported=supported,
            extensions=extensions,
            resolved_root=resolved_root,
            resolved_scan=resolved_scan,
        )
        if normalized is not None:
            supported.add(normalized)
    return frozenset(supported)


def is_deleted_only_scope(
    scoped_files: frozenset[str] | None,
    project_root: Path,
) -> bool:
    """True when every scoped path is gone from the worktree (deletion-only)."""
    if not scoped_files:
        return False
    paths = [
        item.replace("\\", "/").removeprefix("./")
        for item in scoped_files
        if isinstance(item, str) and item
    ]
    if not paths:
        return False
    root = Path(project_root)
    return all(not (root / path).exists() for path in paths)


def _available_language_extensions() -> set[str]:
    extensions: set[str] = set()
    for lang_name in available_langs():
        try:
            raw = getattr(get_lang(lang_name), "extensions", None) or ()
        except (ValueError, TypeError, AttributeError):
            continue
        extensions.update(ext for ext in raw if isinstance(ext, str) and ext)
    return extensions


def deleted_files_match_available_language(
    changed_files: frozenset[str], project_root: Path
) -> bool:
    """True when vanished changed paths belong to any registered language."""
    if not is_deleted_only_scope(changed_files, project_root):
        return False
    suffixes = tuple(_available_language_extensions())
    return any(
        item.replace("\\", "/").removeprefix("./").endswith(suffixes)
        for item in changed_files
        if isinstance(item, str) and item
    )


def filter_issues_to_scoped_files(
    issues: Sequence[object],
    scoped_files: frozenset[str],
) -> list[dict[str, Any]]:
    """Keep only issues whose normalized ``file`` belongs to *scoped_files*."""
    filtered: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        raw_file = issue.get("file")
        if not isinstance(raw_file, str):
            continue
        normalized = normalize_path_separators(raw_file).removeprefix("./")
        if normalized in scoped_files:
            filtered.append(issue)
    return filtered


def print_no_changed_files_message(ref: str) -> None:
    """Print a clean notice when no supported source files changed since *ref*."""
    print(
        colorize(
            f"  * No supported source files changed since {safe_display(ref)}; nothing to scan.",
            "yellow",
        )
    )


def print_changed_since_disclosure(ref: str, files: frozenset[str]) -> None:
    """Disclose incremental result-update scope in scan output."""
    noun = "file" if len(files) == 1 else "files"
    print(
        colorize(
            f"  * Partial scan (--changed-since {safe_display(ref)}): "
            f"{len(files)} changed {noun}; incremental result update over the "
            "full project analyzed for complete evidence and denominators; "
            "only changed-file findings are upserted or resolved; "
            "unchanged findings preserved.",
            "yellow",
        )
    )


__all__ = [
    "ChangedSinceDiscoveryError",
    "NoChangedFilesError",
    "deleted_files_match_available_language",
    "filter_issues_to_scoped_files",
    "filter_supported_changed_files",
    "is_deleted_only_scope",
    "print_changed_since_disclosure",
    "print_no_changed_files_message",
    "resolve_changed_since_files",
    "validate_changed_since_arg",
]
