"""Shared scan workflow phases used by the scan command facade."""

from __future__ import annotations

import argparse
import copy
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.lang import resolve_lang, resolve_lang_settings
from amussis.app.commands.helpers.runtime_options import resolve_lang_runtime_options
from amussis.app.commands.helpers.state import refuse_target_outside_state_root
from amussis.app.commands.scan.coverage import (
    coerce_int as _coerce_int,
)
from amussis.app.commands.scan.coverage import (
    persist_scan_coverage as _persist_scan_coverage,
)
from amussis.app.commands.scan.coverage import (
    reduced_detector_ids as _reduced_detector_ids,
)
from amussis.app.commands.scan.coverage import (
    seed_runtime_coverage_warnings as _seed_runtime_coverage_warnings,
)
from amussis.app.commands.scan.helpers import (
    audit_excluded_dirs,
    collect_codebase_metrics,
    effective_include_slow,
    resolve_scan_profile,
    warn_explicit_lang_with_no_files,
)
from amussis.app.commands.scan.plan_reconcile import (
    load_scan_false_positive_skip_ids,
)
from amussis.app.commands.scan.plan_reconcile import (
    reconcile_plan_post_scan as _reconcile_plan_post_scan_impl,
)
from amussis.app.commands.scan.wontfix import (
    augment_with_stale_wontfix_issues as _augment_stale_wontfix_impl,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.config import save_config as _save_config
from amussis.base.config import target_strict_score_from_config
from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import (
    disable_file_cache,
    enable_file_cache,
    get_exclusions,
)
from amussis.base.exception_sets import EXIT_BLOCKED
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.subjective_dimensions import (
    resettable_default_dimensions,
)
from amussis.engine._state.filtering import path_scoped_issues
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.noise import (
    apply_issue_noise_budget,
    resolve_issue_noise_settings,
)
from amussis.engine._work_queue.issues import mark_stale_holistic
from amussis.engine.planning.scan import PlanScanOptions
from amussis.engine.planning.scan import generate_issues as generate_plan_issues
from amussis.languages.framework import (
    DetectorCoverageRecord,
    LangRunOverrides,
    available_langs,
    disable_parse_cache,
    enable_parse_cache,
    make_lang_run,
    reset_script_import_caches,
)
from amussis.state_io import (
    StateModel,
    ensure_state_defaults,
    mutate_state,
    save_state,
    utc_now,
)
from amussis.state_scoring import ScoreSnapshot, score_snapshot

_WONTFIX_DECAY_SCANS_DEFAULT = 20

# State keys the merge owns. Everything else in the document may be accumulated
# in memory by the scan before the merge (review cache, language capabilities,
# subjective reset) and has to be re-applied when the merge reloads from disk.
_ISSUE_STATE_KEYS = frozenset({"work_items", "issues"})


def _scan_state_baseline(state: Any) -> dict[str, Any]:
    """Snapshot the non-issue part of the state a scan started from."""
    return copy.deepcopy(
        {key: value for key, value in state.items() if key not in _ISSUE_STATE_KEYS}
    )


def _carry_scan_accumulated_state(
    runtime: ScanRuntime,
    fresh: StateModel,
) -> None:
    """Re-apply this invocation's in-memory changes onto the on-disk document.

    The merge reloads state under the lock so a concurrent writer's update is not
    lost. That reload would also drop what this scan built up in memory before the
    merge, so every non-issue key that differs from ``state_baseline`` (the
    document as loaded, before the scan touched it) is copied forward. Issue maps
    are excluded: ``merge_scan`` merges into the on-disk copy on purpose.
    """
    baseline = runtime.state_baseline
    for key, value in runtime.state.items():
        if key in _ISSUE_STATE_KEYS:
            continue
        if key not in baseline or baseline[key] != value:
            fresh[key] = value


class ScanStateContractError(ValueError):
    """Raised when persisted scan state violates required runtime contracts."""


class ScanTargetUnscannableError(ScanStateContractError):
    """A well-formed target holds nothing this scan could read.

    The invocation is valid and nothing failed: the target simply has no
    source files for the selected language (or for any language).  That is a
    refused precondition, not a usage error -- ``--by-language`` already
    refuses it with ``EXIT_BLOCKED`` and cites PLAN-D §3.4, and
    ``PlanGateBlockedError``'s docstring makes the rule explicit: "a caller
    cannot branch on ``3`` if one gate says ``3`` and another says ``2``".

    A bad ``--path`` stays a plain :class:`ScanStateContractError` (exit 2):
    malformed input really is a usage error.
    """

    exit_code: ClassVar[int] = EXIT_BLOCKED


def _attested_excludes(config: Mapping[str, Any]) -> tuple[str, ...]:
    """Operator-attested exclude patterns from the effective scan config.

    ``exclude`` is an operator-scope key: only ``amussis exclude`` writes
    it, under the same judgment attestation ``suppress`` requires. So the
    persisted config list — not the combined CLI+config discovery scope — is
    what makes a scan-time exclusion verified. A legacy non-list value (a
    bare string, say) carries no usable pattern list: it normalizes to empty,
    which keeps the strict exemption out of reach rather than iterating the
    string character by character or raising mid-scan.
    """
    raw = config.get("exclude")
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(p for p in raw if isinstance(p, str) and p)


def _clear_needs_rescan_flag(config: dict[str, object]) -> None:
    """Best-effort clear for config.needs_rescan after a successful scan merge."""
    if not config.get("needs_rescan"):
        return
    try:
        config["needs_rescan"] = False
        _save_config(config)
    except OSError as exc:
        _ = exc
        config["needs_rescan"] = True


def _reconcile_plan_post_scan(runtime: ScanRuntime) -> None:
    """Reconcile plan queue metadata and stale subjective review dimensions."""
    _reconcile_plan_post_scan_impl(
        runtime,
        persist_state=lambda: save_state(
            runtime.state,
            runtime.state_path,
            subjective_integrity_target=target_strict_score_from_config(runtime.config),
            # Second write of the scan transaction: the merge already rotated the
            # backup to the pre-scan document, which is the copy worth keeping.
            rotate_backup=False,
        ),
    )


def _state_subjective_assessments(
    state: StateModel,
) -> dict[str, object]:
    """Return normalized subjective assessment store from state."""
    assessments = state.get("subjective_assessments")
    if isinstance(assessments, dict):
        return assessments
    raise ScanStateContractError(
        "state.subjective_assessments must be an object; rerun with a valid state file"
    )


def _ensure_state_lang_capabilities(
    state: StateModel,
) -> dict[str, dict[str, object]]:
    """Return language capability map, creating storage when missing."""
    capabilities = state.get("lang_capabilities")
    if capabilities is None:
        normalized: dict[str, dict[str, object]] = {}
        state["lang_capabilities"] = normalized
        return normalized
    if isinstance(capabilities, dict):
        return capabilities
    raise ScanStateContractError(
        "state.lang_capabilities must be an object when present"
    )


def _state_review_cache(state: StateModel) -> dict[str, object]:
    """Return language review cache payload, creating storage when missing."""
    review_cache = state.get("review_cache")
    if review_cache is None:
        normalized: dict[str, object] = {}
        state["review_cache"] = normalized
        return normalized
    if isinstance(review_cache, dict):
        return review_cache
    raise ScanStateContractError(
        "state.review_cache must be an object when present"
    )


def _state_issues(state: StateModel) -> dict[str, dict[str, Any]]:
    """Return normalized issue map from state."""
    issues = state.get("work_items")
    if isinstance(issues, dict):
        return issues
    raise ScanStateContractError(
        "state.issues must be an object; state file appears corrupted"
    )


def _subjective_reset_dimensions(*, lang_name: str | None = None) -> tuple[str, ...]:
    """Resolve subjective dimensions that should reset on scan baseline reset."""
    return resettable_default_dimensions(lang_name=lang_name)


@dataclass
class ScanRuntime:
    """Resolved runtime context for a single scan invocation."""

    args: argparse.Namespace
    state_path: Path | None
    state: StateModel
    path: Path
    config: dict[str, object]
    lang: LangRun | None
    lang_label: str
    profile: str
    effective_include_slow: bool
    zone_overrides: dict[str, object] | None
    reset_subjective_count: int = 0
    # Subjective dimensions whose manual-override score expired during this
    # scan's merge. Populated by merge_scan_results, reported by the scan
    # output so the promised reset is visible where the score drops back.
    expired_provisional_keys: list[str] = field(default_factory=list)
    coverage_warnings: list[DetectorCoverageRecord] = field(default_factory=list)
    force_rescan: bool = False
    scan_diff: dict[str, object] | None = None
    prev_dim_scores: dict[str, object] | None = None
    prev_last_scan: str | None = None
    # Non-issue state as loaded, before this scan touched it. Empty for runtimes
    # built by tests; then every non-issue key counts as accumulated.
    state_baseline: dict[str, Any] = field(default_factory=dict)


@dataclass
class ScanMergeResult:
    """State merge outputs and previous score snapshots."""

    diff: dict[str, object]
    prev_overall: float | None
    prev_objective: float | None
    prev_strict: float | None
    prev_verified: float | None
    prev_dim_scores: dict[str, object]


@dataclass
class ScanNoiseSnapshot:
    """Noise budget settings and hidden issue counts for this scan."""

    noise_budget: int
    global_noise_budget: int
    budget_warning: str | None
    hidden_by_detector: dict[str, int]
    hidden_total: int


def _configure_lang_runtime(
    args: argparse.Namespace,
    config: dict[str, object],
    state: StateModel,
    lang: LangRun | None,
) -> LangRun | None:
    """Populate runtime context and threshold overrides for a selected language."""
    if not lang:
        return None

    lang_options = resolve_lang_runtime_options(args, lang)
    lang_settings = resolve_lang_settings(config, lang)
    runtime_lang = make_lang_run(
        lang,
        overrides=LangRunOverrides(
            review_cache=_state_review_cache(state),
            review_max_age_days=config.get("review_max_age_days", 30),
            subjective_assessments=_state_subjective_assessments(state),
            runtime_settings=lang_settings,
            runtime_options=lang_options,
            large_threshold_override=config.get("large_files_threshold", 0),
            props_threshold_override=config.get("props_threshold", 0),
            test_roots=config.get("test_roots", []),
        ),
    )

    lang_capabilities = _ensure_state_lang_capabilities(state)
    lang_capabilities[runtime_lang.name] = {
        "fixers": sorted(runtime_lang.fixers.keys()),
        "typecheck_cmd": runtime_lang.typecheck_cmd,
    }
    return runtime_lang


def _apply_assessment_reset(payload: dict, *, source: str, now: str) -> None:
    """Apply a standard reset mutation to a single subjective assessment payload.

    Sets score to 0.0, stamps assessed_at/reset_by/placeholder, and strips
    any cached scoring artifacts (integrity_penalty, components,
    component_scores) plus provisional-override markers.
    """
    payload["score"] = 0.0
    payload["source"] = source
    payload["assessed_at"] = now
    payload["reset_by"] = source
    payload["placeholder"] = True
    payload.pop("integrity_penalty", None)
    payload.pop("components", None)
    payload.pop("component_scores", None)
    payload.pop("provisional_override", None)
    payload.pop("provisional_until_scan", None)


def _expire_provisional_overrides(state: StateModel, *, now: str) -> list[str]:
    """Reset manual-override assessments promised to expire on this scan.

    ``mark_manual_override_assessments_provisional`` stamps
    ``provisional_until_scan = scan_count_at_import + 1`` — the index of the
    next scan — and the importer tells the operator those scores "will reset
    on the next scan". Nothing read that field, so a plain ``scan`` kept an
    untrusted manual score indefinitely. This is that scan
    (``scan_count + 1``), so anything at or past its expiry becomes a
    placeholder before scoring sees it.

    Returns the expired dimension keys in sorted order so the caller can report
    the reset: the promise was made out loud at import time, and a headline that
    silently drops back to the placeholder is indistinguishable from a
    regression the operator has to go investigate.

    The reset reuses the ``--reset-subjective`` provenance: every consumer
    that special-cases a reset checks that exact string, and a second spelling
    would be half-recognised.
    """
    assessments = _state_subjective_assessments(state)
    current_scan_index = int(state.get("scan_count", 0) or 0) + 1
    expired: list[str] = []
    for key in sorted(assessments):
        payload = assessments.get(key)
        if not isinstance(payload, dict):
            continue
        expires_at = payload.get("provisional_until_scan")
        if not isinstance(expires_at, int) or expires_at > current_scan_index:
            continue
        _apply_assessment_reset(payload, source="scan_reset_subjective", now=now)
        expired.append(key)
    return expired

def _reset_subjective_assessments_for_scan_reset(
    state: StateModel,
    *,
    lang_name: str | None = None,
) -> int:
    """Reset known subjective dimensions to 0 so the next scan starts fresh."""
    assessments = _state_subjective_assessments(state)

    reset_keys = {
        key.strip()
        for key in assessments
        if isinstance(key, str) and key.strip()
    }
    reset_keys.update(_subjective_reset_dimensions(lang_name=lang_name))

    now = utc_now()
    source = "scan_reset_subjective"
    for key in sorted(reset_keys):
        payload = assessments.get(key)
        if isinstance(payload, dict):
            _apply_assessment_reset(payload, source=source, now=now)
            continue
        assessments[key] = {
            "score": 0.0,
            "source": source,
            "assessed_at": now,
            "reset_by": source,
            "placeholder": True,
        }
    return len(reset_keys)




def _refuse_when_target_has_no_source_files(
    lang_config: Any, path: Path
) -> None:
    """Refuse a target the chosen language's finder cannot see any file in.

    A marker is evidence of intent, not proof of content.  A lone
    ``pyproject.toml`` names python, the finder then returns nothing, and the
    scan used to run over zero files and report **100.0/100** from the twenty
    subjective placeholders alone -- announcing that the target was reached on
    the strength of code nobody read.  That is the failure Wave 20 exists to
    prevent, still reachable because the refusal there only asked whether a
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
    runtime = command_runtime(args)
    state_file = runtime.state_path
    state = runtime.state if isinstance(runtime.state, dict) else {}
    # Snapshot before anything mutates it: the merge reloads state under the lock
    # and re-applies whatever differs from this baseline.
    state_baseline = _scan_state_baseline(state)
    ensure_state_defaults(state)
    reset_script_import_caches(str(path))
    config = runtime.config if isinstance(runtime.config, dict) else {}
    lang_config = resolve_lang(args)
    if lang_config is None:
        # Refuse here rather than downstream: with no language, every later
        # stage invents one.  ``engine.planning.scan._resolve_lang`` used to
        # fall back to ``available_langs()[0]`` — alphabetically ``bash`` — so a
        # directory holding only a ``package.json`` was scanned as a bash
        # project, found no files, and reported 0.0/100 from 20 subjective
        # placeholders.  Naming no language is honest; naming the wrong one
        # scores code that was never read.
        raise ScanTargetUnscannableError(
            f"Could not detect a language under {path}: no source files of any "
            "supported language were found.\n"
            "Pass --lang "
            f"(amussis scan --lang <name> --path {path}), or run from the "
            "project root.\n"
            f"Available: {', '.join(available_langs())}"
        )
    # A marker names a language; it does not prove the language has files here.
    # Checked before the subjective reset so a refused target cannot mutate
    # state on its way out.
    _refuse_when_target_has_no_source_files(lang_config, path)
    reset_subjective_count = 0
    if getattr(args, "reset_subjective", False):
        reset_subjective_count = _reset_subjective_assessments_for_scan_reset(
            state,
            lang_name=getattr(lang_config, "name", None),
        )

    include_slow = not getattr(args, "skip_slow", False)
    profile = resolve_scan_profile(getattr(args, "profile", None), lang_config)
    include_slow_effective = effective_include_slow(include_slow, profile)

    lang = _configure_lang_runtime(args, config, state, lang_config)
    coverage_warnings = _seed_runtime_coverage_warnings(lang)
    zone_overrides_raw = config.get("zone_overrides")
    zone_overrides = zone_overrides_raw if isinstance(zone_overrides_raw, dict) else None

    return ScanRuntime(
        args=args,
        state_path=state_file,
        state=state,
        path=path,
        config=config,
        lang=lang,
        lang_label=f" ({lang.name})" if lang else "",
        profile=profile,
        effective_include_slow=include_slow_effective,
        zone_overrides=zone_overrides,
        reset_subjective_count=reset_subjective_count,
        coverage_warnings=coverage_warnings,
        force_rescan=bool(getattr(args, "force_rescan", False)),
        state_baseline=state_baseline,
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
        # The summary embeds the excluded directory name, which is a repo path.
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
) -> tuple[list[dict[str, Any]], dict[str, object], dict[str, object] | None]:
    """Run detector pipeline and return issues, potentials, and codebase metrics."""
    enable_file_cache()
    # Bind the tree this scan actually reads. Containment in the parse cache
    # is enforced against it, so a scan of a tmp-dir fixture run from a
    # different CWD cannot refuse every file as "outside the project root".
    enable_parse_cache(root=runtime.path)
    try:
        issues, potentials = generate_plan_issues(
            runtime.path,
            lang=runtime.lang,
            options=PlanScanOptions(
                include_slow=runtime.effective_include_slow,
                zone_overrides=runtime.zone_overrides,
                profile=runtime.profile,
            ),
        )
        scanned_files = _resolve_scanned_files(runtime)
        codebase_metrics = collect_codebase_metrics(
            runtime.lang,
            runtime.path,
            files=scanned_files,
        )
        warn_explicit_lang_with_no_files(
            runtime.args, runtime.lang, runtime.path, codebase_metrics
        )
        issues = _augment_with_stale_exclusion_issues(
            issues,
            runtime,
            scanned_files=scanned_files,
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
        potentials["stale_wontfix"] = monitored_wontfix
        return issues, potentials, codebase_metrics
    finally:
        disable_parse_cache()
        disable_file_cache()


def merge_scan_results(
    runtime: ScanRuntime,
    issues: list[dict[str, Any]],
    potentials: dict[str, object],
    codebase_metrics: dict[str, object] | None,
) -> ScanMergeResult:
    """Merge issues into persistent state and return diff + previous score snapshot.

    The merge runs under the state lock: it reloads the on-disk document, re-applies
    the fields this invocation accumulated in memory, merges, and writes. Without
    the lock a concurrent ``resolve``/``scan`` between the scan's load and its
    write was silently overwritten by the whole-state save.
    """
    target_score = target_strict_score_from_config(runtime.config)

    def _merge(state: StateModel) -> ScanMergeResult:
        _carry_scan_accumulated_state(runtime, state)
        # Adopt the authoritative document: everything downstream (post-scan plan
        # reconciliation, reporting, narrative) reads ``runtime.state``.
        runtime.state = state

        scan_path_rel = rel(str(runtime.path))
        prev_scan_path = runtime.state.get("scan_path")
        path_changed = prev_scan_path is not None and prev_scan_path != scan_path_rel

        if not path_changed:
            prev = score_snapshot(runtime.state)
        else:
            prev = ScoreSnapshot(None, None, None, None)
        prev_dim_scores = (
            coerce_mapping(runtime.state.get("dimension_scores")) if not path_changed else {}
        )

        if runtime.lang and runtime.lang.zone_map is not None:
            runtime.state["zone_distribution"] = runtime.lang.zone_map.counts()
        _persist_scan_coverage(runtime.state, runtime.lang)
        unconfirmed_detectors = _reduced_detector_ids(runtime.lang)

        runtime.prev_last_scan = str(runtime.state.get("last_scan", "") or "") or None

        # Expire manual-override scores before merge_scan scores the document:
        # the importer promised they reset on the next scan.
        runtime.expired_provisional_keys = _expire_provisional_overrides(
            runtime.state,
            now=utc_now(),
        )

        diff = merge_scan(
            runtime.state,
            issues,
            options=MergeScanOptions(
                lang=runtime.lang.name if runtime.lang else None,
                scan_path=scan_path_rel,
                force_resolve=getattr(runtime.args, "force_resolve", False),
                unconfirmed_detectors=unconfirmed_detectors,
                canonical_false_positive_ids=load_scan_false_positive_skip_ids(
                    runtime.state_path
                ),
                exclude=get_exclusions(),
                attested_excludes=_attested_excludes(runtime.config),
                potentials=potentials,
                codebase_metrics=codebase_metrics,
                include_slow=runtime.effective_include_slow,
                ignore=runtime.config.get("ignore", []),
                subjective_integrity_target=target_score,
                project_root=str(get_project_root()),
                zone_map=runtime.lang.zone_map if runtime.lang else None,
                semantic_corrections=(
                    getattr(runtime.lang, "semantic_corrections", None)
                    if runtime.lang is not None and scan_path_rel == "."
                    else None
                ),
            ),
        )

        mark_stale_holistic(
            runtime.state, runtime.config.get("holistic_max_age_days", 30)
        )
        runtime.scan_diff = diff
        runtime.prev_dim_scores = prev_dim_scores
        # Persist the raw merge before plan reconciliation so reopens and
        # resolution evidence survive even if reconciliation rewrites the state.
        # This is the transaction's first write, so it owns the backup rotation.
        save_state(
            runtime.state,
            runtime.state_path,
            subjective_integrity_target=target_score,
        )
        _reconcile_plan_post_scan(runtime)
        _clear_needs_rescan_flag(runtime.config)

        return ScanMergeResult(
            diff=diff,
            prev_overall=prev.overall,
            prev_objective=prev.objective,
            prev_strict=prev.strict,
            prev_verified=prev.verified,
            prev_dim_scores=prev_dim_scores,
        )

    return mutate_state(
        _merge,
        runtime.state_path,
        subjective_integrity_target=target_score,
        rotate_backup=False,
    )


def resolve_noise_snapshot(
    state: StateModel,
    config: dict[str, object],
) -> ScanNoiseSnapshot:
    """Resolve noise budget settings and hidden issue counters."""
    noise_budget, global_noise_budget, budget_warning = (
        resolve_issue_noise_settings(config)
    )
    issues_by_id = _state_issues(state)
    open_issues = [
        issue
        for issue in path_scoped_issues(
            issues_by_id, state.get("scan_path")
        ).values()
        if issue.get("status") == "open"
    ]
    _, hidden_by_detector = apply_issue_noise_budget(
        open_issues,
        budget=noise_budget,
        global_budget=global_noise_budget,
    )

    return ScanNoiseSnapshot(
        noise_budget=noise_budget,
        global_noise_budget=global_noise_budget,
        budget_warning=budget_warning,
        hidden_by_detector=hidden_by_detector,
        hidden_total=sum(hidden_by_detector.values()),
    )


def persist_reminder_history(
    runtime: ScanRuntime,
    narrative: dict[str, object],
) -> None:
    """Persist reminder history emitted by narrative computation."""
    if not (narrative and "reminder_history" in narrative):
        return

    target_score = target_strict_score_from_config(runtime.config)
    history = cast(Any, narrative["reminder_history"])

    def _apply(state: StateModel) -> StateModel:
        state["reminder_history"] = history
        return state

    runtime.state = mutate_state(
        _apply,
        runtime.state_path,
        subjective_integrity_target=target_score,
    )


__all__ = [
    "ScanStateContractError",
    "ScanMergeResult",
    "ScanNoiseSnapshot",
    "ScanRuntime",
    "merge_scan_results",
    "persist_reminder_history",
    "prepare_scan_runtime",
    "resolve_noise_snapshot",
    "run_scan_generation",
]
