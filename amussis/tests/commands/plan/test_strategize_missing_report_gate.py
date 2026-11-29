"""The strategize missing-report refusal must exit NON-ZERO with the reason on stderr.

Wave 66 DxCli B2 / Lifecycle H. Every domain-gate refusal in the triage package
ended ``print(colorize(..., "red"))`` followed by a bare ``return``: prose on
stdout, exit **0**. Anything sequencing the stages off the machine contract read
that as a cleared gate and walked on to the next stage.

``cmd_stage_strategize`` was the last site of that idiom still standing after the
per-stage conversions, and it carried a second defect beside it: an
``if briefing is None: return`` guard contradicting ``_parse_briefing``, which
raises on every rejection branch, so the guard was unreachable dead code left
over from the pre-conversion shape.

The seven ``_parse_briefing`` validation branches are pinned in
``test_strategize_gate.py``; this file pins the missing-input guard, which had no
coverage anywhere in the suite, and the contract that made the dead branch
removable.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext

import pytest

import amussis.app.commands.plan.triage.command as triage_mod
import amussis.app.commands.plan.triage.stages.strategize as strategize_mod
from amussis.app.commands.plan.triage.services import TriageServices
from amussis.base.exception_sets import TriageValidationError
from amussis.engine._plan.constants import TRIAGE_STAGE_IDS
from amussis.engine._plan.schema import empty_plan

REFUSAL_HEADLINE = "--report is required for --stage strategize."
REFUSAL_REMEDY = "Provide the strategist JSON briefing payload."


def _state() -> dict:
    issues = {
        f"review::src/mod{i}.py::name_{i}": {
            "status": "open",
            "detector": "review",
            "file": f"src/mod{i}.py",
            "summary": f"Review issue {i}",
            "confidence": "medium",
            "tier": 2,
            "detail": {"dimension": "naming_quality"},
        }
        for i in range(5)
    }
    return {"issues": issues, "scan_count": 5, "dimension_scores": {}}


def _queued_plan() -> dict:
    """Triage already in the queue, strategize NOT yet recorded.

    A populated queue keeps the auto-start branch out of the path under test, so
    the only thing that can refuse is the missing-report guard.
    """
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    return plan


def _fake_args(**overrides) -> argparse.Namespace:
    defaults = {
        "lang": None,
        "path": ".",
        "confirm": None,
        "attestation": None,
        "confirmed": None,
        "stage": None,
        "report": None,
        "complete": False,
        "confirm_existing": False,
        "strategy": None,
        "note": None,
        "start": False,
        "dry_run": False,
        "run_stages": False,
        "runner": "codex",
        "report_file": None,
        "only_stages": None,
        "stage_prompt": None,
        "stage_prompt_preview": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _patch_entry(monkeypatch, plan, state, saved):
    """Route ``plan triage`` through fakes, recording every plan persist."""
    services = TriageServices(
        command_runtime=lambda _args: type("Ctx", (), {"state": state, "config": {}})(),
        load_plan=lambda *a, **kw: plan,
        save_plan=lambda p, *a, **kw: saved.append(p),
        collect_triage_input=lambda p, s: type("TI", (), {
            "open_issues": s.get("issues", {}),
            "resolved_issues": {},
            "new_since_last": [],
            "resolved_since_last": [],
            "existing_clusters": {},
        })(),
        detect_recurring_patterns=lambda _a, _b: {},
        append_log_entry=lambda *a, **kw: None,
        extract_issue_citations=lambda text, ids: set(),
        build_triage_prompt=lambda si: "prompt",
        # The real plan_lock is non-reentrant and resolves the project dir; a
        # no-op scope keeps this hermetic.
        plan_lock=lambda: nullcontext(),
    )
    monkeypatch.setattr(triage_mod, "default_triage_services", lambda: services)
    monkeypatch.setattr(triage_mod, "require_issue_inventory", lambda s: True)


class TestStrategizeMissingReportGate:
    # Only falsy reports reach the guard: ``resolve_reusable_report`` passes any
    # truthy string through, so a whitespace-only ``--report "   "`` clears it and
    # is rejected downstream by ``_parse_briefing`` as invalid JSON instead --
    # still exit 2, just a different reason.
    @pytest.mark.parametrize("report", [None, ""])
    def test_absent_or_empty_report_raises_usage(self, monkeypatch, capsys, report):
        plan, state, saved = _queued_plan(), _state(), []
        _patch_entry(monkeypatch, plan, state, saved)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(_fake_args(stage="strategize", report=report))

        # Missing required *input* is usage (exit 2), not a workflow block (3).
        assert excinfo.value.exit_code == 2
        assert REFUSAL_HEADLINE in str(excinfo.value)
        assert REFUSAL_REMEDY in str(excinfo.value)

        # The reason travels on the exception, so the CLI emits it to stderr;
        # stdout carries no refusal prose.
        out = capsys.readouterr().out
        assert REFUSAL_HEADLINE not in out
        assert REFUSAL_REMEDY not in out
        assert "--report" not in out

        # A refused stage persists nothing.
        assert saved == []

    def test_reusable_report_from_an_existing_stage_still_passes_the_guard(self, monkeypatch, capsys):
        """The guard keys on the RESOLVED report, not the raw flag.

        ``resolve_reusable_report`` substitutes a previously recorded strategize
        report when ``--report`` is omitted, so a re-run without the flag must
        NOT be refused for a missing report -- otherwise the fix would reject a
        legitimate reuse.
        """
        plan, state, saved = _queued_plan(), _state(), []
        plan["epic_triage_meta"] = {
            "triage_stages": {
                "strategize": {
                    "stage": "strategize",
                    "report": "{}",
                    "timestamp": "2026-06-01T00:00:00Z",
                }
            }
        }
        _patch_entry(monkeypatch, plan, state, saved)

        # The resolved report is "{}", so the guard is cleared and the failure
        # (if any) comes from briefing validation instead -- never from the
        # missing-report refusal.
        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(_fake_args(stage="strategize", report=None))

        assert REFUSAL_HEADLINE not in str(excinfo.value)
        assert REFUSAL_HEADLINE not in capsys.readouterr().out


class TestBriefingHasNoSilentRejectionPath:
    """Why ``if briefing is None: return`` was dead, not merely untidy.

    The caller branched on a ``None`` that ``_parse_briefing`` can no longer
    produce: every rejection raises. Leaving the branch standing documented the
    old exit-0 contract inside a module that had stopped honouring it, and a
    future reader would have trusted the branch over the raise.
    """

    @pytest.mark.parametrize("report", [
        "not json at all",
        "[1, 2, 3]",
        '{"score_trend": "stable"}',
        '{"score_trend": "worse", "debt_trend": "stable", "executive_summary": "' + "x" * 200 + '", '
        '"observe_guidance": "' + "y" * 200 + '", "reflect_guidance": "' + "z" * 200 + '", '
        '"organize_guidance": "' + "w" * 200 + '", "sense_check_guidance": "' + "v" * 200 + '", '
        '"focus_dimensions": []}',
    ])
    def test_rejected_briefing_raises_instead_of_returning_none(self, report):
        with pytest.raises(TriageValidationError) as excinfo:
            strategize_mod._parse_briefing(report)
        assert excinfo.value.exit_code == 2

    def test_the_caller_no_longer_branches_on_none(self):
        """Pin the removal: no ``None`` sentinel is threaded back to the caller."""
        import inspect

        source = inspect.getsource(strategize_mod.cmd_stage_strategize)
        assert "if briefing is None" not in source
        assert source.count("raise refuse_usage(") >= 1
