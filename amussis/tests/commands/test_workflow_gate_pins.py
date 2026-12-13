"""Regression pins for agent-workflow gate ergonomics.

Written fail-first: every test
below fails on the pre-fix tree for the reason stated in its docstring, and
passes after the owned fix lands. F8/F13.1 parser loci are cross-owner
(Sentinel partition) and are NOT pinned here.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.dev_workflow as dev_workflow_mod
import amussis.app.commands.helpers.guardrails as guardrails_mod
import amussis.app.commands.next.queue_flow as queue_flow_mod
import amussis.app.commands.next.render as next_render_mod
import amussis.app.commands.next.render_support as support_mod
import amussis.app.commands.plan.commit_log.dispatch as commit_log_mod
import amussis.app.commands.plan.triage.prompts.stage_prompts_instruction_shared as shared_mod
import amussis.app.commands.plan.triage.prompts.stage_prompts_validation as validation_mod
import amussis.app.commands.plan.triage.stages.strategize as strategize_mod
import amussis.app.commands.resolve.queue_guard as queue_guard_mod
import amussis.app.commands.scan.reporting.agent_context as agent_context_mod
from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.base.exception_sets import CommandError, PlanGateBlockedError, UsageError
from amussis.engine._plan.schema import empty_plan
from amussis.intelligence.narrative.core import NarrativeContext


# ---------------------------------------------------------------- Focus remedy

def _state_ab() -> dict:
    return {
        "work_items": {
            "a": {"id": "a", "status": "open", "detector": "smells", "summary": "A"},
            "b": {"id": "b", "status": "open", "detector": "smells", "summary": "B"},
        },
        "issues": {},
        "dimension_scores": {},
        "scan_count": 1,
    }


def _setup_queue_plan(tmp_path, monkeypatch, queue_order, clusters=None):
    from amussis.engine._plan.persistence import save_plan

    plan = empty_plan()
    plan["queue_order"] = queue_order
    plan["clusters"] = clusters or {}
    # monkeypatch project root resolution by writing via save_plan path param
    plan_path = tmp_path / "plan.json"
    save_plan(plan, plan_path)

    def fake_load(state=None):
        p = empty_plan()
        p["queue_order"] = queue_order
        p["clusters"] = clusters or {}
        return p

    monkeypatch.setattr(queue_guard_mod, "load_resolve_plan_access", lambda: SimpleNamespace(
        usable_plan=lambda behavior=None: fake_load(),
        plan=fake_load(),
        degraded=False,
    ))


def test_queue_guard_remedy_names_focus(tmp_path, monkeypatch, capsys):
    """Exit-3 remedy must offer `plan focus <cluster>` (pre-fix: absent)."""
    monkeypatch.setattr(queue_guard_mod, "colorize", lambda t, _s=None: t)
    _setup_queue_plan(tmp_path, monkeypatch, ["a", "b"])
    blocked = queue_guard_mod._check_queue_order_guard(_state_ab(), ["b"], "fixed")
    out = capsys.readouterr().out
    assert blocked is True
    assert "plan focus" in out
    assert "plan reorder" in out  # existing remedies stay


def test_cluster_card_names_focus(monkeypatch, capsys):
    """Cluster cards must offer `plan focus <cluster>` (pre-fix: absent)."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s=None: t)
    monkeypatch.setattr(next_render_mod, "colorize", lambda t, _s=None: t)
    item = {
        "id": "auto/dead-code",
        "kind": "cluster",
        "summary": "Remove dead code",
        "member_count": 2,
        "action_type": "auto_fix",
        "members": [{"id": "dead::a.py::f1", "file": "src/a.py"}],
        "primary_command": "amussis autofix dead_code --dry-run",
    }
    next_render_mod.render_terminal_items([item], {}, {}, group="item", explain=False)
    out = capsys.readouterr().out
    assert "plan focus" in out
    assert "auto/dead-code" in out


def test_cluster_action_commands_keyed():
    cmds = support_mod.cluster_action_commands("auto/dead-code")
    assert cmds["focus"] == "amussis plan focus auto/dead-code"


# ---------------------------------------------------------------- Force-resolve bypass

_BYPASS_NOTE = (
    "Skipping stale triage to unblock objective work; will re-triage "
    "before resolving any review items this cycle."
)


