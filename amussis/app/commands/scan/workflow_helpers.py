"""Private helpers for scan runtime preparation in ``workflow``."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun


def _resolve_scan_path(
    args: argparse.Namespace, *, env: Mapping[str, Any]
) -> Path:
    path = Path(args.path)
    if not path.is_dir():
        raise env["ScanStateContractError"](
            f"scan --path must point to an existing directory: {path}"
        )
    env["refuse_target_outside_state_root"](args, path, command="scan")
    return path


def _resolve_changed_inputs(
    args: argparse.Namespace,
    project_root: Path,
    path: Path,
    *,
    env: Mapping[str, Any],
) -> tuple[str | None, Any]:
    changed_since_ref, changed_files = env["resolve_changed_since_files"](
        args, project_root, path
    )
    if changed_since_ref is not None and not changed_files:
        raise env["NoChangedFilesError"](changed_since_ref)
    return changed_since_ref, changed_files


def _scoped_changed_files(
    lang_config: Any,
    path: Path,
    changed_files: Any,
    project_root: Path,
    changed_since_ref: str,
    *,
    env: Mapping[str, Any],
) -> tuple[frozenset[str] | None, str | None]:
    discovery_error = env["ChangedSinceDiscoveryError"]
    try:
        scoped_files = env["filter_supported_changed_files"](
            lang_config, path, changed_files, project_root=project_root
        )
    except discovery_error as exc:
        raise env["CommandError"](str(exc)) from exc
    if not scoped_files:
        raise env["NoChangedFilesError"](changed_since_ref)
    deleted_since_ref = (
        changed_since_ref
        if env["is_deleted_only_scope"](scoped_files, project_root)
        else None
    )
    return scoped_files, deleted_since_ref


def _changed_scope_without_lang(
    changed_files: Any,
    project_root: Path,
    changed_since_ref: str,
    *,
    env: Mapping[str, Any],
) -> str | None:
    if env["deleted_files_match_available_language"](changed_files, project_root):
        return changed_since_ref
    if env["is_deleted_only_scope"](changed_files, project_root):
        raise env["NoChangedFilesError"](changed_since_ref)
    return None


def _resolve_changed_scope(
    *,
    changed_since_ref: str | None,
    changed_files: Any,
    lang_config: Any,
    path: Path,
    project_root: Path,
    env: Mapping[str, Any],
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
            env=env,
        )
    return None, _changed_scope_without_lang(
        changed_files, project_root, changed_since_ref, env=env
    )


def _missing_language_error(
    path: Path,
    deleted_since_ref: str | None,
    *,
    env: Mapping[str, Any],
) -> BaseException:
    error_type = env["ScanTargetUnscannableError"]
    safe_display = env["safe_display"]
    if deleted_since_ref is not None:
        return error_type(
            f"No supported source files remain under {path} after deletions "
            f"since {safe_display(deleted_since_ref)}.\n"
            "Deleted-file findings are reconciled; there is no source left to scan.\n"
            "Refusing rather than reporting a score for code that was not read."
        )
    return error_type(
        f"Could not detect a language under {path}: no source files of any "
        "supported language were found.\n"
        "Pass --lang "
        f"(amussis scan --lang <name> --path {path}), or run from the "
        "project root.\n"
        f"Available: {', '.join(env['available_langs']())}"
    )


def _reset_subjective_count(
    args: argparse.Namespace,
    state: dict[str, Any],
    lang_config: Any,
    *,
    env: Mapping[str, Any],
) -> int:
    if not getattr(args, "reset_subjective", False):
        return 0
    return env["_reset_subjective_assessments_for_scan_reset"](
        state, lang_name=getattr(lang_config, "name", None)
    )


def _resolve_scan_profile_settings(
    args: argparse.Namespace,
    lang_config: Any,
    *,
    env: Mapping[str, Any],
) -> tuple[Any, bool]:
    include_slow = not getattr(args, "skip_slow", False)
    profile = env["resolve_scan_profile"](getattr(args, "profile", None), lang_config)
    return profile, env["effective_include_slow"](include_slow, profile)


def _load_coverage_metrics(
    args: argparse.Namespace,
    *,
    env: Mapping[str, Any],
) -> Any | None:
    coverage_report_arg = getattr(args, "coverage_report", None)
    if not coverage_report_arg:
        return None
    coverage_error = env["CoverageReportError"]
    try:
        return env["load_coverage_report"](
            coverage_report_arg, env["get_project_root"]()
        )
    except coverage_error as exc:
        raise env["ScanStateContractError"](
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
