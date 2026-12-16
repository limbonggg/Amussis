"""The blind packet must not leak score anchors at any depth.

``build_blind_packet`` used to drop only eight top-level keys. Nested
anchors survived inside ``investigation_batches[]``, ``review_context``,
``dimension_contexts`` insights and ``prepared_packet_contract`` — a reviewer
following the blind packet still saw prior scores and targets. These pins
fail on the pre-fix transform.
"""

from __future__ import annotations

import json

from amussis.intelligence.review.blind_packet import blind_workflow, build_blind_packet

_ANCHOR_KEYS = {
    "score_snapshot",
    "strict_target_progress",
    "subjective_at_target",
    "subjective_defer_meta",
    "prepared_packet_contract",
    "blind_packet_path",
}
_SCORE_VALUE_KEYS = {
    "strict_score",
    "overall_score",
    "verified_strict_score",
    "strict_target_score",
    "target_strict_score",
    "target_score",
}


def _all_keys(node) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        keys.update(str(k) for k in node)
        for v in node.values():
            keys |= _all_keys(v)
    elif isinstance(node, list):
        for item in node:
            keys |= _all_keys(item)
    return keys


def _packet() -> dict:
    return {
        "command": "review",
        "mode": "holistic",
        "language": "python",
        "dimensions": ["naming_quality"],
        "dimension_prompts": {"naming_quality": "rubric"},
        "lang_guidance": "guidance",
        "holistic_context": {
            "codebase_stats": {"total_files": 3},
            "scan_evidence": {"summary": "evidence"},
        },
        "review_context": {
            "files": {"a.py": {"strict_score": 91.0, "overall_score": 88.0}},
            "codebase_stats": {"total_files": 3},
            "existing_issues": {"a.py": [{"detector": "naming", "score": 1}]},
        },
        "system_prompt": "sys",
        "total_files": 3,
        "workflow": ["Read .amussis/query.json for context"],
        "invalid_dimensions": {"requested": [], "default": []},
        "dimension_contexts": {
            "naming_quality": {
                "insights": [{"header": "h", "description": "d", "score": 2}],
                "insight_count": 1,
            }
        },
        "investigation_batches": [
            {
                "dimensions": ["naming_quality"],
                "files": ["a.py"],
                "evidence_files": ["a.py"],
                "subjective_defer_meta": {
                    "naming_quality": {"deferred_cycles": 2}
                },
                "score_snapshot": {"strict": 72.0},
                "strict_target": 85.0,
                "strict_target_progress": {"gap": 13.0},
                "subjective_at_target": ["naming_quality"],
            }
        ],
        "config": {
            "target_strict_score": 85,
            "review_max_age_days": 30,
        },
        "narrative": {"strict_target": {"target": 85.0, "current": 72.5}},
        "score_snapshot": {"strict": 72.5},
        "strict_target": 85.0,
        "strict_target_progress": {"gap": 12.5},
        "subjective_at_target": ["naming_quality"],
        "next_command": "amussis review --import",
        "blind_packet_sha256": "a" * 64,
        "blind_packet_hmac": "b" * 64,
        "blind_packet_path": "/somewhere/blind.json",
        "prepared_packet_contract": {
            "path": "/tmp/x",
            "config_hash": "deadbeef",
            "state_path": "/tmp/state.json",
        },
    }


def test_no_anchor_key_survives_at_any_depth() -> None:
    blind = build_blind_packet(_packet())
    keys = _all_keys(blind)
    leaked = keys & _ANCHOR_KEYS
    assert leaked == set(), f"anchor keys leaked: {sorted(leaked)}"
    assert "strict_target" not in keys
    assert "strict" not in keys or "strict" not in str(blind.get("investigation_batches"))
    assert "narrative" not in blind
    assert "next_command" not in blind
    assert "prepared_packet_contract" not in blind
    # Semantic "was scored at target" flags are anchors too.
    assert "deferred_cycles" not in keys


