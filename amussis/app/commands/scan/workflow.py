"""Shared scan workflow phases used by the scan command facade."""

from __future__ import annotations

import argparse
import copy
import math
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.lang import resolve_lang, resolve_lang_settings
from amussis.app.commands.helpers.runtime_options import resolve_lang_runtime_options
from amussis.app.commands.helpers.state import refuse_target_outside_state_root
from amussis.app.commands.scan.coverage import (
    coerce_int as _coerce_int,
    seed_runtime_coverage_warnings as _seed_runtime_coverage_warnings,
)
from amussis.app.commands.scan.helpers import (
    audit_excluded_dirs,
    collect_codebase_metrics,
    effective_include_slow,
    resolve_scan_profile,
    warn_explicit_lang_with_no_files,
)
from amussis.app.commands.scan.state_carry import _ISSUE_STATE_KEYS
from amussis.app.commands.scan.wontfix import (
    augment_with_stale_wontfix_issues as _augment_stale_wontfix_impl,
)
from amussis.app.commands.scan.workflow_reporting import (
    ScanMergeResult,
    ScanNoiseSnapshot,
    ScanRuntime,
    ScanStateContractError,
    ScanTargetUnscannableError,
    _ensure_state_lang_capabilities,
    _reset_subjective_assessments_for_scan_reset,
    _scan_review_cache,
    _state_subjective_assessments,
    merge_scan_results,
    persist_reminder_history,
    print_scope_narrowing_disclosure,
    resolve_noise_snapshot,
)
from amussis.base.config import ConfigView
from amussis.base.exception_sets import CommandError
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import disable_file_cache, enable_file_cache, get_exclusions
from amussis.base.output.terminal import colorize, safe_display
from amussis.app.commands.scan.changed_since import (
    ChangedSinceDiscoveryError,
    NoChangedFilesError,
    deleted_files_match_available_language,
    filter_issues_to_scoped_files,
    filter_supported_changed_files,
    is_deleted_only_scope,
    resolve_changed_since_files,
)
from amussis.base.runtime_state import current_runtime_context
from amussis.base.tool_execution_policy import apply_operator_tool_consent
from amussis.engine.detectors.coverage_reports import CoverageReportError, load_coverage_report
from amussis.engine.scan import PlanScanOptions, generate_issues as generate_plan_issues
from amussis.languages.framework import (
    LangRunOverrides,
    available_langs,
    disable_parse_cache,
    enable_parse_cache,
    make_lang_run,
    reset_script_import_caches,
)
from amussis.state_io import StateModel, ensure_state_defaults

_WONTFIX_DECAY_SCANS_DEFAULT = 20

_SCAN_TIMEOUT_ENV = "AMUSSIS_SCAN_TIMEOUT_SECONDS"


def _apply_scan_timeout_deadline(args: argparse.Namespace) -> None:
    """Set the cumulative scan child-process deadline from the operator env.

    A by-language sweep shares one budget across its children instead
    of refreshing it per language; a fresh top-level scan resets it
    from the env (or clears a stale deadline when the env is absent),
    so successive scans in one process never inherit an expired
    budget. Absent env leaves the scan unbounded by deadline
    (per-tool timeouts still apply); an invalid value refuses the scan.

    The deadline bounds **child processes** (external tools and child
    language scans) only. A pure-Python detector phase is not
    preemptible: it runs in a worker thread that cannot be killed, so a
    hung in-process loop is not interrupted by this budget.
    """
    ambient = current_runtime_context()
    if ambient.child_process_deadline is not None and getattr(
        args, "_by_language_child", False
    ):
        return
    raw = os.environ.get(_SCAN_TIMEOUT_ENV)
    if raw is None:
        ambient.child_process_deadline = None
        return
    try:
        timeout = float(raw)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("scan timeout must be finite and positive")
    except ValueError:
        raise ScanStateContractError(
            f"{_SCAN_TIMEOUT_ENV} must be a positive number of seconds"
        ) from None
    ambient.child_process_deadline = time.monotonic() + timeout


_MISSING_CONSENT = object()


