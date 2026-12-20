"""Stable normalization helpers for loaded plan payloads."""

from __future__ import annotations

import re
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence, rename_key
from amussis.engine._plan.operations.cluster.semantics import normalize_cluster_semantics
from amussis.engine._plan.triage.protection import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
)
from amussis.base.output.terminal import safe_display
from amussis.base.repair import RepairReport, discarded_shape

_HEX_SUFFIX_RE = re.compile(r"^[0-9a-f]{8}$")


_TOP_LEVEL_CONTAINERS: tuple[tuple[str, type[list] | type[dict], type], ...] = (
    ("queue_order", list, list),
    ("deferred", list, list),
    ("skipped", dict, dict),
    ("overrides", dict, dict),
    ("clusters", dict, dict),
    ("superseded", dict, dict),
    ("promoted_ids", list, list),
    ("plan_start_scores", dict, dict),
    ("refresh_state", dict, dict),
    ("execution_log", list, list),
    ("epic_triage_meta", dict, dict),
    ("commit_log", list, list),
    ("uncommitted_issues", list, list),
)

_OBJECT_ENTRY_LOGS = ("execution_log", "commit_log")

_OBJECT_VALUE_MAPS = ("clusters", "superseded", "skipped")

_ID_LISTS = ("queue_order", "deferred", "promoted_ids", "uncommitted_issues")

# ``active_triage_issue_ids`` is deliberately NOT in this repair list:
# it is the frozen triage scope, and repairing corruption to ``[]``
# would silently widen a later triage to the whole live set. Like the
# protected record, a corrupt value survives load untouched so the
# validated readers raise ``TriageScopeCorrupt`` and the triage command
# refuses fail-closed.
_META_ID_LISTS = (
    "triaged_ids",
    "synthesized_ids",
    "dismissed_ids",
    "undispositioned_issue_ids",
)

_META_CONTAINERS = ("epic_triage_meta", "epic_synthesis_meta")

# Meta mappings whose readers dereference every value as an object.
_META_OBJECT_VALUE_MAPS = ("issue_dispositions",)

_META_CONTAINER_SHAPES: dict[str, type] = {
    **{key: list for key in _META_ID_LISTS},
    "triage_stages": dict,
    "synthesis_stages": dict,
}

_LEGACY_DICT_CONTAINERS = ("epics", "epic_synthesis_meta")


# Retired ``subjective::<dimension>`` queue mirrors: dimensions are
# status/score health now, so a legacy plan's rows are dropped at load
# (data-compat at the input boundary). Canonical
# ``subjective_review::.::<dimension>`` requests are state, not queue
# rows, and are untouched.
_RETIRED_SUBJECTIVE_PREFIX = "subjective::"


def _drop_retired_subjective_ids(
    plan: dict[str, Any], report: RepairReport | None
) -> None:
    """Remove retired subjective dimension mirrors from queue surfaces.

    ``queue_order``/``promoted_ids`` entries, ``skipped`` keys, and
    cluster memberships holding ``subjective::*`` ids are dropped and
    recorded; the dimension itself survives in state as a canonical
    ``subjective_review::`` assessment request.
    """
    order = plan.get("queue_order")
    if isinstance(order, list):
        kept = [
            item
            for item in order
            if not (isinstance(item, str) and item.startswith(_RETIRED_SUBJECTIVE_PREFIX))
        ]
        dropped = len(order) - len(kept)
        if dropped:
            plan["queue_order"] = kept
            _record_dropped(
                report,
                "queue_order",
                f"{dropped} retired subjective dimension entr{'y' if dropped == 1 else 'ies'}",
            )
    promoted = plan.get("promoted_ids")
    if isinstance(promoted, list):
        kept = [
            item
            for item in promoted
            if not (isinstance(item, str) and item.startswith(_RETIRED_SUBJECTIVE_PREFIX))
        ]
        if len(kept) != len(promoted):
            plan["promoted_ids"] = kept
    skipped = plan.get("skipped")
    if isinstance(skipped, dict):
        stale_keys = [
            key
            for key in skipped
            if isinstance(key, str) and key.startswith(_RETIRED_SUBJECTIVE_PREFIX)
        ]
        for key in stale_keys:
            skipped.pop(key, None)
    clusters = plan.get("clusters")
    if isinstance(clusters, dict):
        for cluster in clusters.values():
            if not isinstance(cluster, dict):
                continue
            issue_ids = cluster.get("issue_ids")
            if not isinstance(issue_ids, list):
                continue
            cluster["issue_ids"] = [
                issue_id
                for issue_id in issue_ids
                if not (
                    isinstance(issue_id, str)
                    and issue_id.startswith(_RETIRED_SUBJECTIVE_PREFIX)
                )
            ]



