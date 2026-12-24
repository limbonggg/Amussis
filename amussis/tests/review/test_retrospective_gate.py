"""The attested-external refusal for a non-blind review must be reachable.

The refusal reads the reviewed packet's retrospective flag. The full packet
carrying that flag is never written to disk, so the flag has to survive in the
blind packet as one boolean (never the prior verdicts themselves). Before that,
a normal prepare could never trigger the gate.
"""

from __future__ import annotations

from amussis.intelligence.review.importing.policy import (
    _retrospective_contamination_errors,
)


def test_retrospective_blind_packet_refuses_attested_external() -> None:
    errors = _retrospective_contamination_errors(
        {}, drift_packet={"retrospective_context": True}
    )
    assert errors
    assert "--attested-external refused" in errors[0]


def test_retrospective_packet_mode_label_refuses_attested_external() -> None:
    errors = _retrospective_contamination_errors(
        {}, drift_packet={"review_packet_mode": "retrospective"}
    )
    assert errors
    assert "--attested-external refused" in errors[0]


def test_clean_packet_passes_the_retrospective_gate() -> None:
    assert (
        _retrospective_contamination_errors({}, drift_packet={"command": "review"})
        == []
    )


def test_full_packet_with_empty_history_is_not_contamination() -> None:
    """--retrospective is the default; zero prior verdicts is still blind."""
    errors = _retrospective_contamination_errors(
        {},
        drift_packet={
            "prepared_packet_contract": {"retrospective": True},
            "historical_review_issues": {
                "summary": {"total_review_issues": 0},
                "recent_issues": [],
            },
        },
    )
    assert errors == []


def test_full_packet_with_carried_verdicts_refuses() -> None:
    errors = _retrospective_contamination_errors(
        {},
        drift_packet={
            "historical_review_issues": {
                "summary": {"total_review_issues": 1},
                "recent_issues": [{"id": "prior-verdict"}],
            }
        },
    )
    assert errors
    assert "--attested-external refused" in errors[0]
