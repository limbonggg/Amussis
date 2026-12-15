"""Version-1 payload constants and machine-readable contract for plan apply."""

from __future__ import annotations

from typing import Any

from amussis.engine.state_api import FORBIDDEN_CALLER_EVIDENCE_FIELDS

APPLY_PAYLOAD_SCHEMA_VERSION = 1
APPLY_ACTIONS = ("cluster", "defer", "queue")

# Bounds keep a malformed or hostile payload from turning validation into
# an unbounded parse or materialization loop. The file cap is enforced by
# the command reader; the structural caps are enforced here.
MAX_PAYLOAD_BYTES = 1_048_576
MAX_ACTIONS = 1_000
MAX_IDS_PER_ACTION = 1_000
MAX_TOTAL_IDS = 10_000

# Completes nothing: verdict/status/evidence fields smuggle a completion
# past resolve/skip — rejected as shape violations, never materialized.
FORBIDDEN_PAYLOAD_FIELDS = frozenset(
    FORBIDDEN_CALLER_EVIDENCE_FIELDS | {"verdict", "verdict_reason", "status"}
)


def payload_schema_document() -> dict[str, Any]:
    """Return the machine-readable version-1 payload shape.

    Emitted verbatim by the ``plan schema`` surface so producers can
    build payloads without reading the implementation module.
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
        "limits": {
            "payload_bytes": MAX_PAYLOAD_BYTES,
            "actions": MAX_ACTIONS,
            "ids_per_action": MAX_IDS_PER_ACTION,
            "total_ids": MAX_TOTAL_IDS,
        },
        "known_ids": {
            "source": "plan document: queue_order, skipped, deferred, cluster memberships",
            "state_only_ids": "unknown (exit 2)",
            "cluster_only_ids": "known (queueable)",
        },
        "extra_fields": "ignored unless listed in forbidden_fields",
        "duplicates": "ids may repeat within and across actions; actions apply in order; defer+cluster on one id is refused",
        "version_coercion": "schema_version must be integer 1; strings, floats, and booleans are rejected",
        "dry_run": {
            "writes_state_or_plan": False,
            "loader_side_effects": "loading a legacy or corrupt document may preserve a pre-repair copy or consolidate legacy state siblings; state and plan are not written",
        },
        "exit_codes": {"malformed": 2, "blocked": 3},
        "refusals": {
            "malformed_exit_2": [
                "bad schema_version",
                "forbidden completion field",
                "actions not a list",
                "action entry not an object",
                "unknown action",
                "missing or invalid ids",
                "missing cluster name or invalid cluster fields",
                "queue position not top",
                "invalid defer note/reason/attestation/confirm",
                "payload limits exceeded",
                "reserved cluster prefix",
                "invalid cluster name",
                "unknown plan id",
            ],
            "blocked_exit_3": [
                "synthetic id",
                "protected review item",
                "unreadable protected review holds",
                "bulk defer without confirm and reason",
                "defer and cluster on the same id",
                "durable-skip queue or defer",
                "queue move refusal",
            ],
        },
        "forbidden_fields": sorted(FORBIDDEN_PAYLOAD_FIELDS),
    }


__all__ = [
    "APPLY_ACTIONS",
    "APPLY_PAYLOAD_SCHEMA_VERSION",
    "FORBIDDEN_PAYLOAD_FIELDS",
    "MAX_ACTIONS",
    "MAX_IDS_PER_ACTION",
    "MAX_PAYLOAD_BYTES",
    "MAX_TOTAL_IDS",
    "payload_schema_document",
]
