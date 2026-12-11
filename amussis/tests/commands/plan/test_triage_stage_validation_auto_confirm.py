"""Characterization tests for triage auto-confirm helper behavior."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.triage.validation.stage_policy import (
    ReflectAutoConfirmDeps,
    auto_confirm_observe_if_attested,
    auto_confirm_reflect_for_organize,
)
from amussis.base.exception_sets import PlanGateBlockedError


def _triage_input(*, dimension: str = "naming") -> SimpleNamespace:
    return SimpleNamespace(
        review_issues={
            "review::test.py::abc12345": {
                "detail": {"dimension": dimension},
            }
        },
        resolved_issues={},
    )


def test_auto_confirm_observe_requires_attestation(capsys) -> None:
    """Observe auto-confirm refuses when the attestation is missing."""
    plan = {}
    stages = {"observe": {"stage": "observe"}}

    with pytest.raises(PlanGateBlockedError) as excinfo:
        auto_confirm_observe_if_attested(
            plan=plan,
            stages=stages,
            attestation=None,
            triage_input=_triage_input(),
        )

    assert excinfo.value.exit_code == 3
    assert "Cannot reflect: observe stage not confirmed" in str(excinfo.value)
    assert "amussis plan triage --confirm observe" in str(excinfo.value)
    assert "--attestation" in str(excinfo.value)
    assert "Cannot reflect" not in capsys.readouterr().out
    assert "confirmed_at" not in stages["observe"]


def test_auto_confirm_observe_records_confirmation() -> None:
    """Observe auto-confirm writes confirmation fields when attestation is valid."""
    plan = {}
    stages = {"observe": {"stage": "observe"}}
    saved: list[dict] = []

    attestation = (
        "I have thoroughly reviewed the naming dimension issues and confirmed "
        "the analysis reflects the actual code evidence in this triage."
    )
    ok = auto_confirm_observe_if_attested(
        plan=plan,
        stages=stages,
        attestation=attestation,
        triage_input=_triage_input(),
        save_plan_fn=lambda p: saved.append(p),
        utc_now_fn=lambda: "2026-03-08T00:00:00Z",
    )

    assert ok is True
    assert stages["observe"]["confirmed_at"] == "2026-03-08T00:00:00Z"
    assert stages["observe"]["confirmed_text"] == attestation
    assert saved == [plan]


def test_auto_confirm_reflect_for_organize_records_confirmation() -> None:
    """Reflect auto-confirm validates attestation and writes confirmation fields."""
    plan = {
        "clusters": {
            "fix-naming": {
                "auto": False,
                "issue_ids": ["review::test.py::abc12345"],
            }
        }
    }
    stages = {
        "reflect": {
            "stage": "reflect",
            "report": "Cluster fix-naming handles review::test.py::abc12345 after code review.",
        }
    }
    saved: list[dict] = []

    attestation = (
        "I have thoroughly reviewed the naming dimension and the fix-naming "
        "cluster strategy is consistent with current code evidence and priorities."
    )
    ok = auto_confirm_reflect_for_organize(
        args=argparse.Namespace(),
        plan=plan,
        stages=stages,
        attestation=attestation,
        deps=ReflectAutoConfirmDeps(
            triage_input=_triage_input(),
            detect_recurring_patterns_fn=lambda _open, _resolved: {},
            save_plan_fn=lambda p: saved.append(p),
        ),
        utc_now_fn=lambda: "2026-03-08T00:00:00Z",
    )

    assert ok is True
    assert stages["reflect"]["confirmed_at"] == "2026-03-08T00:00:00Z"
    assert stages["reflect"]["confirmed_text"] == attestation
    assert saved == [plan]


def test_auto_confirm_reflect_for_organize_blocks_incomplete_accounting(capsys) -> None:
    plan = {"clusters": {}}
    stages = {
        "reflect": {
            "stage": "reflect",
            "report": "Cluster alpha handles review::test.py::abc12345 only.",
        }
    }

    with pytest.raises(PlanGateBlockedError) as excinfo:
        auto_confirm_reflect_for_organize(
            args=argparse.Namespace(),
            plan=plan,
            stages=stages,
            attestation=(
                "I have thoroughly reviewed the naming dimension and the strategy "
                "is consistent with current code evidence and priorities."
            ),
            deps=ReflectAutoConfirmDeps(
                triage_input=SimpleNamespace(
                    review_issues={
                        "review::test.py::abc12345": {"detail": {"dimension": "naming"}},
                        "review::test.py::def45678": {"detail": {"dimension": "naming"}},
                    },
                    resolved_issues={},
                ),
            ),
        )

    assert excinfo.value.exit_code == 3
    assert "account for every open review issue exactly once" in str(excinfo.value)
    assert "def45678" in str(excinfo.value)
    assert "account for every open review issue exactly once" not in capsys.readouterr().out
    assert "confirmed_at" not in stages["reflect"]


def _observe_auto_plan() -> dict:
    return {
        "clusters": {
            "fix-naming": {
                "auto": False,
                "issue_ids": ["review::test.py::abc12345"],
            }
        },
        "epic_triage_meta": {
            "issue_dispositions": {
                "review::test.py::def45678": {
                    "decision": "skip",
                    "target": "exaggerated",
                    "decision_source": "observe_auto",
                }
            }
        },
    }


def _two_issue_input() -> SimpleNamespace:
    return SimpleNamespace(
        review_issues={
            "review::test.py::abc12345": {"detail": {"dimension": "naming"}},
            "review::test.py::def45678": {"detail": {"dimension": "naming"}},
        },
        resolved_issues={},
    )


_ATTESTATION = (
    "I have thoroughly reviewed the naming dimension and the fix-naming "
    "cluster strategy is consistent with current code evidence and priorities."
)


def test_auto_confirm_reflect_for_organize_treats_observe_auto_as_accounted() -> None:
    """E2E-D1: reflect ledgers the genuine issue only; the observe-auto
    disposition in the unified map accounts for the exaggerated one, so the
    organize gate must not refuse correct reflect work (exit 3)."""
    plan = _observe_auto_plan()
    stages = {
        "reflect": {
            "stage": "reflect",
            "report": "Cluster fix-naming handles review::test.py::abc12345 after code review.",
        }
    }
    saved: list[dict] = []

    ok = auto_confirm_reflect_for_organize(
        args=argparse.Namespace(),
        plan=plan,
        stages=stages,
        attestation=_ATTESTATION,
        deps=ReflectAutoConfirmDeps(
            triage_input=_two_issue_input(),
            detect_recurring_patterns_fn=lambda _open, _resolved: {},
            save_plan_fn=lambda p: saved.append(p),
        ),
        utc_now_fn=lambda: "2026-03-08T00:00:00Z",
    )

    assert ok is True
    assert stages["reflect"]["missing_issue_ids"] == []
    assert stages["reflect"]["confirmed_at"] == "2026-03-08T00:00:00Z"
    assert saved == [plan]


def test_auto_confirm_reflect_still_blocks_missing_genuine_issue(capsys) -> None:
    """Anti-gaming: exempting observe-auto ids must not exempt genuine ones.
    The refusal must name the genuine missing issue and must not demand the
    observe-auto token the reflect prompt told the author to omit."""
    plan = _observe_auto_plan()
    stages = {
        "reflect": {
            "stage": "reflect",
            "report": "Cluster alpha strategy paragraph without any issue citations.",
        }
    }

    with pytest.raises(PlanGateBlockedError) as excinfo:
        auto_confirm_reflect_for_organize(
            args=argparse.Namespace(),
            plan=plan,
            stages=stages,
            attestation=_ATTESTATION,
            deps=ReflectAutoConfirmDeps(
                triage_input=_two_issue_input(),
                detect_recurring_patterns_fn=lambda _open, _resolved: {},
            ),
        )

    assert excinfo.value.exit_code == 3
    assert "abc12345" in str(excinfo.value)
    assert "def45678" not in str(excinfo.value)
    assert "confirmed_at" not in stages["reflect"]