def _ensure_container(
    plan: dict[str, Any],
    key: str,
    expected_type: type[list] | type[dict],
    default_factory,
    *,
    report: RepairReport | None,
) -> None:
    if isinstance(plan.get(key), expected_type):
        return
    if key in plan and report is not None:
        report.replaced[key] = discarded_shape(plan.get(key))
    if key == "epic_triage_meta" and key in plan:
        plan[EPIC_TRIAGE_META_CORRUPT_KEY] = type(plan.get(key)).__name__
    plan[key] = default_factory()


def _clear_reestablished_protection_marker(plan: dict[str, Any]) -> None:
    """Drop the corruption marker once a real protection list exists again."""
    meta = plan.get("epic_triage_meta")
    if isinstance(meta, dict) and isinstance(
        meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY), list
    ):
        plan.pop(EPIC_TRIAGE_META_CORRUPT_KEY, None)


def _ensure_legacy_dict_containers(
    plan: dict[str, Any], report: RepairReport | None
) -> None:
    """Replace a present-but-non-dict legacy container and record the loss.

    The ladder's migrations consume ``_LEGACY_DICT_CONTAINERS`` by popping
    them and read only dicts, so a non-dict value there is discarded with no
    record — the same silent wipe the canonical containers were guarded
    against. This repairs the value to ``{}`` and records it through the
    same report (``replaced`` + load warning + quarantine), WITHOUT the
    canonical meta's protection marker: these legacy containers cannot
    carry the ``protected_review_issue_ids`` record the marker guards.
    An absent key stays absent — a missing legacy container is a default,
    not a loss.
    """
    for key in _LEGACY_DICT_CONTAINERS:
        if key not in plan:
            continue
        value = plan[key]
        if not isinstance(value, dict):
            plan[key] = {}
            if report is not None:
                report.replaced[key] = discarded_shape(value)
            continue
        if key != "epics":
            continue
        kept = {name: epic for name, epic in value.items() if isinstance(epic, dict)}
        dropped = len(value) - len(kept)
        if not dropped:
            continue
        plan[key] = kept
        _record_dropped(
            report,
            key,
            f"{dropped} non-object entr{'y' if dropped == 1 else 'ies'}",
        )


def _record_dropped(report: RepairReport | None, key: str, reason: str) -> None:
    """Append a drop reason without discarding one another repair recorded."""
    if report is not None:
        report.dropped.setdefault(key, []).append(reason)


def _drop_non_object_entries(plan: dict[str, Any], report: RepairReport | None) -> None:
    """Filter non-object entries out of the persisted container collections.

    Cheap repair: a single corrupt log entry or mapping value must not
    discard the whole plan. Log lists drop non-object entries; the
    ``_OBJECT_VALUE_MAPS`` mappings (``clusters``, ``superseded``,
    ``skipped``) drop non-object values by name.
    """
    for key in _OBJECT_ENTRY_LOGS:
        entries = plan.get(key)
        if not isinstance(entries, list):
            continue
        kept = [entry for entry in entries if isinstance(entry, dict)]
        dropped = len(entries) - len(kept)
        if not dropped:
            continue
        plan[key] = kept
        _record_dropped(
            report,
            key,
            f"{dropped} non-object entr{'y' if dropped == 1 else 'ies'}",
        )
    for key in _OBJECT_VALUE_MAPS:
        entries = plan.get(key)
        if not isinstance(entries, dict):
            continue
        kept_values = {
            name: value for name, value in entries.items() if isinstance(value, dict)
        }
        dropped = len(entries) - len(kept_values)
        if not dropped:
            continue
        plan[key] = kept_values
        _record_dropped(
            report,
            key,
            f"{dropped} non-object entr{'y' if dropped == 1 else 'ies'}",
        )


