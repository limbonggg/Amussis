"""Prepare packets must say which review import modes they support."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import amussis.app.commands.review.prepare as prepare_mod
from amussis.app.cli_support.parser import create_parser
from amussis.intelligence.review.importing.policy import (
    _retrospective_contamination_errors,
)
from amussis.intelligence.review.packet.policy import packet_import_mode_message

_ANCHOR_KEY = "k" * 32

_PRIOR_HISTORY = {
    "summary": {"total_review_issues": 1},
    "recent_issues": [{"id": "prior-verdict", "summary": "prior review"}],
}
_EMPTY_HISTORY = {
    "summary": {"total_review_issues": 0},
    "recent_issues": [],
}


def _prepare_packet(tmp_path: Path, retrospective: bool | None):
    """Prepare with omitted, explicit true, or explicit false retrospective input."""
    argv = ["review", "--prepare", "--path", "."]
    if retrospective is not None:
        argv.append("--retrospective" if retrospective else "--no-retrospective")
    args = create_parser(langs=["python"], detector_names=[]).parse_args(argv)
    captured: dict = {}

    def fake_build_payload(**kwargs):
        context = kwargs["context"]
        return {
            "command": "review",
            "mode": "holistic",
            "total_files": 1,
            "dimensions": [],
            "investigation_batches": [],
            "workflow": [],
            "narrative": {},
            "config": {},
            "historical_review_issues": (
                _PRIOR_HISTORY if context.retrospective else _EMPTY_HISTORY
            ),
        }

    packet_dir = tmp_path / ".amussis" / "review_packets"
    with (
        patch(
            "amussis.app.commands.review.prepare.setup_lang_concrete",
            return_value=(SimpleNamespace(name="python"), []),
        ),
        patch(
            "amussis.app.commands.review.prepare.build_review_packet_payload",
            side_effect=fake_build_payload,
        ),
        patch(
            "amussis.app.commands.review.prepare.write_query",
            side_effect=lambda payload: captured.update(payload),
        ),
        patch(
            "amussis.intelligence.review.runtime.paths.PROJECT_ROOT", tmp_path
        ),
        patch(
            "amussis.intelligence.review.runtime.paths.REVIEW_PACKET_DIR",
            packet_dir,
        ),
    ):
        prepare_mod.do_prepare(
            args,
            state={},
            lang=SimpleNamespace(name="python"),
            _state_path=None,
            config={},
        )

    blind_path = Path(captured["blind_packet_path"])
    return json.loads(blind_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("override", "anchor_key", "expected_mode", "expected_modes"),
    [
        (
            None,
            None,
            "retrospective",
            {"issues_only", "manual_override", "operator_attested"},
        ),
        (
            True,
            None,
            "retrospective",
            {"issues_only", "manual_override", "operator_attested"},
        ),
        (
            False,
            None,
            "blind",
            {"issues_only", "manual_override", "operator_attested"},
        ),
        (
            False,
            _ANCHOR_KEY,
            "blind",
            {
                "issues_only",
                "manual_override",
                "operator_attested",
                "attested_external",
            },
        ),
    ],
    ids=[
        "default",
        "explicit-retrospective",
        "explicit-blind-no-anchor",
        "explicit-blind-anchor",
    ],
)
def test_prepare_labels_packet_import_modes_for_default_and_overrides(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    override: bool | None,
    anchor_key: str | None,
    expected_mode: str,
    expected_modes: set[str],
) -> None:
    if anchor_key is not None:
        monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", anchor_key)
    blind = _prepare_packet(tmp_path, override)

    assert blind["review_packet_mode"] == expected_mode
    assert "supported_import_modes" not in blind
    assert ("retrospective_context" in blind) is (
        expected_mode == "retrospective"
    )

    output = capsys.readouterr().out
    assert "Packet import compatibility:" in output
    assert "--attested-external" in output
    if expected_mode == "retrospective":
        assert "--no-retrospective" in output
        assert "--attested-external are supported" not in output
    elif "attested_external" in expected_modes:
        assert "valid blind provenance" in output
        assert "--attested-external are supported" in output
    else:
        assert "valid blind provenance" in output
        assert "--attested-external are supported" not in output


def test_blind_packet_bytes_are_identical_with_or_without_anchor_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", _ANCHOR_KEY)
    with_key = _prepare_packet(tmp_path / "with-key", False)

    monkeypatch.delenv("AMUSSIS_REVIEW_ANCHOR_KEY", raising=False)
    without_key = _prepare_packet(tmp_path / "without-key", False)

    assert with_key == without_key
    assert "supported_import_modes" not in with_key


def test_legacy_sibling_rederivation_is_independent_of_anchor_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from amussis.intelligence.review.blind_packet import build_blind_packet

    packet = {"command": "review", "dimensions": ["naming_quality"]}
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", _ANCHOR_KEY)
    stored_blind = build_blind_packet(packet)

    monkeypatch.delenv("AMUSSIS_REVIEW_ANCHOR_KEY", raising=False)
    assert build_blind_packet(packet) == stored_blind


def test_session_baseline_survives_anchor_key_absence_at_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from amussis.intelligence.review.coordinator import (
        build_review_session_baseline,
        evaluate_session_baseline_drift,
    )

    packet = {"command": "review", "dimensions": ["naming_quality"]}
    state: dict = {}
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", _ANCHOR_KEY)
    baseline = build_review_session_baseline(
        state=state, packet=packet, project_root=tmp_path
    )

    monkeypatch.delenv("AMUSSIS_REVIEW_ANCHOR_KEY", raising=False)
    reasons = evaluate_session_baseline_drift(
        expected=baseline, state=state, packet=packet, project_root=tmp_path
    )

    assert "review packet content changed" not in reasons


def test_retrospective_empty_history_does_not_claim_verdicts_were_injected(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prepare_mod._print_prepare_summary(
        {
            "total_files": 1,
            "investigation_batches": [],
            "workflow": [],
            "historical_review_issues": _EMPTY_HISTORY,
            "review_packet_mode": "blind",
        },
        next_command="amussis review --import issues.json",
        retrospective=True,
        blind_path=Path(".amussis/blind.json"),
    )

    output = capsys.readouterr().out
    assert "no prior review verdicts were found" in output
    assert "remains blind for import trust" in output
    assert "historical review issues injected into packet" not in output
    assert "--attested-external" in output


def test_prepare_without_anchor_key_names_the_recovery_modes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_packet(tmp_path, False)

    warning = capsys.readouterr().err
    assert "--manual-override" in warning
    assert "--operator-attested" in warning
    assert "--attested-external" in warning
    assert "--init-key" in warning


def test_packet_import_mode_message_scopes_anchor_requirement() -> None:
    message = packet_import_mode_message(prior_verdicts=False)

    assert "--attested-external requires its attestation" in message
    assert "valid blind provenance with an anchor key" in message
    assert "attested modes require" not in message
    assert "--operator-attested requires" not in message


@pytest.mark.parametrize(
    "drift_packet",
    [
        {"retrospective_context": True},
        {"review_packet_mode": "retrospective"},
    ],
    ids=["legacy-marker", "packet-label"],
)
def test_retrospective_refusal_lists_the_supported_import_modes(
    drift_packet: dict,
) -> None:
    errors = _retrospective_contamination_errors({}, drift_packet=drift_packet)

    assert errors
    message = errors[0]
    assert "issues-only" in message
    assert "--manual-override" in message
    assert "--operator-attested" in message
    assert "--no-retrospective" in message
    assert "attested modes require" not in message
