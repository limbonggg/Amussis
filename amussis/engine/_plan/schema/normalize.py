"""Stable normalization helpers for loaded plan payloads."""

from __future__ import annotations

import re
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence, rename_key
from amussis.engine._plan.cluster_semantics import normalize_cluster_semantics
from amussis.engine._plan.triage.protection import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
)
from amussis.base.output.terminal import safe_display
from amussis.base.repair import RepairReport, discarded_shape

_HEX_SUFFIX_RE = re.compile(r"^[0-9a-f]{8}$")


#: Top-level containers and the runtime shape each must have. One table so
#: the repair and its report can never disagree about which keys are guarded.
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

#: Lists whose entries readers address via ``entry.get(...)``: a non-object
#: entry crashes every one of those readers.
_OBJECT_ENTRY_LOGS = ("execution_log", "commit_log")

#: Mappings whose values readers address via ``value.get(...)``: a non-object
#: value crashes every one of those readers. ``overrides`` has its own
#: dedicated repair because its values have a second, nested contract.
#: ``skipped`` belongs here for a sharper reason: ``validate_plan`` rejects a
#: non-object skip value, and a rejected plan is discarded wholesale, so one
#: junk skip value used to cost the queue, the clusters and the logs. Dropped
#: here, it costs exactly one entry, like the same corruption in ``clusters``.
_OBJECT_VALUE_MAPS = ("clusters", "superseded", "skipped")

#: Lists of issue identifiers. Entries are hashed (``set(queue_order)`` in
#: ``validate_plan``) and startswith-checked (``migrate_synthesis_to_triage``
#: for ``queue_order``, ``migrate_deferred_to_skipped`` hashes ``deferred``),
#: and neither ``TypeError`` nor ``AttributeError`` is in
#: ``PLAN_LOAD_EXCEPTIONS``: one object or number in an id list turned a
#: parseable plan into a raw traceback for ``status``/``next``/``scan``.
_ID_LISTS = ("queue_order", "deferred", "promoted_ids", "uncommitted_issues")

#: Id lists nested under ``epic_triage_meta`` that readers hash with a bare
#: ``set(...)``. ``protected_review_issue_ids`` is excluded on purpose — see
#: ``_drop_non_string_meta_ids``. ``synthesized_ids`` is the pre-v6 alias the
#: ladder renames to ``triaged_ids`` *after* this normalizer runs, so it is
#: filtered here under its legacy name as well. Each of these is a CONTAINER
#: the readers index raw, so a container that is not a list is replaced with
#: ``[]`` before its entries are filtered — see
#: ``_ensure_meta_container_shapes``.
_META_ID_LISTS = (
    "triaged_ids",
    "synthesized_ids",
    "active_triage_issue_ids",
    "dismissed_ids",
    "undispositioned_issue_ids",
)

#: The triage bookkeeping container and its pre-v6 spelling. The ladder folds
#: the legacy container into the canonical one, so a corrupt legacy container
#: is a loss exactly like a corrupt canonical one — but the fold runs AFTER
#: this normalizer's last pass inside the ladder, and the repair it performs
#: there is not reported to the load path. Guarding the legacy container HERE
#: is what makes that loss visible: the load records it, warns, and keeps a
#: pre-repair copy, instead of the corrupt value vanishing silently.
_META_CONTAINERS = ("epic_triage_meta", "epic_synthesis_meta")

#: The container shape each guarded meta key must have — one table shared
#: with the ladder's fold (``helpers._merge_epic_triage_meta``) so the repair
#: and the fold can never disagree about which keys are guarded. The id
#: lists come from ``_META_ID_LISTS``; ``triage_stages`` and its pre-v6
#: spelling ``synthesis_stages`` are the stage maps the fold unions.
_META_CONTAINER_SHAPES: dict[str, type] = {
    **{key: list for key in _META_ID_LISTS},
    "triage_stages": dict,
    "synthesis_stages": dict,
}

