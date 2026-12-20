"""Subjective-state access, scan merge, and persistence phases for the scan workflow."""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast
from amussis.base.enums import Status

if TYPE_CHECKING:
    from amussis.languages.framework import LangRun

from amussis.app.commands.scan.changed_since import is_deleted_only_scope
from amussis.app.commands.scan.coverage import (
    declared_detector_ids as _declared_detector_ids,
    persist_scan_coverage as _persist_scan_coverage,
    reduced_detector_ids as _reduced_detector_ids,
    unexecuted_detector_ids as _unexecuted_detector_ids,
)
from amussis.app.commands.scan.plan_reconcile import (
    load_scan_false_positive_skip_ids, peek_scan_deferred,
    reconcile_plan_post_scan as _reconcile_plan_post_scan_impl,
)
from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView, save_config as _save_config, target_strict_score_from_config
from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import get_exclusions
from amussis.base.exception_sets import EXIT_BLOCKED
from amussis.base.output.emit import emit_warning
from amussis.engine.contracts.review_dimensions.metadata import resettable_default_dimensions
from amussis.state_ops import open_scope_breakdown, path_scoped_issues, MergeScanOptions, merge_scan
from amussis.state_ops import apply_issue_noise_budget, resolve_issue_noise_settings
from amussis.engine.work_queue import mark_stale_holistic
from amussis.engine.contracts.state_reads import last_scan_for_lang, scan_count_total, scan_path_of
from amussis.languages.framework import DetectorCoverageRecord
from amussis.state_io import (
    StateModel, load_detector_cache, mutate_state, save_detector_cache, save_state, utc_now,
)

logger = logging.getLogger(__name__)
from amussis.base.output.terminal import colorize
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot


def scope_narrowing_disclosure(
    prev_scan_path: object,
    new_scan_path: str,
    *,
    carried_open: int,
) -> str | None:
    """Describe a scan-scope narrowing, or ``None`` when the scope did not narrow.

    Narrowing is a prefix change toward a proper subdirectory of the
    previously persisted scope (``.`` -> ``src/sub``, ``src`` -> ``src/sub``).
    A same-scope re-scan, a widening, and a disjoint repoint are not
    narrowings and disclose nothing here; disjoint repoints are already
    surfaced through the non-comparable score snapshot in
    :func:`merge_scan_results`. The message states the carried count so the
    operator sees that the headline still counts those findings.
    """
    if not isinstance(prev_scan_path, str) or not prev_scan_path:
        return None
    prev = prev_scan_path.rstrip("/")
    new = new_scan_path.rstrip("/")
    if prev == new:
        return None
    if prev not in (".", "") and not new.startswith(prev + "/"):
        return None
    noun = "finding" if carried_open == 1 else "findings"
    return (
        f"Scan scope narrowed: {prev_scan_path} -> {new_scan_path}. "
        f"{carried_open} open {noun} outside the new scope are carried and "
        "still counted in the headline scores; exclude them explicitly "
        "(zone/exclude) to stop counting them."
    )


def print_scope_narrowing_disclosure(message: str | None) -> None:
    """Print the narrowing disclosure loudly in the scan output itself."""
    if message:
        print(colorize(f"  ! {message}", "yellow"))

_ISSUE_STATE_KEYS = frozenset({"work_items", "issues"})

class ScanStateContractError(ValueError):
    """Raised when persisted scan state violates required runtime contracts."""

class ScanTargetUnscannableError(ScanStateContractError):
    """A well-formed target holds nothing this scan could read.

    The invocation is valid and nothing failed: the target simply has no
    source files for the selected language (or for any language).  That is a
    refused precondition, not a usage error -- ``--by-language`` already
    refuses it with ``EXIT_BLOCKED``, and
    ``PlanGateBlockedError``'s docstring makes the rule explicit: "a caller
    cannot branch on ``3`` if one gate says ``3`` and another says ``2``".

    A bad ``--path`` stays a plain :class:`ScanStateContractError` (exit 2):
    malformed input really is a usage error.
    """

    exit_code: ClassVar[int] = EXIT_BLOCKED

def _attested_excludes(config: ConfigView) -> tuple[str, ...]:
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
        config["needs_rescan"] = True
        emit_warning(
            "Warning: could not clear the 'needs_rescan' marker after scan "
            f"({exc}); it stays set, so the stale-scores disclosure keeps firing."
        )

def _reconcile_plan_post_scan(runtime: ScanRuntime) -> None:
    """Reconcile plan queue metadata and stale subjective review dimensions."""
    _reconcile_plan_post_scan_impl(
        runtime,
        # The reconciler recomputes stats before persisting when the issue inventory changed.
        persist_state=lambda: save_state(
            runtime.state,
            runtime.state_path,
            subjective_integrity_target=target_strict_score_from_config(runtime.settings),
            rotate_backup=False,
            stats_fresh=True,
        ),
    )

