"""Tests for strategize stage lifecycle and compatibility wiring."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.stages.strategize as strategize_mod
from amussis.app.cli_support.parser_groups_plan_impl_sections_triage_commit_scan import (
    _add_triage_subparser,
)
from amussis.app.commands.plan.triage.stages.observe import cmd_stage_observe
from amussis.app.commands.plan.triage.workflow import run_triage_workflow
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.schema.constants import (
    TRIAGE_STAGE_IDS,
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
)
from amussis.engine._plan.persistence import load_plan, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.sync.triage import _inject_pending_triage_stages
from amussis.engine.plan_triage import compute_triage_progress


def _services(plan: dict, state: dict, state_file: Path | None = None):
    return SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(
            state=state, state_path=state_file
        ),
        load_plan=lambda: plan,
        save_plan=lambda _plan: None,
        append_log_entry=lambda *_args, **_kwargs: None,
    )


def _plan_file(tmp_path: Path, plan: dict) -> Path:
    """Seed the plan document the strategize commit will lock and rewrite."""
    plan_path = tmp_path / "plan.json"
    save_plan(plan, plan_path)
    return plan_path


def test_cmd_stage_strategize_persists_briefing_and_auto_confirms(
    monkeypatch, capsys, tmp_path
) -> None:
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {}}
    plan_path = _plan_file(tmp_path, plan)
    state = {"scan_count": 1, "scan_history": [], "dimension_scores": {}, "work_items": {}}
    events: list[dict] = []

    monkeypatch.setattr(strategize_mod, "load_progression", lambda: [])
    monkeypatch.setattr(strategize_mod, "append_progression_event", lambda event: events.append(event))
    monkeypatch.setattr(
        strategize_mod,
        "collect_strategist_input",
        lambda *_args, **_kwargs: SimpleNamespace(
            rework_loops=[],
            score_trajectory=SimpleNamespace(trend="stable"),
            debt_trajectory=SimpleNamespace(trend="stable"),
        ),
    )

    strategize_mod.cmd_stage_strategize(
        argparse.Namespace(
            report=(
                '{"score_trend":"stable","debt_trend":"stable",'
                '"executive_summary":"'
                + ("x" * 120)
                + '","observe_guidance":"'
                + ("y" * 60)
                + '","reflect_guidance":"'
                + ("z" * 60)
                + '","organize_guidance":"'
                + ("o" * 60)
                + '","sense_check_guidance":"'
                + ("s" * 60)
                + '","focus_dimensions":[{"name":"naming","reason":"high headroom","trend":"stagnant","headroom":20}],'
                '"anti_patterns":[{"type":"rework","description":"loop","evidence":["same files"]}]}'
            )
        ),
        services=_services(plan, state, tmp_path / "state.json"),
    )

    persisted = load_plan(plan_path)
    briefing = persisted["epic_triage_meta"]["strategist_briefing"]
    record = persisted["epic_triage_meta"]["triage_stages"]["strategize"]
    assert briefing["score_trend"] == "stable"
    assert record["confirmed_at"]
    assert record["confirmed_text"] == "auto-confirmed"
    assert events and events[0]["event_type"] == "strategist_complete"
    assert "auto-confirmed" in capsys.readouterr().out


def test_cmd_stage_strategize_forwards_auto_start_attestation(
    monkeypatch, tmp_path
) -> None:
    plan = empty_plan()
    plan["epic_triage_meta"] = {"triage_stages": {}}
    plan_path = _plan_file(tmp_path, plan)
    state = {"scan_count": 1, "scan_history": [], "dimension_scores": {}, "work_items": {}}
    captured: dict[str, object] = {}

    def start_triage(_plan, **kwargs):
        captured["attestation"] = kwargs["attestation"]
        _plan["queue_order"] = list(TRIAGE_STAGE_IDS)
        save_plan(_plan, plan_path)
        return SimpleNamespace(status="started")

    monkeypatch.setattr(strategize_mod, "ensure_triage_started", start_triage)
    monkeypatch.setattr(strategize_mod, "load_progression", lambda: [])
    monkeypatch.setattr(
        strategize_mod,
        "collect_strategist_input",
        lambda *_args, **_kwargs: SimpleNamespace(
            rework_loops=[],
            score_trajectory=SimpleNamespace(trend="stable"),
            debt_trajectory=SimpleNamespace(trend="stable"),
        ),
    )

    strategize_mod.cmd_stage_strategize(
        argparse.Namespace(
            attestation="I reviewed the objective backlog before starting triage.",
            report=(
                '{"score_trend":"stable","debt_trend":"stable",'
                '"executive_summary":"'
                + ("x" * 120)
                + '","observe_guidance":"'
                + ("y" * 60)
                + '","reflect_guidance":"'
                + ("z" * 60)
                + '","organize_guidance":"'
                + ("o" * 60)
                + '","sense_check_guidance":"'
                + ("s" * 60)
                + '","focus_dimensions":[{"name":"naming"}]}'
            ),
        ),
        services=_services(plan, state, tmp_path / "state.json"),
    )

    assert captured == {
        "attestation": "I reviewed the objective backlog before starting triage."
    }
    assert (
        load_plan(plan_path)["epic_triage_meta"]["triage_stages"]["strategize"]["stage"]
        == "strategize"
    )


def test_observe_is_blocked_until_strategize_is_recorded(capsys) -> None:
    plan = {"queue_order": list(TRIAGE_STAGE_IDS), "epic_triage_meta": {"triage_stages": {}}, "execution_log": [], "commit_log": []}
    state = {"work_items": {}}

    progress = compute_triage_progress(plan["epic_triage_meta"]["triage_stages"])
    assert progress.current_stage == "strategize"

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_stage_observe(
            argparse.Namespace(report="x" * 120, attestation=None),
            services=_services(plan, state),
            has_triage_in_queue_fn=lambda _plan: True,
            inject_triage_stages_fn=lambda _plan: None,
        )
    assert excinfo.value.exit_code == 3
    assert "Cannot observe: strategize stage not complete." in str(excinfo.value)
    assert "Cannot observe: strategize stage not complete." not in capsys.readouterr().out


def test_stored_stage_map_is_the_only_view_no_phantom_strategize() -> None:
    """A run that never did strategize must not read as if it had.

    Pinned to the contract, not to the old behaviour: the legacy tolerance
    that synthesized ``{"strategize": {"confirmed_at": "legacy"}}`` was
    removed because every consumer of the stage view inherited the lie —
    the dashboard showed strategize confirmed, the queue stopped injecting
    ``triage::strategize``, and ``--complete`` finalized a plan whose first
    stage never ran.
    """
    legacy_meta = {
        "triage_stages": {
            "observe": {"stage": "observe", "report": "ok", "confirmed_at": "2026-03-01T00:00:00+00:00"},
            "reflect": {"stage": "reflect", "report": "ok"},
        }
    }
    confirmed = confirmed_triage_stage_names(legacy_meta)
    recorded_unconfirmed = recorded_unconfirmed_triage_stage_names(legacy_meta)
    progress = compute_triage_progress(legacy_meta["triage_stages"])

    assert "strategize" not in confirmed
    assert "strategize" not in recorded_unconfirmed
    assert progress.current_stage == "strategize"

    order: list[str] = []
    injected = _inject_pending_triage_stages(order, confirmed)
    assert "triage::strategize" in injected


def test_cli_accepts_stage_and_stage_prompt_and_confirm() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    _add_triage_subparser(sub)

    parsed = parser.parse_args(["triage", "--stage", "strategize", "--report", "{}"])
    assert parsed.stage == "strategize"

    parsed_prompt = parser.parse_args(["triage", "--stage-prompt", "strategize"])
    assert parsed_prompt.stage_prompt == "strategize"

    parsed_reqs = parser.parse_args(["triage", "--stage", "reflect", "--show-requirements"])
    assert parsed_reqs.stage == "reflect"
    assert parsed_reqs.show_requirements is True

    parsed_confirm = parser.parse_args(["triage", "--confirm", "strategize"])
    assert parsed_confirm.confirm == "strategize"


def test_show_requirements_prints_stage_without_loading_state(capsys) -> None:
    calls = {"runtime": 0}

    services = SimpleNamespace(
        command_runtime=lambda _args: calls.__setitem__("runtime", calls["runtime"] + 1),
    )

    run_triage_workflow(
        argparse.Namespace(stage="reflect", show_requirements=True),
        services=services,
        require_issue_inventory_fn=lambda _state: True,
    )

    out = capsys.readouterr().out
    assert "# reflect" in out
    assert "Coverage Ledger" in out
    assert calls["runtime"] == 0


def test_strategize_commit_does_not_rerotate_after_a_lifecycle_save(tmp_path) -> None:
    """Auto-start owns the rotation; the commit save must not overwrite ``.bak``.

    The lifecycle save inside one command is the transaction's first write, so
    ``plan.json.bak`` already holds the document the command started from when
    the commit lands. A second rotation would replace it with the injected
    intermediate.
    """
    from amussis.app.commands.plan.save_transaction import PlanSaveTransaction

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state-python.json"
    plan_file = state_dir / "plan.json"
    plan = empty_plan()
    plan["epic_triage_meta"] = {"triage_stages": {}}
    save_plan(plan)
    before = plan_file.read_bytes()

    transaction = PlanSaveTransaction(save_plan)
    injected = load_plan()
    injected["queue_order"] = ["triage::strategize"]
    transaction(injected)

    services = SimpleNamespace(
        save_plan=transaction,
        append_log_entry=lambda *_args, **_kwargs: None,
    )
    strategize_mod._commit_strategize_stage(
        resolved_services=services,
        runtime=SimpleNamespace(state={}, state_path=state_file),
        report="{}",
        briefing={"score_trend": "stable"},
        is_reuse=False,
        strategic_issues=[],
    )

    assert plan_file.with_suffix(".json.bak").read_bytes() == before


def test_strategize_commit_still_rotates_for_a_custom_state_path(tmp_path) -> None:
    """Rotation suppression must not leak across files.

    With ``--state`` outside the default directory the commit writes a
    different ``plan.json`` than the lifecycle save did. That file has no
    backup yet, so the commit must rotate normally.
    """
    from amussis.app.commands.plan.save_transaction import PlanSaveTransaction

    state_file = tmp_path / "state.json"
    custom_plan = tmp_path / "plan.json"
    plan = empty_plan()
    plan["epic_triage_meta"] = {"triage_stages": {}}
    save_plan(plan, custom_plan)
    before = custom_plan.read_bytes()

    transaction = PlanSaveTransaction(save_plan)
    transaction(empty_plan())

    services = SimpleNamespace(
        save_plan=transaction,
        append_log_entry=lambda *_args, **_kwargs: None,
    )
    strategize_mod._commit_strategize_stage(
        resolved_services=services,
        runtime=SimpleNamespace(state={}, state_path=state_file),
        report="{}",
        briefing={"score_trend": "stable"},
        is_reuse=False,
        strategic_issues=[],
    )

    assert custom_plan.with_suffix(".json.bak").read_bytes() == before


def test_strategize_mixed_commit_does_not_rerotate_plan_after_transaction_save(
    tmp_path,
) -> None:
    """The state+plan door joins the plan transaction's rotation suppression.

    ``strategize`` with strategic work items saves through
    ``mutate_state_and_plan`` after an earlier lifecycle save may already have
    rotated ``plan.json.bak``. Without the switch the mixed save rotated it
    again, replacing the command-start document with the injected intermediate.
    """
    from amussis.app.commands.plan.save_transaction import PlanSaveTransaction
    from amussis.engine._state.persistence import load_state, save_state
    from amussis.engine._state.schema import empty_state

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state-python.json"
    plan_file = state_dir / "plan.json"

    state = empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 1
    save_state(state, state_file)
    plan = empty_plan()
    plan["epic_triage_meta"] = {"triage_stages": {}}
    save_plan(plan)
    save_plan(plan)

    transaction = PlanSaveTransaction(save_plan)
    injected = load_plan()
    injected["queue_order"] = ["triage::strategize"]
    transaction(injected)
    before = plan_file.with_suffix(".json.bak").read_bytes()

    services = SimpleNamespace(
        save_plan=transaction,
        append_log_entry=lambda *_args, **_kwargs: None,
    )
    commit = strategize_mod._commit_strategize_stage(
        resolved_services=services,
        runtime=SimpleNamespace(state=state, state_path=state_file),
        report="{}",
        briefing={"score_trend": "stable"},
        is_reuse=False,
        strategic_issues=[
            {
                "identifier": "demo",
                "priority": "high",
                "summary": "s",
                "recommendation": "r",
                "dimensions_affected": ["naming"],
            }
        ],
    )

    assert commit.created == 1
    assert plan_file.with_suffix(".json.bak").read_bytes() == before
    assert "strategy::demo" in load_state(state_file)["work_items"]
