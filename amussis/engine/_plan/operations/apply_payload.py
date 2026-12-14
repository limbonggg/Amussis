"""Bulk payload materialization for the plan-apply door.

Owns the version-1 external payload contract and its materialization
through the existing cluster/queue operations. The payload only ever
reorganizes plan placement and cluster membership: nothing here
completes work (absence from the payload leaves an item untouched), and
no triage-completion side effects run. Completion authority stays with
the explicit resolve/skip/reopen doors.

Exit-code mapping is fixed by the callers of this module:

* malformed payloads (bad ``schema_version``, unknown action, unknown
  plan id, shape violations) raise :class:`UsageError` (exit 2);
* well-formed but refused payloads (synthetic ids, protected review
  items, durable-skip refusals from the queue move) raise
  :class:`PlanGateBlockedError` (exit 3).

Reconcile contract: ``reconcile_plan`` needs a state document and a
target strict score, neither of which a plan-only ``mutate_plan``
transaction holds. Callers that run this inside a state+plan
transaction pass both (``state=``/``target_strict=``) and reconcile
runs exactly once after materialization. Callers that omit both get
pure materialization with no reconcile — fabricating an empty state
to satisfy the signature would let reconcile sync subjective
dimensions, auto-cluster at an empty-queue boundary, and inject
workflow gates the payload never asked for. Supplying exactly one of
the pair is a caller error. ``repo_root`` is the caller-supplied
project root (never the cwd); the version-1 payload carries no
step/effort fields, so no path resolution happens yet.

Defer parity (``apply_defer``): a bulk defer (>5 items) requires
``confirm: true`` + ``reason`` on every defer action; defer+cluster
on one id is refused pre-materialization; and a deferral lands as a
temporary skip stamped at the current scan, flipping the state work
item to ``deferred`` when the caller supplies state.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.engine._plan.operations.apply_defer import (
    DeferDetails,
    finalize_deferred,
    materialize_defer,
    refuse_bulk_defer,
    refuse_defer_cluster_conflict,
)
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.operations.cluster_ops import add_to_cluster, create_cluster
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.queue import move_items
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine._plan.triage.protection import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import FORBIDDEN_CALLER_EVIDENCE_FIELDS

APPLY_PAYLOAD_SCHEMA_VERSION = 1
APPLY_ACTIONS = ("cluster", "defer", "queue")

# Completes nothing: verdict/status/evidence fields smuggle a completion
# past resolve/skip — rejected as shape violations, never materialized.
FORBIDDEN_PAYLOAD_FIELDS = frozenset(
    FORBIDDEN_CALLER_EVIDENCE_FIELDS | {"verdict", "verdict_reason", "status"}
)


def _forbidden_violations(where: str, mapping: Mapping[str, Any]) -> list[str]:
    return [
        f"{where}.{field} is not accepted: plan apply completes nothing; use `plan resolve --verdict <fixed|false_positive> --verdict-reason strict-is-corroborated` or `plan skip --false-positive`."
        for field in sorted(mapping.keys() & FORBIDDEN_PAYLOAD_FIELDS)
    ]


_RESERVED_CLUSTER_PREFIXES = ("auto/", "epic/")


def validate_apply_payload(payload: Mapping[str, Any]) -> list[str]:
    """Return every schema violation in *payload* (empty when valid).

    Pure shape validation: no plan access, no mutation. Callers raise
    once with the full list so an operator can fix every problem in a
    single pass.
    """
    violations: list[str] = []
    # Routed through ``object``: the annotation says Mapping, but a
    # JSON document can still be a list or a scalar at runtime.
    candidate: object = payload
    if not isinstance(candidate, Mapping):
        return ["payload must be an object"]
    payload = cast(Mapping[str, Any], candidate)

    version = payload.get("schema_version")
    if isinstance(version, bool) or version != APPLY_PAYLOAD_SCHEMA_VERSION:
        violations.append(
            f"schema_version must be {APPLY_PAYLOAD_SCHEMA_VERSION}, got {version!r}"
        )

    violations += _forbidden_violations("payload", payload)

    actions = payload.get("actions")
    if not isinstance(actions, list):
        violations.append("actions must be a list of action objects")
        return violations

    for index, entry in enumerate(actions):
        where = f"actions[{index}]"
        if not isinstance(entry, dict):
            violations.append(f"{where} must be an object")
            continue
        action = entry.get("action")
        if action not in APPLY_ACTIONS:
            violations.append(
                f"{where}.action is unknown: {action!r} "
                f"(expected one of {list(APPLY_ACTIONS)})"
            )
        violations += _forbidden_violations(where, entry)
        _validate_ids(entry, where, violations)
        if action == "cluster":
            _validate_cluster_fields(entry, where, violations)
        elif action == "queue":
            if entry.get("position") != "top":
                violations.append(
                    f'{where}.position must be "top", got {entry.get("position")!r}'
                )
        elif action == "defer":
            _validate_optional_string(entry, "note", where, violations)
            _validate_optional_string(entry, "reason", where, violations)
            _validate_optional_string(entry, "attestation", where, violations)
            if "confirm" in entry and not isinstance(entry["confirm"], bool):
                violations.append(
                    f"{where}.confirm must be a boolean, got {entry['confirm']!r}"
                )
    return violations


def _validate_ids(entry: dict[str, Any], where: str, violations: list[str]) -> None:
    ids = entry.get("ids")
    if not isinstance(ids, list) or not ids:
        violations.append(f"{where}.ids must be a non-empty list of plan ids")
        return
    for position, issue_id in enumerate(ids):
        if not isinstance(issue_id, str) or not issue_id.strip():
            violations.append(
                f"{where}.ids[{position}] must be a non-empty string, got {issue_id!r}"
            )


def _validate_cluster_fields(
    entry: dict[str, Any], where: str, violations: list[str]
) -> None:
    cluster = entry.get("cluster")
    if not isinstance(cluster, str) or not cluster.strip():
        violations.append(f"{where}.cluster must be a non-empty string")
    _validate_optional_string(entry, "attestation", where, violations)


def _validate_optional_string(
    entry: dict[str, Any],
    field: str,
    where: str,
    violations: list[str],
) -> None:
    if field in entry and not isinstance(entry[field], str):
        violations.append(f"{where}.{field} must be a string, got {entry[field]!r}")


def _known_plan_ids(plan: PlanModel) -> set[str]:
    known: set[str] = set()
    known.update(
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
    )
    known.update(str(issue_id) for issue_id in coerce_mapping(plan.get("skipped")))
    known.update(
        issue_id
        for issue_id in coerce_sequence(plan.get("deferred"))
        if isinstance(issue_id, str)
    )
    for cluster in coerce_mapping(plan.get("clusters")).values():
        known.update(cluster_issue_ids(coerce_mapping(cluster)))
    return known


def _targeted_ids(actions: list[dict[str, Any]]) -> list[str]:
    targeted: list[str] = []
    seen: set[str] = set()
    for entry in actions:
        for issue_id in cast(list[str], entry["ids"]):
            if issue_id not in seen:
                seen.add(issue_id)
                targeted.append(issue_id)
    return targeted


def _refuse_unmaterializable(plan: PlanModel, actions: list[dict[str, Any]]) -> None:
    """Resolve every targeted id before anything is mutated.

    Unknown ids are usage errors; synthetic ids and protected review
    items are well-formed requests a gate refuses. All checks run
    before materialization, so a refusal never leaves a half-applied
    payload behind (the enclosing transaction discards it either way).
    """
    targeted = _targeted_ids(actions)
    unknown = [
        issue_id for issue_id in targeted if issue_id not in _known_plan_ids(plan)
    ]
    if unknown:
        raise UsageError("Unknown plan id(s) in apply payload: " + ", ".join(unknown))

    synthetic = [issue_id for issue_id in targeted if is_synthetic_id(issue_id)]
    if synthetic:
        raise PlanGateBlockedError(
            "Cannot apply payload action(s) to synthetic id(s): "
            + ", ".join(synthetic)
            + ". Synthetic queue work is owned by its lifecycle door, "
            "not by a bulk payload."
        )

    try:
        protected_ids = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Protected review holds are unreadable; nothing was applied. "
            + protection_refusal_detail(exc.detail)
        ) from exc
    protected = [issue_id for issue_id in targeted if issue_id in protected_ids]
    if protected:
        raise PlanGateBlockedError(
            "Cannot apply payload action(s) to protected review item(s): "
            + ", ".join(protected)
            + ". Protected review items are outside bulk organization."
        )

    refuse_bulk_defer(actions)
    refuse_defer_cluster_conflict(actions)

    # A queue action promises placement at the top, but the queue move
    # silently filters durable skips (wontfix/false_positive): the id
    # would stay skipped while the summary claimed it applied. A defer
    # would silently downgrade the durable disposition to temporary.
    # Refuse the whole payload instead (mirrors
    # queue._is_durable_skip_entry).
    skipped_map = coerce_mapping(plan.get("skipped"))
    durable: list[str] = []
    for entry in actions:
        if entry.get("action") not in ("queue", "defer"):
            continue
        for issue_id in cast(list[str], entry["ids"]):
            skip_entry = coerce_mapping(skipped_map.get(issue_id))
            if (
                skip_kind_state_status(str(skip_entry.get("kind", "")))
                in ("wontfix", "false_positive")
                and issue_id not in durable
            ):
                durable.append(issue_id)
    if durable:
        raise PlanGateBlockedError(
            "Cannot queue or defer durable-skipped id(s) in apply payload: "
            + ", ".join(durable)
            + ". A durable skip is deliberate judgment; reopen it "
            "with `plan unskip --force` before queueing or deferring it."
        )

    existing = coerce_mapping(plan.get("clusters"))
    reserved = [
        str(entry["cluster"])
        for entry in actions
        if entry.get("action") == "cluster"
        and str(entry.get("cluster", "")).startswith(_RESERVED_CLUSTER_PREFIXES)
        and str(entry.get("cluster", "")) not in existing
    ]
    if reserved:
        raise UsageError(
            "Cluster name(s) use a reserved prefix in apply payload: "
            + ", ".join(sorted(set(reserved)))
        )


def _materialize_cluster(plan: PlanModel, entry: dict[str, Any]) -> None:
    name = str(entry["cluster"])
    ids = cast(list[str], entry["ids"])
    if name not in coerce_mapping(plan.get("clusters")):
        try:
            create_cluster(plan, name)
        except ValueError as exc:
            raise UsageError(str(exc)) from exc
    add_to_cluster(plan, name, list(ids))
    attestation = entry.get("attestation")
    if attestation is not None:
        append_log_entry(
            plan,
            "apply_cluster",
            issue_ids=list(ids),
            cluster_name=name,
            note=str(attestation),
        )


def _materialize_queue(
    plan: PlanModel,
    entry: dict[str, Any],
    pending_deferred: list[str],
    deferred_details: DeferDetails,
) -> None:
    ids = cast(list[str], entry["ids"])
    try:
        move_items(plan, list(ids), "top")
    except ValueError as exc:
        raise PlanGateBlockedError(str(exc)) from exc
    queued = {
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
    }
    for issue_id in ids:
        if issue_id in queued and issue_id in pending_deferred:
            pending_deferred.remove(issue_id)
        if issue_id in queued:
            deferred_details.pop(issue_id, None)
    plan["deferred"] = []


def _call_reconcile_once(
    plan: PlanModel, state: StateModel, target_strict: float
) -> None:
    """Invoke the lazy sync-layer reconcile export exactly once.

    The import stays local so loading this module never pulls the sync
    stack. The sync package's lazy export re-reads the pipeline
    module's ``reconcile_plan`` attribute on each access, so the
    monkeypatch seam is ``_plan.sync.pipeline.reconcile_plan``.
    """
    from amussis.engine._plan.sync import reconcile_plan

    reconcile_plan(plan, state, target_strict=target_strict)


def apply_plan_payload(
    plan: PlanModel,
    payload: Mapping[str, Any],
    *,
    repo_root: Path,
    state: StateModel | None = None,
    target_strict: float | None = None,
) -> dict[str, Any]:
    """Materialize a validated apply payload into *plan* in place.

    Designed as the body of a single ``mutate_plan`` transaction: it
    must not call another write door. Actions materialize sequentially
    through the existing cluster/queue operations; the returned
    summary counts applied *actions* per kind plus the total. A
    ``mutate_plan`` callable must capture that summary in a closure
    and return ``None``: ``mutate_plan`` treats any dict return as a
    replacement plan document and refuses dicts without
    ``queue_order``.

    ``state``/``target_strict`` are optional together: supplied, the
    sync-layer reconcile runs exactly once after materialization;
    omitted, materialization is pure (see the module docstring).
    ``repo_root`` is accepted for the caller-supplied project root;
    version 1 has no step/effort fields to resolve against it.
    """
    # Version-1 payloads carry no paths or efforts to resolve; the
    # parameter pins the caller-supplied root for later versions.
    _ = repo_root
    if (state is None) != (target_strict is None):
        raise UsageError(
            "state and target_strict must be supplied together to "
            "reconcile after apply, or both omitted"
        )
    violations = validate_apply_payload(payload)
    if violations:
        raise UsageError("Invalid apply payload: " + "; ".join(violations))

    actions = cast(list[dict[str, Any]], payload["actions"])
    _refuse_unmaterializable(plan, actions)

    # Seed pending deferrals with whatever the loaded document already
    # carries, before ensure_plan_defaults migrates that list into
    # temporary skips: ids absent from this payload stay deferred.
    pending_deferred: list[str] = [
        issue_id
        for issue_id in coerce_sequence(plan.get("deferred"))
        if isinstance(issue_id, str)
    ]
    deferred_details: DeferDetails = {}
    ensure_plan_defaults(plan)
    counts: dict[str, int] = {name: 0 for name in APPLY_ACTIONS}
    for entry in actions:
        kind = str(entry["action"])
        if kind == "cluster":
            _materialize_cluster(plan, entry)
        elif kind == "defer":
            materialize_defer(plan, entry, pending_deferred, deferred_details)
        else:
            _materialize_queue(plan, entry, pending_deferred, deferred_details)
        counts[kind] += 1

    queued_final = {
        issue_id
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
    }
    # Payload deferrals land as temporary skips (stamped at the
    # current scan, preserving existing entry text, and flipping
    # state when supplied — see apply_defer); pre-existing ids ride
    # the deferred list to the save-time migration.
    finalize_deferred(
        plan,
        pending_deferred,
        deferred_details,
        queued_final=queued_final,
        state=state,
    )
    plan["deferred"] = [
        issue_id for issue_id in pending_deferred if issue_id not in queued_final
    ]

    if state is not None and target_strict is not None:
        _call_reconcile_once(plan, state, target_strict)

    return {"applied": sum(counts.values()), "actions": counts}


def payload_schema_document() -> dict[str, Any]:
    """Return the machine-readable version-1 payload shape.

    Emitted verbatim by the ``plan schema`` surface so producers can
    build payloads without reading this module.
    """
    return {
        "schema_version": APPLY_PAYLOAD_SCHEMA_VERSION,
        "actions": list(APPLY_ACTIONS),
        "payload": {
            "schema_version": APPLY_PAYLOAD_SCHEMA_VERSION,
            "actions": [
                {
                    "action": "cluster",
                    "ids": ["<plan id>"],
                    "cluster": "<name>",
                    "attestation": "<optional string>",
                },
                {
                    "action": "defer",
                    "ids": ["<plan id>"],
                    "note": "<optional string>",
                    "reason": "<optional string>",
                    "attestation": "<optional string>",
                    "confirm": "<optional boolean; true with a reason "
                    "when deferring more than 5 items>",
                },
                {
                    "action": "queue",
                    "ids": ["<plan id>"],
                    "position": "top",
                },
            ],
        },
        "action_fields": {
            "cluster": {
                "required": ["action", "ids", "cluster"],
                "optional": ["attestation"],
            },
            "defer": {
                "required": ["action", "ids"],
                "optional": ["note", "reason", "attestation", "confirm"],
            },
            "queue": {
                "required": ["action", "ids", "position"],
                "optional": [],
                "position_values": ["top"],
            },
        },
        "exit_codes": {"malformed": 2, "blocked": 3},
        "forbidden_fields": sorted(FORBIDDEN_PAYLOAD_FIELDS),
    }


__all__ = [
    "APPLY_ACTIONS",
    "APPLY_PAYLOAD_SCHEMA_VERSION",
    "apply_plan_payload",
    "payload_schema_document",
    "validate_apply_payload",
]