def _drop_non_object_overrides(plan: dict[str, Any], report: RepairReport | None) -> None:
    """Drop non-object ``overrides`` values.

    Readers dereference every value (``override.get("cluster")`` in
    ``auto_cluster._clear_missing_cluster_override``), so one
    ``overrides: {"i1": "x"}`` crashes the reconcile hot path on every
    plan-touching command. The container shape is already repaired by
    ``_ensure_container``; this repairs the entries.
    """
    overrides = plan.get("overrides")
    if not isinstance(overrides, dict):
        return
    kept = {key: value for key, value in overrides.items() if isinstance(value, dict)}
    dropped = len(overrides) - len(kept)
    if not dropped:
        return
    plan["overrides"] = kept
    _record_dropped(
        report,
        "overrides",
        f"{dropped} non-object entr{'y' if dropped == 1 else 'ies'}",
    )


def _filter_string_entries(
    container: dict[str, Any],
    key: str,
    *,
    report: RepairReport | None,
    report_key: str,
) -> None:
    """Keep only ``str`` members of ``container[key]`` and report the drops."""
    entries = container.get(key)
    if not isinstance(entries, list):
        return
    kept = [entry for entry in entries if isinstance(entry, str)]
    dropped = len(entries) - len(kept)
    if not dropped:
        return
    container[key] = kept
    _record_dropped(
        report,
        report_key,
        f"{dropped} non-string entr{'y' if dropped == 1 else 'ies'}",
    )

def _drop_non_string_ids(plan: dict[str, Any], report: RepairReport | None) -> None:
    """Drop list members that cannot be issue ids, and non-string skip keys.

    Ids are strings throughout the plan, so a JSON object, list or number in
    an id list is corruption rather than an id. Dropping the entry is what
    keeps the rest of the plan loadable; keeping it is what made ``set()`` and
    ``startswith`` raise outside ``PLAN_LOAD_EXCEPTIONS``. ``skipped``'s keys
    are checked for the same reason: ``migrate_synthesis_to_triage`` calls
    ``startswith`` on every key. JSON object keys are always strings, so that
    branch only fires on a programmatically built payload.
    """
    for key in _ID_LISTS:
        _filter_string_entries(plan, key, report=report, report_key=key)
    skipped = plan.get("skipped")
    if isinstance(skipped, dict):
        kept_entries = {
            key: value for key, value in skipped.items() if isinstance(key, str)
        }
        dropped_keys = len(skipped) - len(kept_entries)
        if dropped_keys:
            plan["skipped"] = kept_entries
            _record_dropped(
                report,
                "skipped",
                f"{dropped_keys} non-string ke{'y' if dropped_keys == 1 else 'ys'}",
            )


