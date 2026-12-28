"""Single owner of workflow-resolution plan policy.

The app layer keeps argparse, printing, and save orchestration; these helpers
own the plan mutations and gate decisions behind ``plan resolve``.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from typing import cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import UsageError
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.schema.constants import (
    STRATEGY_PREFIX,
    SUBJECTIVE_PREFIX,
    TRIAGE_IDS,
    TRIAGE_PREFIX,
    TRIAGE_STAGE_IDS,
    TRIAGE_STAGE_NAMES,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    confirmed_triage_stage_names,
    is_synthetic_id,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._plan.operations.lifecycle import purge_ids
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine.contracts.plan_types import (
    EpicTriageMeta,
    PlanModel,
)
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.engine._plan.operations.steps import auto_complete_steps
from amussis.engine._plan.triage.lifecycle import (
    has_triage_in_queue,
    inject_triage_stages,
)
from amussis.engine._plan.triage.playbook import TRIAGE_STAGE_PREREQUISITES
from amussis.engine._plan.operations.state_surface import work_items_of

WORKFLOW_GATE_IDS = frozenset({WORKFLOW_SCORE_CHECKPOINT_ID, WORKFLOW_CREATE_PLAN_ID})


def _is_retired_subjective_id(issue_id: str) -> bool:
    """True for synthetic subjective dimension mirrors retired from the queue.

    ``subjective::<dimension>`` rows mirrored review-import state; they are
    no longer queue work. Dimension health surfaces through status/score,
    and completing a dimension happens by re-review import, never by
    purging a queue row. Canonical ``subjective_review::.::<dimension>``
    assessment requests in state are unaffected.
    """
    return issue_id.startswith(SUBJECTIVE_PREFIX)


def resolvable_synthetic_ids(plan: PlanModel) -> set[str]:
    """Return the synthetic ids the plan still treats as live work.

    Membership mirrors the places ``purge_ids`` can actually remove an id —
    ``queue_order``, ``skipped``, ``promoted_ids``, and cluster
    ``issue_ids`` — plus triage stages recorded unconfirmed in
    ``epic_triage_meta`` (``blocked_triage_stages`` unions the same set). A
    synthetic-prefixed id outside this set is not plan-known, so printing
    ``Resolved:`` for it would report success for work that never existed.
    Retired ``subjective::*`` dimension mirrors are never resolvable here.
    """
    resolvable = set(coerce_sequence(plan.get("queue_order")))
    resolvable.update(coerce_mapping(plan.get("skipped")))
    resolvable.update(coerce_sequence(plan.get("promoted_ids")))
    for cluster in coerce_mapping(plan.get("clusters")).values():
        resolvable.update(cluster_issue_ids(coerce_mapping(cluster)))
    resolvable.update(
        f"{TRIAGE_PREFIX}{name}"
        for name in recorded_unconfirmed_triage_stage_names(
            coerce_mapping(plan.get("epic_triage_meta"))
        )
    )
    return {issue_id for issue_id in resolvable if not _is_retired_subjective_id(issue_id)}


def _refuse_retired_subjective_ids(synthetic_ids: list[str]) -> None:
    """Refuse retired ``subjective::*`` targets with the re-review door.

    A subjective dimension completes by re-review import, not by resolving
    a queue row. Resolving one must never print success (the row carried no
    state change), so every literal and glob form refuses here, naming the
    command that actually completes the dimension.
    """
    retired = [
        synthetic_id
        for synthetic_id in synthetic_ids
        if synthetic_id.startswith(SUBJECTIVE_PREFIX)
    ]
    if not retired:
        return
    names = ", ".join(retired)
    dimension_hint = ""
    literal = next(
        (item for item in retired if not any(meta in item for meta in "*?[")),
        None,
    )
    if literal is not None:
        dimension = literal.removeprefix(SUBJECTIVE_PREFIX).strip()
        if dimension:
            dimension_hint = f"amussis review --prepare --dimensions {dimension}\n"
    raise UsageError(
        f"Cannot resolve subjective dimension item(s): {names}. "
        "Subjective dimensions are not queue work to resolve — complete the "
        "dimension by re-review import:\n"
        f"{dimension_hint}"
        "  amussis review --prepare --dimensions <dimension>\n"
        "  amussis review --import <packet.json>\n"
        "Dimension health is visible in `amussis status` / score output."
    )


def expand_synthetic_patterns(
    synthetic_ids: list[str], resolvable: set[str]
) -> list[str]:
    """Expand glob synthetic patterns against the plan's resolvable ids.

    ``plan resolve`` advertises glob matching; the synthetic path must not
    treat the pattern as a literal id and refuse it as unknown. A pattern
    carrying glob metacharacters (``*``, ``?``, ``[``) expands via
    :mod:`fnmatch` against ``resolvable``; a pattern that matches nothing
    is bad input, named in the refusal. A literal id keeps the exact
    membership check. Expanded ids replace their pattern, deduplicated with
    first-seen order preserved, and are what downstream gate/purge/log calls
    consume. Retired ``subjective::*`` targets refuse before expansion.
    """
    _refuse_retired_subjective_ids(synthetic_ids)
    expanded: list[str] = []
    seen: set[str] = set()
    unmatched: list[str] = []

    def _add(issue_id: str) -> None:
        if issue_id not in seen:
            seen.add(issue_id)
            expanded.append(issue_id)

    for synthetic_id in synthetic_ids:
        if any(meta in synthetic_id for meta in "*?["):
            matches = sorted(
                issue_id
                for issue_id in resolvable
                if fnmatch.fnmatch(issue_id, synthetic_id)
            )
            if not matches:
                unmatched.append(synthetic_id)
                continue
            for issue_id in matches:
                _add(issue_id)
        elif synthetic_id in resolvable:
            _add(synthetic_id)
        else:
            unmatched.append(synthetic_id)
    if unmatched:
        raise UsageError(
            f"Unknown synthetic id(s) or unmatched pattern(s): "
            f"{', '.join(unmatched)} — not in the plan queue, skipped items, "
            "promoted ids, cluster membership, or recorded unconfirmed "
            "triage stages."
        )
    return expanded


def finalize_workflow_resolution(
    plan: PlanModel, synthetic_ids: list[str], note: str | None
) -> list[str]:
    """Purge resolved synthetic ids and log the resolution.

    Returns the auto-completed step messages; the caller prints them and saves
    the plan after this returns.
    """
    purge_ids(plan, synthetic_ids)
    step_messages = auto_complete_steps(plan)
    append_log_entry(plan, "done", issue_ids=synthetic_ids, actor="user", note=note)
    return step_messages


def required_triage_stages() -> set[str]:
    """Stages that must be confirmed before workflow items may resolve."""
    return {name for name in TRIAGE_STAGE_NAMES if name != "sense-check"}


def triage_gate_stage_order() -> list[str]:
    """Stages scanned first when picking the next coaching target.

    ``strategize`` is excluded because the gate starts coaching at ``observe``;
    ``sense-check`` is confirmed inside the stage flow, not at the gate.
    """
    return [
        name
        for name in TRIAGE_STAGE_NAMES
        if name not in {"strategize", "sense-check"}
    ]


def missing_triage_stages(plan: PlanModel) -> set[str]:
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if meta.get("last_completed_at"):
        return set()
    return required_triage_stages() - confirmed_triage_stage_names(meta)


def ensure_triage_queue(plan: PlanModel) -> bool:
    """Inject the canonical triage queue when it is absent.

    Returns True when stages were injected; the caller owns the save.
    """
    if has_triage_in_queue(plan):
        return False
    inject_triage_stages(plan)
    meta = cast(EpicTriageMeta, coerce_mapping(plan.get("epic_triage_meta")))
    meta["triage_stages"] = coerce_mapping(meta.get("triage_stages"))
    plan["epic_triage_meta"] = meta
    return True


def _counter_value(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def _per_language_scan_totals(
    state: Mapping[str, object],
    entries: Mapping[str, Mapping[str, object]],
) -> int:
    raw = 0
    deferred = 0
    for entry in entries.values():
        raw += max(0, _counter_value(entry.get("scan_count")))
        deferred += max(
            0, _counter_value(entry.get("deferred_scans_since_boundary"))
        )
    legacy_measurement = coerce_mapping(state.get("scan_metadata")).get(
        "measure_only_scans_since_baseline"
    )
    deferred += max(0, _counter_value(legacy_measurement))
    return max(0, raw - deferred)


def _legacy_scan_totals(state: Mapping[str, object]) -> int:
    raw = _counter_value(state.get("scan_count", 0))
    metadata = coerce_mapping(state.get("scan_metadata"))
    folded = _counter_value(metadata.get("deferred_scans_since_boundary")) + (
        _counter_value(metadata.get("measure_only_scans_since_baseline"))
    )
    return max(0, raw - max(0, folded))


def lifecycle_scan_count(state: Mapping[str, object]) -> int:
    """Raw scan count with non-boundary scans folded back out.

    Mid-queue (deferred) scans advance the raw counter (cadence consumers
    key off it) but are not lifecycle scans, so every lifecycle
    comparison — scan gate, postflight marker, skip resurfacing — must
    read the folded count. Since schema v5 the counters live per
    language in ``scan_metadata[lang]`` (``scan_count`` and
    ``deferred_scans_since_boundary``): the project reading sums the
    per-language entries and folds the deferred ones back out. The
    legacy measurement counter ``measure_only_scans_since_baseline``
    folds the same way for states written by the retired measurement
    lane, and both sum. Only the current side folds: a baseline recorded
    from the folded count already excludes deferred scans before it.
    """
    entries = scan_metadata_by_lang(state)
    if entries:
        return _per_language_scan_totals(state, entries)
    return _legacy_scan_totals(state)


def scan_gate_status(
    plan: PlanModel,
    current_scan_count: int,
) -> tuple[bool, int, int] | None:
    """Return ``(scan_ran, start_count, current_count)`` or None without a cycle.

    One dialect only: callers pass the folded lifecycle count
    (``lifecycle_scan_count(state)``) — deferred scans are folded out
    there, never here, so there is no second parameter to double-subtract
    through. Only the current side folds (see ``lifecycle_scan_count``):
    a baseline recorded from the folded count already excludes deferred
    scans before it.
    """
    scan_count_at_start = plan.get("scan_count_at_plan_start")
    if scan_count_at_start is None:
        return None
    start = int(scan_count_at_start)
    lifecycle_current = max(0, int(current_scan_count))
    lifecycle_start = start if start > 0 else 0
    if lifecycle_start > lifecycle_current:
        lifecycle_start = lifecycle_current
    return lifecycle_current > lifecycle_start, lifecycle_start, lifecycle_current


def _present_triage_stage_names(plan: PlanModel) -> set[str]:
    order_set = set(coerce_sequence(plan.get("queue_order")))
    present_names = {
        name
        for stage_id, name in zip(TRIAGE_STAGE_IDS, TRIAGE_STAGE_NAMES, strict=True)
        if stage_id in (order_set & TRIAGE_IDS)
    }
    present_names.update(
        recorded_unconfirmed_triage_stage_names(
            coerce_mapping(plan.get("epic_triage_meta"))
        )
    )
    return present_names


def _unmet_triage_prerequisites(
    name: str, present_names: set[str], confirmed: set[str]
) -> list[str]:
    return [
        prerequisite.stage_name
        for prerequisite in TRIAGE_STAGE_PREREQUISITES.get(name, ())
        if prerequisite.stage_name in present_names
        and prerequisite.stage_name not in confirmed
    ]


def blocked_triage_stages(plan: PlanModel) -> dict[str, list[str]]:
    """Return triage stages that are blocked by unmet dependencies."""
    present_names = _present_triage_stage_names(plan)
    if not present_names:
        return {}

    confirmed = confirmed_triage_stage_names(
        coerce_mapping(plan.get("epic_triage_meta"))
    )

    blocked: dict[str, list[str]] = {}
    for stage_id, name in zip(TRIAGE_STAGE_IDS, TRIAGE_STAGE_NAMES, strict=True):
        if name not in present_names or name in confirmed:
            continue
        unmet = _unmet_triage_prerequisites(name, present_names, confirmed)
        if unmet:
            blocked[stage_id] = [f"triage::{unmet[-1]}"]
    return blocked


def _pattern_work_items(state: dict | None) -> Mapping[str, object]:
    if not state:
        return {}
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def _matches_strategy_issue(pattern: str, issue_id: str) -> bool:
    return issue_id.startswith(pattern) or fnmatch.fnmatch(issue_id, pattern)


def _is_persisted_strategy_pattern(
    pattern: str, work_items: Mapping[str, object]
) -> bool:
    if not pattern.startswith(STRATEGY_PREFIX):
        return False
    return any(_matches_strategy_issue(pattern, issue_id) for issue_id in work_items)


def _is_synthetic_pattern(
    pattern: str, persisted_strategy: set[str]
) -> bool:
    return (
        is_synthetic_id(pattern)
        and pattern not in persisted_strategy
        and not _is_retired_subjective_id(pattern)
    )


def split_synthetic_patterns(
    patterns: list[str], *, state: dict | None = None
) -> tuple[list[str], list[str]]:
    """Keep persisted strategy work on the ordinary attested resolution path.

    Retired ``subjective::*`` dimension mirrors never enter synthetic
    workflow resolution: they stay on the remaining side so the caller
    refuses them with the re-review teaching error instead of purging a
    queue row and printing a success line.
    """
    work_items = _pattern_work_items(state)
    persisted_strategy = {
        pattern
        for pattern in patterns
        if state is not None
        and _is_persisted_strategy_pattern(pattern, work_items)
    }
    synthetic = [
        pattern
        for pattern in patterns
        if _is_synthetic_pattern(pattern, persisted_strategy)
    ]
    remaining = [pattern for pattern in patterns if pattern not in synthetic]
    return synthetic, remaining


__all__ = [
    "WORKFLOW_GATE_IDS",
    "_refuse_retired_subjective_ids",
    "blocked_triage_stages",
    "ensure_triage_queue",
    "expand_synthetic_patterns",
    "finalize_workflow_resolution",
    "missing_triage_stages",
    "required_triage_stages",
    "resolvable_synthetic_ids",
    "lifecycle_scan_count",
    "scan_gate_status",
    "split_synthetic_patterns",
    "triage_gate_stage_order",
]
