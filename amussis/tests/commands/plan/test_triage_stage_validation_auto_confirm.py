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
        open_issues={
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

    # An unconfirmed predecessor is a workflow gate, not a malformed argument:
    # exit 3, with the reason and both remediation hints on the exception and
    # nothing on stdout.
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
                    open_issues={
                        "review::test.py::abc12345": {"detail": {"dimension": "naming"}},
                        "review::test.py::def45678": {"detail": {"dimension": "naming"}},
                    },
                    resolved_issues={},
                ),
            ),
        )

    # What fails here is the RECORDED reflect report, not this command's own
    # argument, so re-running organize cannot clear it: a workflow gate (exit 3)
    # carrying the accounting reason and the missing token, with nothing on
    # stdout.
    assert excinfo.value.exit_code == 3
    assert "account for every open review issue exactly once" in str(excinfo.value)
    assert "def45678" in str(excinfo.value)
    assert "account for every open review issue exactly once" not in capsys.readouterr().out
    assert "confirmed_at" not in stages["reflect"]