def _ensure_meta_container_shapes(
    plan: dict[str, Any], report: RepairReport | None
) -> None:
    """Replace a corrupt guarded meta container value with its shape's default.

    Both the canonical ``epic_triage_meta`` and its pre-v6 spelling
    ``epic_synthesis_meta`` are guarded: the ladder folds the legacy
    container into the canonical one, so a corrupt legacy container is the
    same loss as a corrupt canonical one. The guarded keys are
    ``_META_CONTAINER_SHAPES`` — the id lists, plus the ``triage_stages``/
    ``synthesis_stages`` stage maps the fold unions — so a repair the fold
    would perform silently is performed and recorded here first.

    The entry filter below only repairs what is INSIDE a list, so a container
    that is not a list at all (``"triaged_ids": null``) survived the load
    untouched. The readers then hash or iterate that container raw —
    ``set(meta.get("triaged_ids", []))`` (``policy/stale.py``,
    ``sync/triage.py``, ``sync/triage_start_policy.py``, ``triage/prompt.py``)
    and ``for issue_id in meta.get("dismissed_ids", [])``
    (``triage/prompt.py``, ``refresh_lifecycle.py``) — and ``TypeError`` is
    not in ``PLAN_LOAD_EXCEPTIONS``. The crash therefore came AFTER the load,
    with no degraded or backup fallback: a raw traceback for ``plan queue``,
    the post-scan reconcile and every triage command.

    A present-but-wrong container is a loss, so it is recorded like every
    other container repair in this file; an absent key is a default, not a
    loss, and stays absent. Nothing is invented: the container becomes the
    shape's empty default and no entry is fabricated for it.
    """
    for container in _META_CONTAINERS:
        meta = plan.get(container)
        if not isinstance(meta, dict):
            continue
        for key, shape in _META_CONTAINER_SHAPES.items():
            if key not in meta:
                continue
            value = meta[key]
            if isinstance(value, shape):
                continue
            meta[key] = shape()
            if report is not None:
                report.replaced[f"{container}[{key}]"] = discarded_shape(value)

def _drop_non_string_meta_ids(
    plan: dict[str, Any], report: RepairReport | None
) -> None:
    """Filter the triage bookkeeping id lists nested under the meta containers.

    Both ``epic_triage_meta`` and its pre-v6 spelling ``epic_synthesis_meta``
    are filtered — the legacy container is folded into the canonical one by
    the ladder, so a junk entry in it reaches the same raw readers.

    Same failure class as the top-level id lists, one level down: readers do
    ``set(meta.get("triaged_ids", []))`` raw (``policy/stale.py``,
    ``sync/triage.py``, ``sync/triage_start_policy.py``, ``triage/prompt.py``),
    so one object in the list crashes ``status``/``next`` *after* the plan
    loaded clean. ``protected_review_issue_ids`` and
    ``active_triage_issue_ids`` are deliberately NOT filtered:
    ``protection_state_from_meta`` / the frozen-scope validator reject a
    corrupt value whole so the gate fails closed, and filtering would turn
    "unreadable" into a healthy empty set that protects/scopes nothing.
    The lists here are bookkeeping whose readers already treat an
    unusable entry as "not an id"; their CONTAINERS are repaired by
    ``_ensure_meta_container_shapes``, which runs first.
    """
    for container in _META_CONTAINERS:
        meta = plan.get(container)
        if not isinstance(meta, dict):
            continue
        for key in _META_ID_LISTS:
            _filter_string_entries(
                meta,
                key,
                report=report,
                report_key=f"{container}[{key}]",
            )


def _drop_non_object_meta_values(
    plan: dict[str, Any], report: RepairReport | None
) -> None:
    """Drop non-object values from the meta mappings readers dereference.

    Same failure class as ``_drop_non_object_entries``, one level down:
    ``validate_organize_against_dispositions``, ``stage_queue`` and the
    triage confirmations call ``disp.get(...)`` on every
    ``issue_dispositions`` value, so one string value crashes triage
    *after* a clean load. A corrupt entry is unusable by every reader, so
    it is dropped and recorded rather than allowed to discard the plan.
    """
    for container in _META_CONTAINERS:
        meta = plan.get(container)
        if not isinstance(meta, dict):
            continue
        for key in _META_OBJECT_VALUE_MAPS:
            entries = meta.get(key)
            if not isinstance(entries, dict):
                continue
            kept = {
                name: value
                for name, value in entries.items()
                if isinstance(value, dict)
            }
            dropped = len(entries) - len(kept)
            if not dropped:
                continue
            meta[key] = kept
            _record_dropped(
                report,
                f"{container}[{key}]",
                f"{dropped} non-object entr{'y' if dropped == 1 else 'ies'}",
            )