def _state_subjective_assessments(
    state: StateModel,
) -> dict[str, object]:
    """Return normalized subjective assessment store from state."""
    assessments = state["subjective_assessments"]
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
    """Return language review cache payload, creating storage when missing.

    Only the small review-import metadata (``files``/``holistic``) belongs in
    the state document; the multi-megabyte detector payloads live beside it in
    ``cache-<lang>.json`` — see :func:`_scan_review_cache`.
    """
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


def _scan_review_cache(
    state: StateModel,
    state_path: Path | None,
) -> tuple[dict[str, object], str]:
    """Detector cache for the scan runtime, plus its artifact fingerprint.

    Detector payloads (per-function metadata, near pairs, boilerplate samples,
    language security entries) are written to ``cache-<lang>.json`` next to the
    state file instead of into the document every command parses. The runtime
    gets a detached ``{"detectors": ...}`` mapping so its in-place cache writes
    no longer land in state; the scan merge persists them to the artifact.

    A document written before the split may still carry ``detectors``: those
    payloads seed the artifact only where it has no slot, and the key is
    dropped from the document so the next state write persists the smaller
    shape. With no state path there is no artifact to own them, so the legacy
    in-document store is handed over untouched.
    """
    review_cache = _state_review_cache(state)
    if state_path is None:
        return review_cache, ""
    legacy = review_cache.pop("detectors", None)
    detectors, fingerprint = load_detector_cache(state_path)
    if isinstance(legacy, dict):
        for detector, slots in legacy.items():
            if not isinstance(slots, dict):
                continue
            if any(not isinstance(value, dict) for value in slots.values()):
                # A pre-salt flat payload cannot be attributed to a language;
                # hand it over whole and let ``_detector_cache`` purge it.
                detectors.setdefault(detector, slots)
                continue
            current = detectors.get(detector)
            if not isinstance(current, dict) or any(
                not isinstance(value, dict) for value in current.values()
            ):
                detectors[detector] = dict(slots)
                continue
            for lang_name, payload in slots.items():
                current.setdefault(lang_name, payload)
    return {"detectors": detectors}, fingerprint


def _persist_detector_cache(runtime: ScanRuntime) -> None:
    """Best-effort write of this scan's detector cache beside the state file.
    Atomic under the merge's state lock; failures are only logged (the cache is
    regenerable). Only the runtime language's subtree is written, so stale slots
    loaded at scan start cannot revert a fresher concurrent scan's subtree.
    """
    if runtime.state_path is None or runtime.lang is None:
        return
    review_cache = getattr(runtime.lang, "review_cache", None)
    detectors = (
        review_cache.get("detectors") if isinstance(review_cache, dict) else None
    )
    if not isinstance(detectors, dict):
        return
    lang_name = getattr(runtime.lang, "name", None)
    try:
        runtime.detector_cache_fingerprint = save_detector_cache(
            runtime.state_path,
            detectors,
            previous_fingerprint=runtime.detector_cache_fingerprint,
            lang=lang_name if isinstance(lang_name, str) and lang_name.strip() else None,
        )
    except OSError as exc:
        logger.warning(
            "Could not save the detector cache beside %s: %s",
            runtime.state_path,
            exc,
        )

def _state_issues(state: StateModel) -> dict[str, dict[str, Any]]:
    """Return normalized issue map from state."""
    issues = state["work_items"]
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
    settings: ConfigView
    lang: LangRun | None
    lang_label: str
    profile: str
    effective_include_slow: bool
    zone_overrides: dict[str, str] | None
    reset_subjective_count: int = 0
    expired_provisional_keys: list[str] = field(default_factory=list)
    coverage_warnings: list[DetectorCoverageRecord] = field(default_factory=list)
    force_rescan: bool = False
    deferred_scan: bool | None = None  # None until peek decides
    declared_detectors: frozenset[str] | None = None
    scan_diff: dict[str, object] | None = None
    prev_dim_scores: dict[str, object] | None = None
    prev_last_scan: str | None = None
    state_baseline: dict[str, Any] = field(default_factory=dict)
    detector_cache_fingerprint: str = ""
    changed_since_ref: str | None = None
    scoped_files: frozenset[str] | None = None

@dataclass
class ScanMergeResult:
    """State merge outputs and previous score snapshots."""

    diff: dict[str, object]
    prev_overall: float | None
    prev_objective: float | None
    prev_strict: float | None
    prev_verified: float | None
    prev_dim_scores: dict[str, object]
    scope_disclosure: str | None = None

