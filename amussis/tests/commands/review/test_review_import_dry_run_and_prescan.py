"""Regressions: dry-run artifact isolation and pre-scan import merge safety.

A ``--dry-run`` import renders the applied preview but must not replace the
prepare packet (``query.json``); the packet is the evidence join for the next
real import. A pre-scan import that persists only self-reported coverage or
runner usage is still content: a concurrent import that loaded an older
snapshot must merge onto it, not replace it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from amussis import state as state_mod
from amussis.app.commands.review.importing import cmd as import_cmd_mod
from amussis.app.commands.review.importing import results as results_mod
from amussis.app.commands.review.importing.cmd import do_import

_LANG = SimpleNamespace(name="python")

_PACKET_SHA256 = "a" * 64


def _write_payload(tmp_path: Path, *, name: str = "review.json", **extra) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"issues": [], **extra}))
    return path


def _write_query_packet(tmp_path: Path, packet: dict) -> Path:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir(exist_ok=True)
    path = state_dir / "query.json"
    path.write_bytes((json.dumps(packet, indent=2) + "\n").encode("utf-8"))
    return path


def _naming_packet() -> dict:
    return {
        "command": "review",
        "generated_at": "2026-01-01T00:00:00+00:00",
        "blind_packet_sha256": _PACKET_SHA256,
        "investigation_batches": [
            {
                "name": "Naming batch",
                "dimensions": ["naming_quality"],
                "evidence_files": ["src/a.py", "src/b.py"],
                "evidence_files_truncated": 2,
            }
        ],
    }


def _write_retained_packet(tmp_path: Path, packet: dict) -> str:
    """Persist *packet* as the blind snapshot the evidence join content-addresses.

    Identity keys are stripped because a blind packet never carries them; the
    returned SHA-256 is computed over the exact bytes written, the same
    content address prepare publishes.
    """
    blind = {key: value for key, value in packet.items() if key != "blind_packet_sha256"}
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(blind, indent=2) + "\n").encode("utf-8")
    (packet_dir / "review_packet_blind_20261209_000000_abcd1234.json").write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def test_dry_run_import_leaves_query_packet_bitwise_untouched(
    set_project_root, tmp_path
) -> None:
    query_path = _write_query_packet(tmp_path, _naming_packet())
    packet_bytes = query_path.read_bytes()
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )
    state_file = tmp_path / "state.json"

    do_import(
        str(payload),
        state_mod.empty_state(),
        _LANG,
        state_file,
        dry_run=True,
    )

    assert query_path.read_bytes() == packet_bytes
    assert not state_file.exists()


def test_dry_run_import_leaves_existing_state_bytes_untouched(
    set_project_root, tmp_path
) -> None:
    query_path = _write_query_packet(tmp_path, _naming_packet())
    packet_bytes = query_path.read_bytes()
    state_file = tmp_path / "state.json"
    state_mod.save_state(state_mod.empty_state(), state_file)
    state_bytes = state_file.read_bytes()
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )

    do_import(
        str(payload),
        state_mod.load_state(state_file),
        _LANG,
        state_file,
        dry_run=True,
    )

    assert state_file.read_bytes() == state_bytes
    assert query_path.read_bytes() == packet_bytes


def test_real_import_after_dry_run_joins_packet_evidence(
    set_project_root, tmp_path
) -> None:
    packet_sha = _write_retained_packet(tmp_path, _naming_packet())
    _write_query_packet(tmp_path, _naming_packet())
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        reviewed_packet={"packet_sha256": packet_sha},
    )
    state_file = tmp_path / "state.json"

    do_import(
        str(payload),
        state_mod.empty_state(),
        _LANG,
        state_file,
        dry_run=True,
    )
    do_import(
        str(payload),
        state_mod.empty_state(),
        _LANG,
        state_file,
    )

    persisted = state_mod.load_state(state_file)
    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["expected_evidence_files"] == ["src/a.py", "src/b.py"]
    assert naming["files_expected"] == 4


def test_report_outcome_skips_query_write_when_previewing(monkeypatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(
        results_mod.narrative_core,
        "compute_narrative",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        results_mod, "print_skipped_validation_details", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "print_assessments_summary", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "print_open_review_summary", lambda *_a, **_k: "amussis next"
    )
    monkeypatch.setattr(
        results_mod,
        "print_review_import_scores_and_integrity",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        results_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "write_query", lambda payload: captured.append(payload)
    )

    results_mod.report_review_import_outcome(
        state={"issues": {}},
        lang_name="python",
        config={},
        diff={"new": 1, "auto_resolved": 0, "reopened": 0},
        prev=SimpleNamespace(overall=0),
        label="Holistic review",
        provisional_count=0,
        assessment_policy=SimpleNamespace(
            mode="issues_only", trusted=False, reason="untrusted"
        ),
        scorecard_subjective_at_target_fn=lambda *_a, **_k: [],
        write_query_artifact=False,
    )

    assert captured == []


def test_coverage_only_prescan_import_survives_concurrent_usage_import(
    set_project_root, tmp_path
) -> None:
    state_file = tmp_path / "state.json"
    # Loaded before the coverage import commits: pre-scan, nothing persisted.
    stale_state = state_mod.empty_state()

    coverage_payload = _write_payload(
        tmp_path,
        name="coverage.json",
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )
    do_import(str(coverage_payload), state_mod.empty_state(), _LANG, state_file)
    after_coverage = state_mod.load_state(state_file)
    assert after_coverage["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/a.py"
    ]
    assert "runner_usage" not in after_coverage

    usage_payload = _write_payload(
        tmp_path,
        name="usage.json",
        runner_usage={
            "Naming batch": {
                "model": "m",
                "tokens_in": 10,
                "tokens_out": 20,
                "wall_seconds": 1.5,
            }
        },
    )
    do_import(str(usage_payload), stale_state, _LANG, state_file)

    persisted = state_mod.load_state(state_file)
    assert persisted["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/a.py"
    ]
    assert persisted["runner_usage"]["Naming batch"]["model"] == "m"
    assert set(persisted["dimension_coverage"]) == {"naming_quality"}
    assert set(persisted["runner_usage"]) == {"Naming batch"}


def test_usage_only_prescan_import_survives_concurrent_coverage_import(
    set_project_root, tmp_path
) -> None:
    state_file = tmp_path / "state.json"
    # Loaded before the usage import commits: pre-scan, nothing persisted.
    stale_state = state_mod.empty_state()

    usage_payload = _write_payload(
        tmp_path,
        name="usage.json",
        runner_usage={"Naming batch": {"model": "m", "tokens_in": 10}},
    )
    do_import(str(usage_payload), state_mod.empty_state(), _LANG, state_file)
    after_usage = state_mod.load_state(state_file)
    assert after_usage["runner_usage"]["Naming batch"]["model"] == "m"
    assert "dimension_coverage" not in after_usage

    coverage_payload = _write_payload(
        tmp_path,
        name="coverage.json",
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )
    do_import(str(coverage_payload), stale_state, _LANG, state_file)

    persisted = state_mod.load_state(state_file)
    assert persisted["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/a.py"
    ]
    assert persisted["runner_usage"]["Naming batch"]["model"] == "m"
    assert set(persisted["dimension_coverage"]) == {"naming_quality"}
    assert set(persisted["runner_usage"]) == {"Naming batch"}


def test_empty_coverage_and_usage_stores_are_not_persisted_content() -> None:
    state = state_mod.empty_state()
    state["dimension_coverage"] = {}
    state["runner_usage"] = {}

    assert import_cmd_mod._has_persisted_content(state) is False

    state["dimension_coverage"] = None
    state["runner_usage"] = None

    assert import_cmd_mod._has_persisted_content(state) is False


def test_non_empty_coverage_or_usage_store_is_persisted_content() -> None:
    coverage_state = state_mod.empty_state()
    coverage_state["dimension_coverage"] = {
        "naming_quality": {"files_read": ["src/a.py"]}
    }
    assert import_cmd_mod._has_persisted_content(coverage_state) is True

    usage_state = state_mod.empty_state()
    usage_state["runner_usage"] = {"Naming batch": {"model": "m"}}
    assert import_cmd_mod._has_persisted_content(usage_state) is True


def test_embedded_plan_content_is_persisted_content() -> None:
    fresh = state_mod.empty_state()
    assert import_cmd_mod._has_persisted_content(fresh) is False

    protected = state_mod.empty_state()
    protected["plan"]["epic_triage_meta"]["protected_review_issue_ids"] = [
        "review::naming_quality::kept"
    ]
    assert import_cmd_mod._has_persisted_content(protected) is True


def test_plan_only_document_keeps_embedded_plan_across_import(
    set_project_root, tmp_path
) -> None:
    state_file = tmp_path / "state.json"
    protected = state_mod.empty_state()
    protected["plan"]["epic_triage_meta"]["protected_review_issue_ids"] = [
        "review::naming_quality::kept"
    ]
    state_mod.save_state(protected, state_file)
    payload = _write_payload(tmp_path)

    do_import(str(payload), state_mod.empty_state(), _LANG, state_file)

    persisted = state_mod.load_state(state_file)
    assert persisted["plan"]["epic_triage_meta"][
        "protected_review_issue_ids"
    ] == ["review::naming_quality::kept"]