def _apply_untrusted_project_consent(args: argparse.Namespace) -> None:
    """Establish the operator tool-execution consent for this scan.

    Mirrors :func:`_apply_scan_timeout_deadline`: a by-language child
    keeps the top-level scan's established decision, a fresh top-level
    scan re-establishes it from the operator's CLI flags and
    environment only. Repository configuration is never consulted, so
    a scanned tree cannot grant itself execution capabilities; an
    invalid operator value refuses the scan.
    """
    ambient = current_runtime_context()
    if ambient.untrusted_project is not None and getattr(
        args, "_by_language_child", False
    ):
        return
    untrusted_flag = getattr(args, "untrusted_project", _MISSING_CONSENT)
    allowed_values = getattr(args, "allow_tool_execution", _MISSING_CONSENT)
    # Never let a flagless synthetic namespace revoke an established
    # decision mid-scan; only namespaces carrying the attributes (the
    # real parser always sets them) may re-establish for a fresh scan.
    if (
        untrusted_flag is _MISSING_CONSENT
        and allowed_values is _MISSING_CONSENT
        and ambient.untrusted_project is not None
    ):
        return
    try:
        apply_operator_tool_consent(
            ambient,
            untrusted_flag=cast(
                "bool | None",
                None if untrusted_flag is _MISSING_CONSENT else untrusted_flag,
            ),
            allowed_values=cast(
                "Iterable[str] | str | None",
                None if allowed_values is _MISSING_CONSENT else allowed_values,
            ),
        )
    except ValueError as exc:
        raise ScanStateContractError(str(exc)) from exc


def _scan_state_baseline(state: Any) -> dict[str, Any]:
    """Snapshot the non-issue part of the state a scan started from."""
    return copy.deepcopy(
        {key: value for key, value in state.items() if key not in _ISSUE_STATE_KEYS}
    )

def _configure_lang_runtime(
    args: argparse.Namespace,
    config: ConfigView,
    state: StateModel,
    lang: LangRun | None,
    *,
    review_cache: dict[str, object],
) -> LangRun | None:
    """Populate runtime context and threshold overrides for a selected language."""
    if not lang:
        return None

    lang_options = resolve_lang_runtime_options(args, lang)
    lang_settings = resolve_lang_settings(config, lang)
    runtime_lang = make_lang_run(
        lang,
        overrides=LangRunOverrides(
            review_cache=review_cache,
            review_max_age_days=config.review_max_age_days,
            subjective_assessments=_state_subjective_assessments(state),
            runtime_settings=lang_settings,
            runtime_options=lang_options,
            large_threshold_override=config.large_files_threshold,
            props_threshold_override=config.props_threshold,
            test_roots=config.test_roots,
        ),
    )

    lang_capabilities = _ensure_state_lang_capabilities(state)
    lang_capabilities[runtime_lang.name] = {
        "fixers": sorted(runtime_lang.fixers.keys()),
        "typecheck_cmd": runtime_lang.typecheck_cmd,
    }
    return runtime_lang

def _refuse_when_target_has_no_source_files(
    lang_config: Any,
    path: Path,
    *,
    deleted_since_ref: str | None = None,
) -> None:
    """Refuse a target the chosen language's finder cannot see any file in.

    A marker is evidence of intent, not proof of content.  A lone
    ``pyproject.toml`` names python, the finder then returns nothing, and the
    scan used to run over zero files and report **100.0/100** from the twenty
    subjective placeholders alone -- announcing that the target was reached on
    the strength of code nobody read.  That is the failure this refusal exists
    to prevent; it was reachable while the only gate asked whether a
    *language* could be named.

    ``detect_present_languages`` already applies the right predicate
    (``count > 0``), so ``--by-language`` refused this target while plain
    ``scan`` called it perfect.  Same predicate here, so the entry points
    agree.

    A language without a ``file_finder`` is not refused: emptiness cannot be
    proved, and refusing on an unproved fact is its own dishonesty.
    """
    finder = getattr(lang_config, "file_finder", None)
    if finder is None:
        return
    try:
        found = finder(path)
    except (OSError, ValueError, RuntimeError, AttributeError):
        return
    if found:
        return
    lang_name = getattr(lang_config, "name", "the selected language")
    if deleted_since_ref is not None:
        raise ScanTargetUnscannableError(
            f"No {lang_name} source files remain under {path} after deletions "
            f"since {safe_display(deleted_since_ref)}.\n"
            "Deleted-file findings are reconciled; there is no source left to scan.\n"
            "Refusing rather than reporting a score for code that was not read."
        )
    raise ScanTargetUnscannableError(
        f"No {lang_name} source files under {path}, so there is nothing to scan.\n"
        f"The language was selected from the target's marker files, but no file\n"
        f"matched it -- check --path, or the configured exclusions.\n"
        f"Refusing rather than reporting a score for code that was not read."
    )