def test_gate_a_bypass_accepts_unified_note_confirm_contract(monkeypatch, capsys):
    """Gate A must accept --force-resolve --note (50+) --confirm synthesis.

    Pre-fix Gate A required --attest 30+ and printed an --attest template
    that fails the plan-resolve phrase pre-validator. Post-fix the unified
    contract is note+-confirm: synthesize the attestation exactly as
    cmd_plan_resolve does with --confirm, then the gate must accept it.
    """
    state = {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    synth = f"I have actually {_BYPASS_NOTE} and I am not gaming the score."
    assert validate_attestation(synth)
    guardrails_mod.require_triage_current_or_exit(
        state=state,
        plan=plan,
        patterns=["review::new"],
        bypass=True,
        attest=synth,
        note=_BYPASS_NOTE,
    )
    assert "bypassed" in capsys.readouterr().out.lower()


def test_gate_a_refusal_prints_unified_contract_not_attest_template():
    """Refusal text must print the note contract, never --attest template."""
    state = {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    with pytest.raises(PlanGateBlockedError) as exc:
        guardrails_mod.require_triage_current_or_exit(
            state=state, plan=plan, patterns=["review::new"], bypass=False
        )
    msg = str(exc.value)
    assert "--force-resolve --note" in msg
    assert "--confirm" in msg
    assert '--attest "I understand' not in msg


def test_gate_a_accepts_handwritten_attestation_with_valid_phrases():
    """Phrase-valid attestation with a different joiner must pass.

    The pre-validator predicate is phrases, not byte-equality to the
    --confirm synthesis; a hand-written --attest ("… I am not gaming…"
    without the "and I am" joiner) pairs with a 50+ note and bypasses.
    """
    state = {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    note = "Skipping stale triage to unblock objective work; will re-triage soon."
    result = guardrails_mod.require_triage_current_or_exit(
        state=state,
        plan=plan,
        patterns=["review::new"],
        bypass=True,
        attest=f"I have actually reviewed this {note} I am not gaming the score.",
        note=note,
    )
    # The gate's contract is ``None`` on acceptance and a raise on refusal:
    # reaching the assertion proves acceptance; the value pins the contract shape.
    assert result is None


def test_gate_a_attest_only_bypass_no_longer_accepted():
    """The old --attest-only bypass spelling must not pass the gate."""
    state = {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    with pytest.raises(PlanGateBlockedError):
        guardrails_mod.require_triage_current_or_exit(
            state=state,
            plan=plan,
            patterns=["review::new"],
            bypass=True,
            attest="I understand the plan may be stale and I accept the risk here",
            note="",
        )


# ---------------------------------------------------------------- CLI reference

def test_cli_reference_is_two_step_not_attestation_on_stage():
    """Printed reference must show --stage then --confirm (two-step)."""
    ref = shared_mod.format_cli_reference()
    assert "--stage reflect --report" in ref
    # Confirmation is a separate step carrying the attestation.
    assert "--confirm reflect" in ref
    assert "--confirm observe" in ref
    assert "--confirm organize" in ref
    assert "--confirm enrich" in ref
    assert "--confirm sense-check" in ref
    # The false single-step form must be gone.
    assert '--stage reflect --report "<strategy>" --attestation' not in ref
    assert '--stage observe --report "<analysis>" --attestation' not in ref


def test_cmd_stage_prompt_honours_output_only_flag(monkeypatch, capsys):
    """``cmd_stage_prompt`` honors stage_prompt_output_only.

    Pre-fix the handler ignores the dest entirely (self_record always).
    Post-fix, with output_only set, the prompt must carry the
    output-only preamble and no self-record CLI reference.
    Parser/cli.py registration is a cross-owner dependency (see report).
    """
    from amussis.app.commands.plan.triage.prompts.stage_prompts import cmd_stage_prompt
    from amussis.engine._plan.triage.prompt import TriageInput

    plan = empty_plan()
    state = {"scan_count": 1, "dimension_scores": {}, "work_items": {}}
    services = SimpleNamespace(
        load_plan=lambda: plan,
        command_runtime=lambda _a: SimpleNamespace(state=state),
        collect_triage_input=lambda *_a, **_k: TriageInput(
            review_issues={},
            objective_backlog_issues={},
            existing_clusters={},
            dimension_scores={},
            new_since_last=set(),
            resolved_since_last=set(),
            previously_dismissed=[],
            triage_version=1,
            resolved_issues={},
            completed_clusters=[],
        ),
    )
    args = argparse.Namespace(
        stage_prompt="observe",
        stage_prompt_preview=None,
        stage_prompt_output_only=True,
    )
    cmd_stage_prompt(args, services=services)
    out = capsys.readouterr().out
    assert "Do NOT run any" in out
    assert "## CLI Command Reference" not in out
    assert "mutates plan.json directly" not in out


# ---------------------------------------------------------------- Narrative context config

def test_3b_narrative_contexts_carry_config(monkeypatch):
    """Both NarrativeContext sites pass config (85-vs-95 divergence).

    Source-level pin: build_stage_prompt-style runtime construction is
    heavy; assert the module no longer constructs NarrativeContext
    without config, and that the execution sites thread inv.config.
    """
    import inspect

    src = inspect.getsource(queue_flow_mod._render_empty_queue_view)
    src2 = inspect.getsource(queue_flow_mod._render_non_empty_queue)
    assert "NarrativeContext(" in src and "config=" in src
    assert "NarrativeContext(" in src2 and "config=" in src2
    # QueueViewInvocation carries the config the narrative needs.
    assert "config" in queue_flow_mod.QueueViewInvocation.__dataclass_fields__


# ---------------------------------------------------------------- Agent header

def test_scan_instructions_print_without_any_env_var(monkeypatch, capsys):
    """Default-on: no agent-harness env var set still prints the full
    instruction block, and the obsolete rescan reminder never appears."""
    for var in (
        "AGENT", "CLAUDECODE", "AMUSSIS_AGENT", "GEMINI_CLI",
        "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_SANDBOX", "CURSOR_TRACE_ID",
    ):
        monkeypatch.delenv(var, raising=False)
    state = {"dimension_scores": {"naming_quality": {
        "score": 50.0, "strict": 40.0, "checks": 5, "failing": 3,
        "tier": 2, "detectors": {"dupes": {}},
    }}}
    agent_context_mod.print_llm_summary(state, badge_path=None, narrative=None)
    captured = capsys.readouterr()
    assert "INSTRUCTIONS FOR AGENTS" in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.err


def test_scan_instructions_suppressed_by_falsey_amussis_agent(monkeypatch, capsys):
    """AMUSSIS_AGENT=0 suppresses the instruction block entirely."""
    monkeypatch.setenv("AMUSSIS_AGENT", "0")
    state = {"dimension_scores": {"naming_quality": {
        "score": 50.0, "strict": 40.0, "checks": 5, "failing": 3,
        "tier": 2, "detectors": {"dupes": {}},
    }}}
    agent_context_mod.print_llm_summary(state, badge_path=None, narrative=None)
    captured = capsys.readouterr()
    assert "INSTRUCTIONS FOR AGENTS" not in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.out
    assert "set AMUSSIS_AGENT=1 and rescan" not in captured.err


def test_header_matches_skill_name(monkeypatch, capsys):
    """Printed header must be INSTRUCTIONS FOR AGENTS (SKILL.md spelling)."""
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    state = {"dimension_scores": {"naming_quality": {
        "score": 50.0, "strict": 40.0, "checks": 5, "failing": 3,
        "tier": 2, "detectors": {"dupes": {}},
    }}}
    agent_context_mod.print_llm_summary(state, badge_path=None, narrative=None)
    out = capsys.readouterr().out
    assert "INSTRUCTIONS FOR AGENTS" in out


# ---------------------------------------------------------------- Commit log recording

def _git_ok():
    return SimpleNamespace(available=True, branch="feat/x", head_sha="abc1234", has_uncommitted=False)


def _git_none():
    return SimpleNamespace(available=False, branch=None, head_sha=None, has_uncommitted=False)


def _record_args(**kw):
    base = {"sha": None, "branch": None, "note": None, "only": None}
    base.update(kw)
    return argparse.Namespace(**base)


def test_empty_record_with_open_queue_exits_blocked(monkeypatch, capsys):
    """Nothing to record + open queue -> exit 3 remedy (pre-fix: silent 0)."""
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s=None: t)
    monkeypatch.setattr(commit_log_mod, "detect_git_context", _git_ok)
    plan = {
        "uncommitted_issues": [],
        "commit_log": [],
        "queue_order": ["smells::a.py::fn"],
        "execution_log": [],
    }
    with pytest.raises(PlanGateBlockedError) as exc:
        commit_log_mod._cmd_commit_log_record(_record_args(), plan)
    assert exc.value.exit_code == 3
    assert "amussis next" in str(exc.value)


def test_empty_checked_before_head_detection(monkeypatch, capsys):
    """Empty selection wins over HEAD detection (pre-fix: HEAD error first)."""
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s=None: t)
    monkeypatch.setattr(commit_log_mod, "detect_git_context", _git_none)
    plan = {
        "uncommitted_issues": [],
        "commit_log": [],
        "queue_order": [],
        "execution_log": [],
    }
    # Clean queue + nothing to record: still a blocked refusal naming next,
    # never the HEAD UsageError.
    with pytest.raises(PlanGateBlockedError) as exc:
        commit_log_mod._cmd_commit_log_record(_record_args(), plan)
    assert exc.value.exit_code == 3


# ---------------------------------------------------------------- Focus dimensions

def _briefing(name: str = "nope_not_a_dimension") -> dict:
    return {
        "score_trend": "stable",
        "debt_trend": "stable",
        "executive_summary": "x" * 120,
        "observe_guidance": "y" * 60,
        "reflect_guidance": "z" * 60,
        "organize_guidance": "o" * 60,
        "sense_check_guidance": "s" * 60,
        "focus_dimensions": [{"name": name}],
    }


def test_invented_focus_dimension_refused():
    """Unknown focus-dimension name refused, listing valid keys."""
    scores = {"naming_quality": {"score": 40.0}, "Code quality": {"score": 80.0}}
    with pytest.raises(CommandError):
        strategize_mod._validate_focus_dimensions(_briefing(), scores)


def test_known_focus_dimension_accepted():
    scores = {"naming_quality": {"score": 40.0}}
    # Contract: ``None`` on acceptance, raise on an unknown dimension — reaching
    # the assertion proves acceptance; the value pins the contract shape.
    assert (
        strategize_mod._validate_focus_dimensions(_briefing("naming_quality"), scores)
        is None
    )


def test_empty_registry_vacuous_accept():
    """Vacuity: no dimension knowledge -> accept (matches observe style)."""
    assert (
        strategize_mod._validate_focus_dimensions(_briefing("anything"), {})
        is None
    )


# ---------------------------------------------------------------- Requirements truth

def test_reflect_requirements_do_not_claim_heading_check():
    """Requirements must not claim a heading check the validator lacks."""
    text = validation_mod.format_validation_requirements("reflect")
    assert "## Coverage Ledger" in text  # still taught as format guidance
    assert "advisory" in text.lower()
    assert "not heading-checked" in text.lower()


def test_observe_requirements_note_zero_issue_vacuity():
    text = validation_mod.format_validation_requirements("observe")
    assert "zero" in text.lower()


def test_enrich_detail_wording_matches_and_semantics():
    """Enrich detail rule is 80+ OR a path (vagueness), paths must exist."""
    text = validation_mod.format_validation_requirements("enrich")
    assert "80+ chars INCLUDING a file path" not in text
    assert "must exist on disk" in text


# ---------------------------------------------------------------- Dev workflow metrics

def test_focus_is_productive_not_bookkeeping():
    """Focus reclassified productive (pre-fix: in BOOKKEEPING_ACTIONS)."""
    assert "focus" in dev_workflow_mod.PRODUCTIVE_ACTIONS
    assert "focus" not in dev_workflow_mod.BOOKKEEPING_ACTIONS


def test_blocker_message_carried_into_metrics():
    """Top blocker message per stage+code surfaces in metrics."""
    events = [
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:00:00+00:00",
         "command": "plan", "subcommand": "triage", "outcome": "blocked_gate",
         "exit_code": 3, "error_code": "blocked",
         "message": "BLOCKED: 2 new review work item(s) have not been triaged."},
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:00:10+00:00",
         "command": "plan", "subcommand": "triage", "outcome": "blocked_gate",
         "exit_code": 3, "error_code": "blocked",
         "message": "BLOCKED: 2 new review work item(s) have not been triaged."},
    ]
    metrics = dev_workflow_mod.compute_workflow_metrics(events, [])
    blockers = metrics["totals"]["blocked_by_stage"]
    assert blockers["plan:triage"]["message"] == (
        "BLOCKED: 2 new review work item(s) have not been triaged."
    )
    assert blockers["plan:triage"]["count"] == 2
    table = dev_workflow_mod.render_workflow_table(metrics)
    assert "not been triaged" in table
