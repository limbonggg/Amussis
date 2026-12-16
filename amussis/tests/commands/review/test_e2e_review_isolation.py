"""End-to-end review preparation isolation and import provenance gates.

These tests drive the real review prepare/import commands in throwaway
projects. The blind packet is the only artifact whose bytes an attested
external import may trust; mutable query.json and retrospective packets must
never be able to launder unverified or contaminated reviews into certified
scores.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from amussis.engine.contracts.review_dimensions.metadata import (
    default_dimension_keys_for_lang,
)
from amussis.engine._scoring.policy.core import DIMENSIONS
from amussis.state_io import empty_state, load_state, save_state
from amussis.tests._cli_harness import (
    invoke_cli,
    loads_single_json,
    make_consumer_project,
    read_json,
    state_file,
)

_ANCHOR_KEY = "e2e-review-isolation-anchor-key-32bytes"

_FORBIDDEN_QUERY_KEYS = frozenset(
    {
        "narrative",
        "strict_target",
        "strict_target_progress",
        "score_snapshot",
        "prepared_packet_contract",
        "historical_review_issues",
        "historical_issue_focus",
        "overall_score",
        "objective_score",
        "strict_score",
        "verified_strict_score",
        "target_strict_score",
        "strict_target_score",
        "subjective_at_target",
        "subjective_defer_meta",
        "dimension_contexts",
        "scan_evidence",
        "existing_issues",
    }
)


def _seed_scanned_state(root: Path) -> None:
    state = empty_state()
    timestamp = "2026-01-01T00:00:00+00:00"
    state["last_scan"] = timestamp
    state["scan_count"] = 1
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": timestamp,
            "scan_path": ".",
        },
    }
    save_state(state, state_file(root))


def _seed_complete_mechanical_state(root: Path) -> None:
    state = empty_state()
    timestamp = "2026-01-01T00:00:00+00:00"
    detectors = [
        detector
        for dimension in DIMENSIONS
        for detector in dimension.detectors
    ]
    state["last_scan"] = timestamp
    state["scan_count"] = 1
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": timestamp,
            "scan_path": ".",
            "declared_detectors": detectors,
        },
    }
    state["potentials"] = {
        "python": {
            detector: {
                "value": 1,
                "unit": "check",
                "scope": "project",
                "scan": timestamp,
                "complete": True,
                "scoped": None,
            }
            for detector in detectors
        }
    }
    state["scan_coverage"] = {
        "python": {"status": "full", "confidence": 1.0, "detectors": {}}
    }
    save_state(state, state_file(root))


def _collect_forbidden_keys(value: Any, forbidden: frozenset[str]) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in forbidden:
                found.append(str(key))
            found.extend(_collect_forbidden_keys(child, forbidden))
    elif isinstance(value, list):
        for child in value:
            found.extend(_collect_forbidden_keys(child, forbidden))
    return sorted(found)


def _query(root: Path) -> dict[str, Any]:
    return read_json(root / ".amussis" / "query.json")


def _attested_payload(
    root: Path,
    query: dict[str, Any],
    name: str,
    *,
    score: float = 80.0,
) -> Path:
    payload = {
        "issues": [],
        "assessments": {"naming_quality": score},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "clear",
                "score_rationale": "fixture evidence rationale",
            }
        },
        "provenance": {
            "kind": "blind_review_batch_import",
            "blind": True,
            "runner": "external",
            "packet_path": query["blind_packet_path"],
            "packet_sha256": query["blind_packet_sha256"],
            "packet_hmac": query["blind_packet_hmac"],
            "retrospective": bool(query.get("retrospective", True)),
        },
    }
    path = root / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_default_prepare_query_is_blind_and_retrospective_import_is_refused(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path)
    _seed_scanned_state(root)

    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        ["review", "--prepare", "--path", ".", "--dimensions", "naming_quality"],
        anchor_key=_ANCHOR_KEY,
    )
    assert code == 0, out + err
    query = _query(root)
    assert _collect_forbidden_keys(query, _FORBIDDEN_QUERY_KEYS) == []
    assert query["retrospective"] is True

    blind_path = Path(query["blind_packet_path"])
    packets_root = (root / ".amussis" / "review_packets").resolve()
    assert blind_path.is_file()
    assert blind_path.resolve().is_relative_to(packets_root)
    blind_bytes = blind_path.read_bytes()
    assert (
        hashlib.sha256(blind_bytes).hexdigest()
        == query["blind_packet_sha256"]
    )
    assert json.loads(blind_bytes)["retrospective"] is True
    assert list(root.rglob("holistic_packet_*.json")) == []

    payload = _attested_payload(root, query, "retrospective.json")
    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        [
            "review",
            "--import",
            str(payload),
            "--attested-external",
            "--attest",
            "I reviewed the blind packet independently.",
        ],
        anchor_key=_ANCHOR_KEY,
    )
    assert code == 2, out + err
    assert "retrospective" in err.lower()
    assert "--no-retrospective" in err
    state = load_state(state_file(root))
    assert "naming_quality" not in (state.get("subjective_assessments") or {})

    attacker_blind = root / "attacker_blind.json"
    attacker_blind.write_text(
        json.dumps({"retrospective": False, "dimensions": ["naming_quality"]}),
        encoding="utf-8",
    )
    tampered_query = dict(query)
    tampered_query["retrospective"] = False
    tampered_query["blind_packet_path"] = str(attacker_blind)
    (root / ".amussis" / "query.json").write_text(
        json.dumps(tampered_query), encoding="utf-8"
    )
    attacker_payload = _attested_payload(
        root, tampered_query, "attacker_import.json", score=99.0
    )
    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        [
            "review",
            "--import",
            str(attacker_payload),
            "--attested-external",
            "--attest",
            "I reviewed the blind packet independently.",
        ],
        anchor_key=_ANCHOR_KEY,
    )
    assert code == 2, out + err
    state = load_state(state_file(root))
    assessments = state.get("subjective_assessments") or {}
    assert "naming_quality" not in assessments


def test_no_retrospective_prepare_accepts_attested_external_import(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path)
    _seed_scanned_state(root)

    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        [
            "review",
            "--prepare",
            "--path",
            ".",
            "--dimensions",
            "naming_quality",
            "--no-retrospective",
        ],
        anchor_key=_ANCHOR_KEY,
    )
    assert code == 0, out + err
    query = _query(root)
    assert _collect_forbidden_keys(query, _FORBIDDEN_QUERY_KEYS) == []
    assert query["retrospective"] is False
    blind_bytes = Path(query["blind_packet_path"]).read_bytes()
    assert (
        hashlib.sha256(blind_bytes).hexdigest()
        == query["blind_packet_sha256"]
    )
    assert json.loads(blind_bytes)["retrospective"] is False

    payload = _attested_payload(root, query, "non_retrospective.json")
    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        [
            "review",
            "--import",
            str(payload),
            "--attested-external",
            "--attest",
            "I reviewed the blind packet without seeing prior scores.",
        ],
        anchor_key=_ANCHOR_KEY,
    )
    assert code == 0, out + err
    state = load_state(state_file(root))
    saved = state["subjective_assessments"]["naming_quality"]
    assert saved["score"] == 80.0
    audit = state["assessment_import_audit"][-1]
    assert audit["mode"] == "attested_external"
    assert audit["provenance_label"] == "verified_blind_packet"


def test_operator_attested_import_stays_unverified_and_does_not_certify(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path)
    _seed_complete_mechanical_state(root)
    dimensions = list(default_dimension_keys_for_lang("python"))
    payload = {
        "issues": [],
        "assessments": {dim: 90.0 for dim in dimensions},
        "dimension_judgment": {
            dim: {
                "dimension_character": "clear",
                "score_rationale": "fixture review rationale",
            }
            for dim in dimensions
        },
    }
    payload_path = root / "operator_attested.json"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")

    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        [
            "review",
            "--import",
            str(payload_path),
            "--operator-attested",
            "--attest",
            "I vouch for this review completed without score anchoring.",
        ],
    )
    assert code == 0, out + err
    state = load_state(state_file(root))
    audit = state["assessment_import_audit"][-1]
    assert audit["mode"] == "operator_attested"
    assert audit["provenance_label"] == "operator_attested_unverified"
    assert audit["operator_attested"] is True
    assert audit["provisional"] is False

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["status", "--json"]
    )
    assert code == 0, out + err
    status_payload = loads_single_json(out)
    certification = status_payload["certification"]
    assert certification["status"] == "uncertified"
    assert certification["certified"] is False
    assert [blocker["code"] for blocker in certification["blockers"]] == [
        "subjective_review_unverified"
    ]
    unverified = certification["blockers"][0]
    details = unverified["details"]
    assert details["count"] == len(dimensions)
    assert set(details["dimensions"]) == set(dimensions)
    assert "naming_quality" in details["provenance"]
    assert set(details["provenance"].values()) == {
        "operator_attested_unverified"
    }
    strict_target = status_payload["strict_target"]
    assert strict_target["state"] == "above"
    assert strict_target["met"] is False
    assert strict_target["certified"] is False

    code, out, err = invoke_cli(monkeypatch, capsys, root, ["check"])
    assert code == 3, out + err


def _state_files(state_dir: Path) -> dict[str, bytes]:
    """State files by name.

    The command-attempt log and its lock sidecar are observability the CLI
    appends for every invocation, so they are not state under judgment.
    """
    return {
        path.name: path.read_bytes()
        for path in sorted(state_dir.iterdir())
        if path.name not in {"progression.jsonl", "progression.jsonl.lock"}
    }


def test_validate_import_leaves_a_legacy_layout_untouched(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path, name="validate-import-read-only")
    _seed_scanned_state(root)
    state_dir = root / ".amussis"
    state_file(root).rename(state_dir / "state-python.json")
    payload_path = root / "payload.json"
    payload_path.write_text(json.dumps({"issues": []}), encoding="utf-8")
    before = _state_files(state_dir)

    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        ["review", "--validate-import", str(payload_path)],
    )

    assert code == 0, out + err
    assert "No state changes were made (--validate-import)." in out
    assert _state_files(state_dir) == before
