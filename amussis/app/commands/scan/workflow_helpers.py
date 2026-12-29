"""Private helpers for scan runtime preparation in ``workflow``."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.app.commands.helpers.state import refuse_target_outside_state_root
from amussis.app.commands.scan.changed_since import (
    ChangedSinceDiscoveryError,
    NoChangedFilesError,
    deleted_files_match_available_language,
    filter_supported_changed_files,
    is_deleted_only_scope,
    resolve_changed_since_files,
)
from amussis.app.commands.scan.helpers import (
    effective_include_slow,
    resolve_scan_profile,
)
from amussis.app.commands.scan.workflow_reporting import (
    ScanStateContractError,
    ScanTargetUnscannableError,
    _reset_subjective_assessments_for_scan_reset,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import safe_display
from amussis.engine.detectors.coverage_reports import (
    CoverageReportError,
    load_coverage_report,
)
from amussis.languages.framework import available_langs

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun


def _resolve_scan_path(args: argparse.Namespace) -> Path:
    path = Path(args.path)
    if not path.is_dir():
        raise ScanStateContractError(
            f"scan --path must point to an existing directory: {path}"
        )
    refuse_target_outside_state_root(args, path, command="scan")
    return path


def _resolve_changed_inputs(
    args: argparse.Namespace,
    project_root: Path,
    path: Path,
) -> tuple[str | None, frozenset[str] | None]:
    changed_since_ref, changed_files = resolve_changed_since_files(
        args, project_root, path
    )
    if changed_since_ref is not None and not changed_files:
        raise NoChangedFilesError(changed_since_ref)
    return changed_since_ref, changed_files


def _scoped_changed_files(
    lang_config: Any,
    path: Path,
    changed_files: frozenset[str],
    project_root: Path,
    changed_since_ref: str,
) -> tuple[frozenset[str] | None, str | None]:
    try:
        scoped_files = filter_supported_changed_files(
            lang_config, path, changed_files, project_root=project_root
        )
    except ChangedSinceDiscoveryError as exc:
        raise CommandError(str(exc)) from exc
    if not scoped_files:
        raise NoChangedFilesError(changed_since_ref)
    deleted_since_ref = (
        changed_since_ref
        if is_deleted_only_scope(scoped_files, project_root)
        else None
    )
    return scoped_files, deleted_since_ref


def _changed_scope_without_lang(
    changed_files: frozenset[str],
    project_root: Path,
    changed_since_ref: str,
) -> str | None:
    if deleted_files_match_available_language(changed_files, project_root):
        return changed_since_ref
    if is_deleted_only_scope(changed_files, project_root):
        raise NoChangedFilesError(changed_since_ref)
    return None


def _resolve_changed_scope(
    *,
    changed_since_ref: str | None,
    changed_files: frozenset[str] | None,
    lang_config: Any,
    path: Path,
    project_root: Path,
) -> tuple[frozenset[str] | None, str | None]:
    if changed_since_ref is None or changed_files is None:
        return None, None
    if lang_config is not None:
        return _scoped_changed_files(
            lang_config,
            path,
            changed_files,
            project_root,
            changed_since_ref,
        )
    return None, _changed_scope_without_lang(
        changed_files, project_root, changed_since_ref
    )


def _missing_language_error(
    path: Path,
    deleted_since_ref: str | None,
) -> BaseException:
    if deleted_since_ref is not None:
        return ScanTargetUnscannableError(
            f"No supported source files remain under {path} after deletions "
            f"since {safe_display(deleted_since_ref)}.\n"
            "Deleted-file findings are reconciled; there is no source left to scan.\n"
            "Refusing rather than reporting a score for code that was not read."
        )
    return ScanTargetUnscannableError(
        f"Could not detect a language under {path}: no source files of any "
        "supported language were found.\n"
        "Pass --lang "
        f"(amussis scan --lang <name> --path {path}), or run from the "
        "project root.\n"
        f"Available: {', '.join(available_langs())}"
    )


def _reset_subjective_count(
    args: argparse.Namespace,
    state: dict[str, Any],
    lang_config: Any,
) -> int:
    if not getattr(args, "reset_subjective", False):
        return 0
    return _reset_subjective_assessments_for_scan_reset(
        state, lang_name=getattr(lang_config, "name", None)
    )


def _resolve_scan_profile_settings(
    args: argparse.Namespace,
    lang_config: Any,
) -> tuple[Any, bool]:
    include_slow = not getattr(args, "skip_slow", False)
    profile = resolve_scan_profile(getattr(args, "profile", None), lang_config)
    return profile, effective_include_slow(include_slow, profile)


def _load_coverage_metrics(args: argparse.Namespace) -> Any | None:
    coverage_report_arg = getattr(args, "coverage_report", None)
    if not coverage_report_arg:
        return None
    try:
        return load_coverage_report(coverage_report_arg, get_project_root())
    except CoverageReportError as exc:
        raise ScanStateContractError(
            f"Invalid --coverage-report: {exc}"
        ) from exc


def _attach_coverage_metrics(
    lang: LangRun | None, coverage_metrics: Any | None
) -> None:
    if lang is not None and coverage_metrics is not None:
        lang.runtime_cache["coverage_report_metrics"] = coverage_metrics


def _zone_overrides_from_config(config: dict[str, Any]) -> dict[str, Any] | None:
    zone_overrides_raw = config.get("zone_overrides")
    return zone_overrides_raw if isinstance(zone_overrides_raw, dict) else None