#: Legacy top-level containers the ladder consumes by popping them (the
#: ``epics``->``clusters`` migration and the epic-meta fold). Unlike
#: ``_TOP_LEVEL_CONTAINERS`` they are never created — an absent key is a
#: default, not a loss — but a PRESENT non-dict is corruption the ladder
#: discards without a word: both migrations read only dicts, so
#: ``{"epics": 42}`` or ``{"epic_synthesis_meta": 42}`` used to vanish
#: silently. They are repaired and recorded here like every other container,
#: minus the canonical meta's protection marker, which guards only
#: ``epic_triage_meta``'s own record.
_LEGACY_DICT_CONTAINERS = ("epics", "epic_synthesis_meta")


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
        # The whole meta is unrecoverable: bracket-access readers still need
        # a dict, so replace it, but keep durable evidence at plan top level
        # so the protection gate fails closed (see
        # ``triage.protection.protection_state``).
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
        # A dict ``epics`` maps names to epic records the migration copies
        # into ``clusters``; it skips non-object entries on sight, so filter
        # them here where the drop is recorded — same repair
        # ``_drop_non_object_entries`` performs for the sibling containers.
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
    loaded clean. ``protected_review_issue_ids`` is deliberately NOT filtered:
    ``protection_state_from_meta`` rejects a mixed protection list whole so the
    gate fails closed, and filtering would turn "unreadable" into a healthy
    empty set that protects nothing. The five lists here are bookkeeping whose
    readers already treat an unusable entry as "not an id"; their CONTAINERS
    are repaired by ``_ensure_meta_container_shapes``, which runs first.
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
    # Both canonical values are a string and a list: emptiness carries no
    # data, so a partially-migrated plan's legacy value is the only copy.
    rename_key(
        plan["epic_triage_meta"],
        "finding_snapshot_hash",
        "issue_snapshot_hash",
        promote_falsy=True,
    )
    rename_key(plan, "uncommitted_findings", "uncommitted_issues", promote_falsy=True)
    # The rename above can land a corrupt legacy value into a guarded
    # container AFTER the loop above already shape-checked it — re-check the
    # landing slot here so the repair is recorded in this pass instead of
    # inside the version ladder, whose report callers may discard.
    _ensure_container(
        plan, "uncommitted_issues", list, list, report=repairs
    )
    _clear_reestablished_protection_marker(plan)
    if "commit_tracking_branch" not in plan:
        plan["commit_tracking_branch"] = None
    # Keys before values: a skip entry with a non-string key is counted once
    # (as a key) instead of being counted again by the value-map filter.
    _drop_non_string_ids(plan, repairs)
    _ensure_meta_container_shapes(plan, repairs)
    _drop_non_string_meta_ids(plan, repairs)
    _drop_non_object_entries(plan, repairs)
    _drop_non_object_overrides(plan, repairs)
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
    if not isinstance(overrides, dict):
        return members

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
    """Recover cluster memberships and normalize runtime defaults."""
    recovered_members, hash_lookup, removed_members = _execution_log_cluster_members(
        plan
    )
    override_members = _override_cluster_members(plan)

    for name, cluster in plan["clusters"].items():
        if not isinstance(cluster, dict):
            continue
        _drop_non_object_action_steps(cluster, name, report)
        if not isinstance(cluster.get("issue_ids"), list):
            if "issue_ids" in cluster:
                # Present-but-corrupt membership on a user cluster: the
                # cluster is the only record of what the user grouped, so
                # keep a durable marker. ``prune_stale_clusters`` preserves
                # user_modified clusters carrying it (it deletes a
                # *genuinely* empty list) and the marker clears once a
                # non-empty list is normalized. An absent key is a default,
                # not a loss — no report, no marker.
                if report is not None:
                    report.replaced[f"clusters[{safe_display(name, limit=0)}].issue_ids"] = discarded_shape(
                        cluster.get("issue_ids")
                    )
                if cluster.get("user_modified"):
                    cluster["issue_ids_corrupt"] = type(cluster.get("issue_ids")).__name__
            cluster["issue_ids"] = []
        elif cluster["issue_ids"]:
            # A real membership list supersedes any stale corruption marker.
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
) -> None:
    issue_id = _normalize_cluster_issue_id(raw_id)
    if (
        issue_id is None
        and isinstance(raw_id, str)
        and _HEX_SUFFIX_RE.fullmatch(raw_id)
    ):
        issue_id = hash_lookup.get(raw_id)
    if issue_id is None or issue_id in removed_issue_ids or issue_id in seen:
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
        )
    return normalized_issue_ids


__all__ = [
    "ensure_container_types",
    "normalize_cluster_defaults",
]