def prepare_scan_runtime(args: argparse.Namespace) -> ScanRuntime:
    """Resolve state/config/language and apply scan-time runtime settings."""
    path = Path(args.path)
    if not path.is_dir():
        raise ScanStateContractError(
            f"scan --path must point to an existing directory: {path}"
        )
    refuse_target_outside_state_root(args, path, command="scan")
    project_root = get_project_root()
    changed_since_ref, changed_files = resolve_changed_since_files(
        args, project_root, path
    )
    if changed_since_ref is not None and not changed_files:
        raise NoChangedFilesError(changed_since_ref)
    _apply_scan_timeout_deadline(args)
    _apply_untrusted_project_consent(args)
    runtime = command_runtime(args)
    state_file = runtime.state_path
    state = runtime.state if isinstance(runtime.state, dict) else {}
    state_baseline = _scan_state_baseline(state)
    ensure_state_defaults(state)
    reset_script_import_caches(str(path))
    config = runtime.config if isinstance(runtime.config, dict) else {}
    lang_config = resolve_lang(args)
    scoped_files: frozenset[str] | None = None
    deleted_since_ref: str | None = None
    if changed_since_ref is not None and changed_files is not None:
        if lang_config is not None:
            try:
                scoped_files = filter_supported_changed_files(
                    lang_config, path, changed_files, project_root=project_root
                )
            except ChangedSinceDiscoveryError as exc:
                raise CommandError(str(exc)) from exc
            if not scoped_files:
                raise NoChangedFilesError(changed_since_ref)
            if is_deleted_only_scope(scoped_files, project_root):
                deleted_since_ref = changed_since_ref
        elif deleted_files_match_available_language(changed_files, project_root):
            deleted_since_ref = changed_since_ref
        elif is_deleted_only_scope(changed_files, project_root):
            raise NoChangedFilesError(changed_since_ref)
    if lang_config is None:
        if deleted_since_ref is not None:
            raise ScanTargetUnscannableError(
                f"No supported source files remain under {path} after deletions "
                f"since {safe_display(deleted_since_ref)}.\n"
                "Deleted-file findings are reconciled; there is no source left to scan.\n"
                "Refusing rather than reporting a score for code that was not read."
            )
        raise ScanTargetUnscannableError(
            f"Could not detect a language under {path}: no source files of any "
            "supported language were found.\n"
            "Pass --lang "
            f"(amussis scan --lang <name> --path {path}), or run from the "
            "project root.\n"
            f"Available: {', '.join(available_langs())}"
        )
    _refuse_when_target_has_no_source_files(
        lang_config, path, deleted_since_ref=deleted_since_ref
    )
    reset_subjective_count = 0
    if getattr(args, "reset_subjective", False):
        reset_subjective_count = _reset_subjective_assessments_for_scan_reset(
            state,
            lang_name=getattr(lang_config, "name", None),
        )

    include_slow = not getattr(args, "skip_slow", False)
    profile = resolve_scan_profile(getattr(args, "profile", None), lang_config)
    include_slow_effective = effective_include_slow(include_slow, profile)

    scan_review_cache, detector_cache_fingerprint = _scan_review_cache(
        state, state_file
    )
    coverage_report_arg = getattr(args, "coverage_report", None)
    coverage_metrics = None
    if coverage_report_arg:
        try:
            coverage_metrics = load_coverage_report(coverage_report_arg, get_project_root())
        except CoverageReportError as exc:
            raise ScanStateContractError(f"Invalid --coverage-report: {exc}") from exc

    lang = _configure_lang_runtime(
        args,
        runtime.settings,
        state,
        lang_config,
        review_cache=scan_review_cache,
    )
    if lang is not None and coverage_metrics is not None:
        lang.runtime_cache["coverage_report_metrics"] = coverage_metrics
    coverage_warnings = _seed_runtime_coverage_warnings(lang)
    zone_overrides_raw = config.get("zone_overrides")
    zone_overrides = zone_overrides_raw if isinstance(zone_overrides_raw, dict) else None

    return ScanRuntime(
        args=args,
        state_path=state_file,
        state=state,
        path=path,
        config=config,
        settings=runtime.settings,
        lang=lang,
        lang_label=f" ({lang.name})" if lang else "",
        profile=profile,
        effective_include_slow=include_slow_effective,
        zone_overrides=zone_overrides,
        reset_subjective_count=reset_subjective_count,
        coverage_warnings=coverage_warnings,
        force_rescan=bool(getattr(args, "force_rescan", False)),
        state_baseline=state_baseline,
        detector_cache_fingerprint=detector_cache_fingerprint,
        changed_since_ref=changed_since_ref,
        scoped_files=scoped_files,
    )