def test_no_score_value_key_survives_at_any_depth() -> None:
    blind = build_blind_packet(_packet())
    keys = _all_keys(blind)
    leaked = keys & _SCORE_VALUE_KEYS
    assert leaked == set(), f"score-value keys leaked: {sorted(leaked)}"


def test_reviewer_needed_fields_survive() -> None:
    blind = build_blind_packet(_packet())
    assert blind["command"] == "review"
    assert blind["mode"] == "holistic"
    assert blind["language"] == "python"
    assert blind["dimensions"] == ["naming_quality"]
    assert blind["dimension_prompts"] == {"naming_quality": "rubric"}
    # Allowlist supersedes the old denylist survival pins:
    # scan_evidence and dimension_contexts carry prior-cycle signal and
    # are excluded by construction (file-derived context survives).
    assert "scan_evidence" not in blind["holistic_context"]
    assert blind["holistic_context"]["codebase_stats"] == {"total_files": 3}
    assert blind["total_files"] == 3
    assert blind["invalid_dimensions"] == {"requested": [], "default": []}
    assert "dimension_contexts" not in blind
    batch = blind["investigation_batches"][0]
    assert batch["dimensions"] == ["naming_quality"]
    assert batch["files"] == ["a.py"]
    assert batch["evidence_files"] == ["a.py"]
    assert blind["config"] == {"review_max_age_days": 30}
    assert blind["workflow"] == ["Read this blind packet for context"]


def test_existing_issues_dropped_under_allowlist() -> None:
    """Prior-verdict sections are excluded by construction.

    Supersedes the earlier survival pin: ``review_context.existing_issues``
    names prior verdicts, so the blind copy drops the section wholesale
    (the file-derived convention sections stay).
    """
    blind = build_blind_packet(_packet())
    assert "existing_issues" not in blind.get("review_context", {})
    assert blind["review_context"]["codebase_stats"] == {"total_files": 3}


def test_blind_packet_serializes() -> None:
    blind = build_blind_packet(_packet())
    text = json.dumps(blind)
    assert "72.5" not in text
    assert "score_snapshot" not in text


def test_blind_packet_contract_drops_internals_and_survives_rebuild() -> None:
    packet = _packet()
    packet["prepared_packet_contract"] = {
        "path": "/private/project",
        "state_path": "/private/state.json",
        "dimensions": ["naming_quality"],
        "config_hash": "internal-config-hash",
        "retrospective": True,
        "retrospective_max_issues": 7,
        "retrospective_max_batch_items": 3,
        "historical_review_issues": [{"identifier": "hidden"}],
        "scan_evidence": {"secret": 1},
    }

    blind = build_blind_packet(packet)
    raw = json.dumps(blind)

    assert blind["retrospective"] is True
    assert blind["retrospective_max_issues"] == 7
    assert blind["retrospective_max_batch_items"] == 3
    for forbidden in (
        "prepared_packet_contract",
        "/private/project",
        "/private/state.json",
        "internal-config-hash",
        "historical_review_issues",
        "scan_evidence",
        "secret",
    ):
        assert forbidden not in raw
    # Rebuilding the already-blind payload is idempotent (drift hashing).
    assert build_blind_packet(blind) == blind


def test_blind_workflow_removes_self_prohibiting_legacy_clause() -> None:
    workflow = blind_workflow(
        [
            "Read the blind packet announced by prepare for context; "
            "do NOT read query.json — its score anchors contaminate the review",
            "Do NOT read .amussis/query.json.",
            "Read .amussis/query.json for context, investigation batches, and prompts",
        ]
    )

    assert workflow == [
        "Read the blind packet announced by prepare for context",
        "Read this blind packet for context, investigation batches, and prompts",
    ]
    assert "query.json" not in json.dumps(workflow)
    assert "do not read" not in json.dumps(workflow).lower()