def ensure_container_types(
    plan: dict[str, Any], *, report: RepairReport | None = None
) -> RepairReport:
    """Normalize top-level container keys onto their runtime shapes.

    Returns a :class:`RepairReport` recording every container it replaced:
    a shape repair that is not recorded is a silent wipe, and the plan load
    path warns and preserves a pre-repair copy only when the report says
    something changed. Callers that ignore the return value get the repair
    without the report.

    The containers nested under the epic meta records are repaired too: a
    guarded key whose value has the wrong shape is replaced with that
    shape's empty default and the replacement is recorded (see
    ``_ensure_meta_container_shapes``).
    """
    repairs = report if report is not None else RepairReport()
    for key, expected_type, default_factory in _TOP_LEVEL_CONTAINERS:
        _ensure_container(
            plan, key, expected_type, default_factory, report=repairs
        )
    _ensure_legacy_dict_containers(plan, repairs)
    rename_key(
        plan["epic_triage_meta"],
        "finding_snapshot_hash",
        "issue_snapshot_hash",
        promote_falsy=True,
    )
    rename_key(plan, "uncommitted_findings", "uncommitted_issues", promote_falsy=True)
    _ensure_container(
        plan, "uncommitted_issues", list, list, report=repairs
    )
    _clear_reestablished_protection_marker(plan)
    if "commit_tracking_branch" not in plan:
        plan["commit_tracking_branch"] = None
    _drop_non_string_ids(plan, repairs)
    _ensure_meta_container_shapes(plan, repairs)
    _drop_non_string_meta_ids(plan, repairs)
    _drop_non_object_entries(plan, repairs)
    _drop_non_object_meta_values(plan, repairs)
    _drop_non_object_overrides(plan, repairs)
    _drop_retired_subjective_ids(plan, repairs)
    return repairs


def _normalize_cluster_issue_id(raw_id: object) -> str | None:
    if not isinstance(raw_id, str):
        return None
    issue_id = raw_id.strip()
    if not issue_id:
        return None
    if _HEX_SUFFIX_RE.fullmatch(issue_id):
        return None
    if issue_id.startswith("review::") or issue_id.startswith("concerns::"):
        parts = issue_id.split("::")
        if len(parts) >= 2 and _HEX_SUFFIX_RE.fullmatch(parts[-1]):
            return "::".join(parts[:-1])
    return issue_id


def _override_cluster_members(plan: dict[str, Any]) -> dict[str, list[str]]:
    members: dict[str, list[str]] = {}
    seen_by_cluster: dict[str, set[str]] = {}
    overrides = coerce_mapping(plan.get("overrides"))

    for issue_id, override in overrides.items():
        normalized_issue_id = _normalize_cluster_issue_id(issue_id)
        if normalized_issue_id is None or not isinstance(override, dict):
            continue
        cluster_name = override.get("cluster")
        if not isinstance(cluster_name, str) or not cluster_name.strip():
            continue
        cluster_name = cluster_name.strip()
        bucket = members.setdefault(cluster_name, [])
        seen = seen_by_cluster.setdefault(cluster_name, set())
        if normalized_issue_id in seen:
            continue
        seen.add(normalized_issue_id)
        bucket.append(normalized_issue_id)
    return members


def _execution_log_cluster_members(
    plan: dict[str, Any],
) -> tuple[dict[str, list[str]], dict[str, str], dict[str, set[str]]]:
    members: dict[str, list[str]] = {}
    hash_lookup: dict[str, str] = {}
    removed_members: dict[str, set[str]] = {}

    for entry in coerce_sequence(plan.get("execution_log")):
        cluster_entry = _execution_log_cluster_entry(entry)
        if cluster_entry is None:
            continue
        cluster_name, action, normalized_issue_ids = cluster_entry
        if action == "cluster_delete":
            members.pop(cluster_name, None)
            removed_members.pop(cluster_name, None)
            continue
        if not normalized_issue_ids:
            continue
        _apply_execution_log_cluster_action(
            members,
            hash_lookup,
            removed_members,
            cluster_name=cluster_name,
            action=action,
            issue_ids=normalized_issue_ids,
        )

    return members, hash_lookup, removed_members