def _augment_with_stale_exclusion_issues(
    issues: list[dict[str, Any]],
    runtime: ScanRuntime,
    *,
    scanned_files: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Append stale exclude issues when excluded dirs are unreferenced."""
    extra_exclusions = get_exclusions()
    if not (extra_exclusions and runtime.lang and runtime.lang.file_finder):
        return issues

    if scanned_files is None:
        scanned_files = runtime.lang.file_finder(runtime.path)
    stale = audit_excluded_dirs(
        extra_exclusions, scanned_files, get_project_root()
    )
    if not stale:
        return issues

    augmented = list(issues)
    augmented.extend(stale)
    for stale_issue in stale:
        print(colorize(f"  ℹ {safe_display(stale_issue['summary'], limit=0)}", "dim"))
    return augmented

def _resolve_scanned_files(runtime: ScanRuntime) -> list[str]:
    """Resolve scan file list once for post-generation lifecycle steps."""
    if not runtime.lang:
        return []
    zone_map = getattr(runtime.lang, "zone_map", None)
    if zone_map is not None and hasattr(zone_map, "all_files"):
        files = zone_map.all_files()
        if isinstance(files, list):
            return files
    file_finder = getattr(runtime.lang, "file_finder", None)
    if not file_finder:
        return []
    return file_finder(runtime.path)

def _augment_with_stale_wontfix_issues(
    issues: list[dict[str, Any]],
    runtime: ScanRuntime,
    *,
    decay_scans: int,
) -> tuple[list[dict[str, Any]], int]:
    """Append re-triage issues for stale/worsening wontfix debt."""
    return _augment_stale_wontfix_impl(
        issues,
        state=runtime.state,
        scan_path=runtime.path,
        project_root=get_project_root(),
        decay_scans=decay_scans,
    )

def run_scan_generation(
    runtime: ScanRuntime,
) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, Any] | None]:
    """Run detector pipeline and return issues, potentials, and codebase metrics."""
    if is_deleted_only_scope(runtime.scoped_files, get_project_root()):
        # A pure-deletion re-scan proves no code was read: emit no detector
        # evidence and fabricate no full-scan metrics. The merge still resolves
        # vanished-file findings via tree probes.
        return [], {}, None
    enable_file_cache()
    enable_parse_cache(root=runtime.path)
    try:
        runtime_cache = getattr(runtime.lang, "runtime_cache", None)
        coverage_metrics = (
            runtime_cache.get("coverage_report_metrics")
            if isinstance(runtime_cache, dict)
            else None
        )
        issues, potentials = generate_plan_issues(
            runtime.path,
            lang=runtime.lang,
            options=PlanScanOptions(
                include_slow=runtime.effective_include_slow,
                zone_overrides=runtime.zone_overrides,
                profile=runtime.profile,
                coverage_metrics=coverage_metrics,
            ),
        )
        scanned_files = _resolve_scanned_files(runtime)
        # Generation always sees the full corpus, so its file/LOC counts are
        # complete denominators even for a partial result update.
        codebase_metrics = collect_codebase_metrics(
            runtime.lang, runtime.path, files=scanned_files,
        )
        warn_explicit_lang_with_no_files(
            runtime.args, runtime.lang, runtime.path, codebase_metrics
        )
        if runtime.scoped_files is None:
            issues = _augment_with_stale_exclusion_issues(
                issues, runtime, scanned_files=scanned_files,
            )
        decay_scans = _coerce_int(
            runtime.config.get("wontfix_decay_scans"),
            default=_WONTFIX_DECAY_SCANS_DEFAULT,
        )
        issues, monitored_wontfix = _augment_with_stale_wontfix_issues(
            issues,
            runtime,
            decay_scans=max(decay_scans, 0),
        )
        if runtime.scoped_files is not None:
            issues = filter_issues_to_scoped_files(issues, runtime.scoped_files)
        potentials["stale_wontfix"] = monitored_wontfix
        return issues, potentials, codebase_metrics
    finally:
        disable_parse_cache()
        disable_file_cache()

__all__ = [
    "ScanStateContractError",
    "ScanMergeResult",
    "ScanNoiseSnapshot",
    "ScanRuntime",
    "merge_scan_results",
    "print_scope_narrowing_disclosure",
    "persist_reminder_history",
    "prepare_scan_runtime",
    "resolve_noise_snapshot",
    "run_scan_generation",
]