@dataclass
class ScanNoiseSnapshot:
    """Noise budget settings and hidden issue counts for this scan."""

    noise_budget: int
    global_noise_budget: int
    budget_warning: str | None
    hidden_by_detector: dict[str, int]
    hidden_total: int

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
        if key in _ISSUE_STATE_KEYS or key == "plan":
            continue
        if key not in baseline or baseline[key] != value:
            fresh[key] = value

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
    ``provisional_until_scan``; every genuine scan (``scan_count + 1``)
    resets anything at/past expiry — deferred or not (expiry is integrity;
    deferral only folds lifecycle counts). Malformed stamps fail closed;
    no stamp + no provisional flag means an ordinary assessment: untouched.

    Returns expired keys sorted so the caller can report the reset: a
    silent drop back to the placeholder looks like a regression. The reset
    reuses ``--reset-subjective`` provenance, which consumers exact-match.
    """
    assessments = _state_subjective_assessments(state)
    current_scan_index = (scan_count_total(state) or 0) + 1
    expired: list[str] = []
    for key in sorted(assessments):
        payload = assessments.get(key)
        if not isinstance(payload, dict):
            continue
        if "provisional_until_scan" not in payload and not payload.get("provisional_override"):
            continue
        expires_at = payload.get("provisional_until_scan")
        if isinstance(expires_at, int) and not isinstance(expires_at, bool) and expires_at > current_scan_index:
            continue
        _apply_assessment_reset(payload, source="scan_reset_subjective", now=now)
        expired.append(key)
    return expired

def _reset_subjective_assessments_for_scan_reset(
    state: StateModel,
    *,
    lang_name: str | None = None,
) -> int:
    """Reset known subjective dimensions to 0 so the next scan starts fresh.

    The catalog ``reset_on_scan: false`` flag now governs
    *existing* keys as documented. Previously every present key reset
    regardless of its flag (the flag only controlled which absent keys
    got placeholder entries), so an operator running
    ``--reset-subjective`` expecting a protected dimension's score to
    survive lost it anyway. Protected existing keys are skipped;
    absent resettable dimensions still get placeholder entries.
    """
    assessments = _state_subjective_assessments(state)

    from amussis.engine.contracts.review_dimensions.metadata import (
        get_dimension_metadata,
    )

    def _is_protected(key: str) -> bool:
        meta = get_dimension_metadata(key, lang_name=lang_name)
        return meta.get("reset_on_scan") is False

    reset_keys = {
        key.strip()
        for key in assessments
        if isinstance(key, str) and key.strip() and not _is_protected(key.strip())
    }
    reset_keys.update(_subjective_reset_dimensions(lang_name=lang_name))
    # A protected key must never enter via the defaults union either.
    reset_keys = {key for key in reset_keys if not _is_protected(key)}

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


def merge_scan_results(
    runtime: ScanRuntime,
    issues: list[dict[str, Any]],
    potentials: dict[str, int],
    codebase_metrics: dict[str, Any] | None,
) -> ScanMergeResult:
    """Merge issues into persistent state and return diff + previous score snapshot.

    The merge runs under the state lock: it reloads the on-disk document, re-applies
    the fields this invocation accumulated in memory, merges, and writes. Without
    the lock a concurrent ``resolve``/``scan`` between the scan's load and its
    write was silently overwritten by the whole-state save.
    """
    target_score = target_strict_score_from_config(runtime.settings)

    def _merge(state: StateModel) -> ScanMergeResult:
        _carry_scan_accumulated_state(runtime, state)
        runtime.state = state
        deleted_only = is_deleted_only_scope(runtime.scoped_files, get_project_root())

        scan_path_rel = rel(str(runtime.path))
        lang_name = runtime.lang.name if runtime.lang else None
        prev_scan_path = scan_path_of(runtime.state, lang_name)
        path_changed = prev_scan_path is not None and prev_scan_path != scan_path_rel

        if not path_changed:
            prev = measured_score_snapshot(runtime.state)
        else:
            prev = ScoreSnapshot(None, None, None, None)
        prev_dim_scores = (
            coerce_mapping(runtime.state.get("dimension_scores")) if not path_changed else {}
        )

        if runtime.lang and runtime.lang.zone_map is not None and not deleted_only:
            runtime.state["zone_distribution"] = runtime.lang.zone_map.counts()
        if deleted_only:
            unconfirmed_detectors = frozenset[str]()
            declared_detectors = frozenset[str]()
            unexecuted_detectors = frozenset[str]()
        else:
            _persist_scan_coverage(runtime.state, runtime.lang)
            unconfirmed_detectors = _reduced_detector_ids(runtime.lang)
            declared_detectors = _declared_detector_ids(
                runtime.lang,
                include_slow=runtime.effective_include_slow,
                profile=runtime.profile,
            )
            unexecuted_detectors = _unexecuted_detector_ids(runtime.lang)
        runtime.declared_detectors = declared_detectors

        runtime.prev_last_scan = last_scan_for_lang(runtime.state, lang_name) or None

        # Boundary peek folds lifecycle counts; expiry runs unconditionally.
        if deleted_only:
            runtime.deferred_scan = False
            runtime.expired_provisional_keys = []
        else:
            runtime.deferred_scan = peek_scan_deferred(runtime)
            runtime.expired_provisional_keys = _expire_provisional_overrides(runtime.state, now=utc_now())

        diff = merge_scan(
            runtime.state,
            issues,
            options=MergeScanOptions(
                lang=runtime.lang.name if runtime.lang else None,
                scan_path=scan_path_rel,
                force_resolve=getattr(runtime.args, "force_resolve", False),
                unconfirmed_detectors=unconfirmed_detectors,
                declared_detectors=declared_detectors,
                unexecuted_detectors=unexecuted_detectors,
                record_scan=not deleted_only,
                canonical_false_positive_ids=load_scan_false_positive_skip_ids(
                    runtime.state_path
                ),
                exclude=get_exclusions(),
                attested_excludes=_attested_excludes(runtime.settings),
                potentials=None if deleted_only else potentials,
                codebase_metrics=None if deleted_only else codebase_metrics,
                include_slow=runtime.effective_include_slow,
                ignore=runtime.settings.ignore,
                subjective_integrity_target=target_score,
                deferred=runtime.deferred_scan, scan_profile=runtime.profile,
                project_root=str(get_project_root()),
                zone_map=runtime.lang.zone_map if runtime.lang else None,
                semantic_corrections=(
                    getattr(runtime.lang, "semantic_corrections", None)
                    if runtime.lang is not None and scan_path_rel == "." and runtime.scoped_files is None
                    else None
                ),
                scoped_files=runtime.scoped_files,
                partial_scope_label=(f"changed-since:{runtime.changed_since_ref}" if runtime.changed_since_ref else None),
            ),
        )

        runtime.scan_diff = diff
        runtime.prev_dim_scores = prev_dim_scores
        if not deleted_only:
            mark_stale_holistic(runtime.state, runtime.settings.holistic_max_age_days)
            save_state(
                runtime.state,
                runtime.state_path,
                subjective_integrity_target=target_score,
                # ``merge_scan`` just recomputed stats/score; the only mutation
                # since (``mark_stale_holistic``) writes a human note, not scoring.
                stats_fresh=True,
            )
            _persist_detector_cache(runtime)
            _reconcile_plan_post_scan(runtime)
            _clear_needs_rescan_flag(runtime.config)

        carried_open = open_scope_breakdown(
            _state_issues(runtime.state), scan_path_rel
        )["out_of_scope"]
        return ScanMergeResult(
            diff=diff,
            prev_overall=prev.overall,
            prev_objective=prev.objective,
            prev_strict=prev.strict,
            prev_verified=prev.verified,
            prev_dim_scores=prev_dim_scores,
            scope_disclosure=scope_narrowing_disclosure(
                prev_scan_path,
                scan_path_rel,
                carried_open=carried_open,
            ),
        )

    return mutate_state(
        _merge,
        runtime.state_path,
        subjective_integrity_target=target_score,
        rotate_backup=False,
        # The mutator recomputes inside merge_scan and again in the reconciler
        # only when it changes issue statuses; later writes do not feed scoring.
        stats_fresh=True,
    )

def resolve_noise_snapshot(
    state: StateModel,
    config: ConfigView,
) -> ScanNoiseSnapshot:
    """Resolve noise budget settings and hidden issue counters."""
    noise_budget, global_noise_budget, budget_warning = (
        resolve_issue_noise_settings(config)
    )
    issues_by_id = _state_issues(state)
    open_issues = [
        issue
        for issue in path_scoped_issues(
            issues_by_id, scan_path_of(state)
        ).values()
        if issue.get("status") == Status.OPEN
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

    target_score = target_strict_score_from_config(runtime.settings)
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
    "ScanTargetUnscannableError",
    "ScanRuntime",
    "ScanMergeResult",
    "ScanNoiseSnapshot",
    "merge_scan_results",
    "print_scope_narrowing_disclosure",
    "resolve_noise_snapshot",
    "persist_reminder_history",
    "scope_narrowing_disclosure",
]