def _execution_log_cluster_entry(
    entry: object,
) -> tuple[str, object, list[str]] | None:
    if not isinstance(entry, dict):
        return None
    cluster_name = entry.get("cluster_name")
    if not isinstance(cluster_name, str) or not cluster_name.strip():
        return None
    return (
        cluster_name.strip(),
        entry.get("action"),
        _normalized_execution_log_issue_ids(entry),
    )


def _normalized_execution_log_issue_ids(entry: dict[str, Any]) -> list[str]:
    return [
        issue_id
        for raw_id in coerce_sequence(entry.get("issue_ids"))
        if (issue_id := _normalize_cluster_issue_id(raw_id)) is not None
    ]


def _apply_execution_log_cluster_action(
    members: dict[str, list[str]],
    hash_lookup: dict[str, str],
    removed_members: dict[str, set[str]],
    *,
    cluster_name: str,
    action: object,
    issue_ids: list[str],
) -> None:
    if action == "cluster_remove":
        removed_members.setdefault(cluster_name, set()).update(issue_ids)
        bucket = members.get(cluster_name, [])
        if bucket:
            remove_set = set(issue_ids)
            members[cluster_name] = [
                issue_id for issue_id in bucket if issue_id not in remove_set
            ]
        return
    if action in {"cluster_add", "cluster_create", "cluster_update"}:
        removed_members.get(cluster_name, set()).difference_update(issue_ids)
        _append_execution_log_members(
            members,
            hash_lookup,
            cluster_name=cluster_name,
            issue_ids=issue_ids,
        )


def _append_execution_log_members(
    members: dict[str, list[str]],
    hash_lookup: dict[str, str],
    *,
    cluster_name: str,
    issue_ids: list[str],
) -> None:
    bucket = members.setdefault(cluster_name, [])
    seen = set(bucket)
    for issue_id in issue_ids:
        if issue_id in seen:
            continue
        seen.add(issue_id)
        bucket.append(issue_id)
        _record_execution_log_hash(hash_lookup, issue_id)


def _record_execution_log_hash(hash_lookup: dict[str, str], issue_id: str) -> None:
    parts = issue_id.split("::")
    if parts and _HEX_SUFFIX_RE.fullmatch(parts[-1]):
        hash_lookup[parts[-1]] = issue_id


def _drop_non_object_action_steps(
    cluster: dict[str, Any], cluster_name: object, report: RepairReport | None
) -> None:
    """Drop ``action_steps`` entries no step reader can address.

    Every step renderer dereferences the entry (``print_step`` does
    ``step.get("done")``, the next/dashboard views do ``step.get("title")``),
    so a number or ``null`` in the list crashes ``plan cluster show`` even
    though the plan itself loaded. ``str`` is kept deliberately: the v7→v8
    ladder converts legacy text steps into ``{"title": ...}`` *after* this
    normalizer runs, so dropping them here would destroy the only copy.
    """
    steps = cluster.get("action_steps")
    if not isinstance(steps, list):
        return
    kept = [step for step in steps if isinstance(step, (dict, str))]
    dropped = len(steps) - len(kept)
    if not dropped:
        return
    cluster["action_steps"] = kept
    _record_dropped(
        report,
        f"clusters[{safe_display(cluster_name, limit=0)}].action_steps",
        f"{dropped} non-object step{'s' if dropped != 1 else ''}",
    )


def normalize_cluster_defaults(
    plan: dict[str, Any], *, report: RepairReport | None = None
) -> None:
    """Recover cluster memberships and normalize runtime defaults.

    Superseded ids are excluded from every membership source (current
    issue_ids, execution-log recovery, and override pointers): a scan that
    superseded an id already recorded the disposition, and log replay must
    never resurrect it. Skipped ids keep membership — skipping retains
    cluster ownership deliberately; only supersession strips it.
    """
    recovered_members, hash_lookup, removed_members = _execution_log_cluster_members(
        plan
    )
    override_members = _override_cluster_members(plan)
    superseded_ids = {
        fid for fid in coerce_mapping(plan.get("superseded"))
        if isinstance(fid, str) and fid
    }

    for name, cluster in plan["clusters"].items():
        if not isinstance(cluster, dict):
            continue
        _drop_non_object_action_steps(cluster, name, report)
        if not isinstance(cluster.get("issue_ids"), list):
            if "issue_ids" in cluster:
                if report is not None:
                    report.replaced[f"clusters[{safe_display(name, limit=0)}].issue_ids"] = discarded_shape(
                        cluster.get("issue_ids")
                    )
                if cluster.get("user_modified"):
                    cluster["issue_ids_corrupt"] = type(cluster.get("issue_ids")).__name__
            cluster["issue_ids"] = []
        elif cluster["issue_ids"]:
            cluster.pop("issue_ids_corrupt", None)
        cluster_name = cluster.get("name")
        removed_issue_ids = (
            removed_members.get(cluster_name, set())
            if isinstance(cluster_name, str)
            else set()
        )
        cluster["issue_ids"] = _normalized_cluster_issue_ids(
            cluster,
            recovered_members=recovered_members,
            override_members=override_members,
            hash_lookup=hash_lookup,
            removed_issue_ids=removed_issue_ids,
            excluded_issue_ids=superseded_ids,
        )
        cluster.setdefault("auto", False)
        cluster.setdefault("cluster_key", "")
        cluster.setdefault("action", None)
        cluster.setdefault("user_modified", False)
        normalize_cluster_semantics(cluster)


def _append_normalized_issue_id(
    raw_id: object,
    *,
    normalized_issue_ids: list[str],
    seen: set[str],
    hash_lookup: dict[str, str],
    removed_issue_ids: set[str],
    excluded_issue_ids: set[str] | None = None,
) -> None:
    issue_id = _normalize_cluster_issue_id(raw_id)
    if (
        issue_id is None
        and isinstance(raw_id, str)
        and _HEX_SUFFIX_RE.fullmatch(raw_id)
    ):
        issue_id = hash_lookup.get(raw_id)
    if (
        issue_id is None
        or issue_id in removed_issue_ids
        or (excluded_issue_ids is not None and issue_id in excluded_issue_ids)
        or issue_id in seen
    ):
        return
    seen.add(issue_id)
    normalized_issue_ids.append(issue_id)


def _iter_cluster_raw_issue_ids(
    cluster: dict[str, Any],
    *,
    recovered_members: dict[str, list[str]],
    override_members: dict[str, list[str]],
) -> list[object]:
    raw_issue_ids: list[object] = list(coerce_sequence(cluster.get("issue_ids")))

    cluster_name = cluster.get("name")
    if isinstance(cluster_name, str):
        raw_issue_ids.extend(recovered_members.get(cluster_name, []))
        raw_issue_ids.extend(override_members.get(cluster_name, []))
    return raw_issue_ids


def _normalized_cluster_issue_ids(
    cluster: dict[str, Any],
    *,
    recovered_members: dict[str, list[str]],
    override_members: dict[str, list[str]],
    hash_lookup: dict[str, str],
    removed_issue_ids: set[str],
    excluded_issue_ids: set[str] | None = None,
) -> list[str]:
    normalized_issue_ids: list[str] = []
    seen: set[str] = set()
    for raw_id in _iter_cluster_raw_issue_ids(
        cluster,
        recovered_members=recovered_members,
        override_members=override_members,
    ):
        _append_normalized_issue_id(
            raw_id,
            normalized_issue_ids=normalized_issue_ids,
            seen=seen,
            hash_lookup=hash_lookup,
            removed_issue_ids=removed_issue_ids,
            excluded_issue_ids=excluded_issue_ids,
        )
    return normalized_issue_ids


__all__ = [
    "ensure_container_types",
    "normalize_cluster_defaults",
]
