"""Direct tests for observe/reflect/organize stage flow module."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.stages.observe as observe_mod
import amussis.app.commands.plan.triage.stages.organize as organize_mod
import amussis.app.commands.plan.triage.stages.reflect as reflect_mod
from amussis.base.exception_sets import PlanGateBlockedError, TriageValidationError


def _args(**overrides) -> argparse.Namespace:
    base = {"report": None, "attestation": None}
    base.update(overrides)
    return argparse.Namespace(**base)


def _services(
    plan: dict,
    *,
    state: dict | None = None,
    open_issues: dict | None = None,
    resolved_issues: dict | None = None,
):
    saved: list[dict] = []
    logs: list[tuple[str, dict]] = []
    state_obj = state or {}
    return SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state=state_obj),
        load_plan=lambda: plan,
        save_plan=lambda current: saved.append(current.copy()),
        collect_triage_input=lambda _plan, _state: SimpleNamespace(
            open_issues=open_issues or {},
            resolved_issues=resolved_issues or {},
        ),
        extract_issue_citations=lambda _report, _valid_ids: set(),
        append_log_entry=lambda _plan, action, **kwargs: logs.append((action, kwargs)),
        detect_recurring_patterns=lambda _open, _resolved: {},
    ), saved, logs


def test_observe_autostarts_planning_and_requires_report(monkeypatch, capsys) -> None:
    plan = {"epic_triage_meta": {}}
    services, saved, _logs = _services(plan)
    called: list[str] = []
    monkeypatch.setattr(observe_mod, "_print_observe_report_requirement", lambda: called.append("required"))

    def _inject_started_plan(current_plan: dict) -> None:
        current_plan.setdefault("queue_order", []).append("workflow::observe")
        current_plan.setdefault("epic_triage_meta", {}).setdefault("triage_stages", {})["strategize"] = {
            "stage": "strategize",
            "report": "{}",
            "confirmed_at": "t",
            "confirmed_text": "auto-confirmed",
        }

    with pytest.raises(TriageValidationError) as excinfo:
        observe_mod._cmd_stage_observe(
            _args(report=None),
            services=services,
            has_triage_in_queue_fn=lambda _plan: False,
            inject_triage_stages_fn=_inject_started_plan,
        )

    # The missing --report is this command's own argument: a usage refusal
    # (exit 2) carried on the exception, never as stdout prose.
    assert excinfo.value.exit_code == 2
    assert "--report is required for --stage observe" in str(excinfo.value)
    assert "--report is required" not in capsys.readouterr().out
    # The requirement renderer is still reached to build that refusal.
    assert called == ["required"]
    assert saved  # planning mode auto-start save happened
    assert "workflow::observe" in plan.get("queue_order", [])


def test_observe_zero_issue_path_records_stage_and_saves(monkeypatch) -> None:
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "strategize": {
                    "stage": "strategize",
                    "report": "{}",
                    "confirmed_at": "t",
                    "confirmed_text": "auto-confirmed",
                }
            }
        }
    }
    services, saved, _logs = _services(plan)
    monkeypatch.setattr(observe_mod, "record_observe_stage", lambda stages, **_k: stages.setdefault("observe", {}) or [])

    observe_mod._cmd_stage_observe(
        _args(report="short but valid"),
        services=services,
        has_triage_in_queue_fn=lambda _plan: True,
        inject_triage_stages_fn=lambda _plan: None,
    )

    assert saved
    assert "observe" in plan["epic_triage_meta"]["triage_stages"]


def test_reflect_exits_when_triage_not_in_queue(monkeypatch, capsys) -> None:
    plan = {"epic_triage_meta": {"triage_stages": {}}}
    services, _saved, _logs = _services(plan)
    monkeypatch.setattr(reflect_mod, "has_triage_in_queue", lambda _plan: False)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        reflect_mod._cmd_stage_reflect(_args(report="r" * 120), services=services)
    err = capsys.readouterr()
    # An empty queue is a workflow gate: exit 3, reason on the exception, not stdout.
    assert excinfo.value.exit_code == 3
    assert "No planning stages in the queue" in str(excinfo.value)
    assert "No planning stages in the queue" not in err.out


def test_reflect_humanized_dimension_name_passes_recurring_gate_hits_accounting(monkeypatch, capsys) -> None:
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {
                    "report": "x" * 120,
                    "confirmed_at": "2026-03-09T00:00:00Z",
                }
            }
        }
    }
    services, _saved, _logs = _services(plan, open_issues={"review::type_safety::aabbccdd": {}})
    services.detect_recurring_patterns = lambda _open, _resolved: {
        "type_safety": {"open": ["review::type_safety::aabbccdd"], "resolved": []}
    }
    monkeypatch.setattr(reflect_mod, "has_triage_in_queue", lambda _plan: True)
    monkeypatch.setattr(reflect_mod, "auto_confirm_observe_if_attested", lambda **_kwargs: True)
    monkeypatch.setattr(reflect_mod, "validate_stage_report_length", lambda **_kwargs: True)

    with pytest.raises(TriageValidationError) as excinfo:
        reflect_mod._cmd_stage_reflect(
            _args(report="Type safety remains important, but this does not use the validator key."),
            services=services,
        )
    err = capsys.readouterr()

    # Accepting the catalog display name is INTENDED: a reflect report
    # legitimately refers to a dimension by its human name ("Type safety"), and
    # forcing the internal key ``type_safety`` would be the bug. So the
    # recurring-pattern gate passes here (paired with the two accept tests
    # below) and the submission falls through to the accounting gate. That gate
    # refuses this command's own report — exit 2, on the exception, with nothing
    # on stdout — because the ledger never accounts for aabbccdd.
    assert excinfo.value.exit_code == 2
    assert "account for every open review issue exactly once" in str(excinfo.value)
    assert "aabbccdd" in str(excinfo.value)
    assert "account for every open review issue exactly once" not in err.out
    assert "reflect" not in plan["epic_triage_meta"]["triage_stages"]


def test_organize_exits_when_reflect_requirement_not_met(monkeypatch, capsys) -> None:
    # observe is recorded, so the real prerequisite walk reaches reflect — and
    # reflect is the stage that is missing. No double stands in for the gate:
    # the production helper is what refuses.
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {
                    "report": "x" * 120,
                    "confirmed_at": "2026-03-09T00:00:00Z",
                }
            }
        },
        "clusters": {},
    }
    services, _saved, _logs = _services(plan, state={"issues": {}})
    monkeypatch.setattr(organize_mod, "has_triage_in_queue", lambda _plan: True)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_mod._cmd_stage_organize(_args(report="organized"), services=services)
    err = capsys.readouterr()
    # A missing predecessor is a workflow gate: exit 3, reason on the exception.
    assert excinfo.value.exit_code == 3
    assert "Cannot organize: reflect stage not complete" in str(excinfo.value)
    assert "plan triage --stage reflect" in str(excinfo.value)
    assert "Cannot organize" not in err.out
    assert not _saved  # the refusal precedes any plan write


def test_organize_records_zero_issue_noop_batch(monkeypatch) -> None:
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "reflect": {
                    "report": "x" * 150,
                    "confirmed_at": "2026-03-10T00:00:00Z",
                    "timestamp": "2026-03-10T00:00:00Z",
                }
            }
        },
        "clusters": {},
    }
    services, saved, logs = _services(plan, state={"issues": {}})
    monkeypatch.setattr(organize_mod, "has_triage_in_queue", lambda _plan: True)
    monkeypatch.setattr(organize_mod, "_require_reflect_stage_for_organize", lambda _stages: True)
    monkeypatch.setattr(organize_mod, "auto_confirm_reflect_for_organize", lambda **_kwargs: True)

    organize_mod._cmd_stage_organize(
        _args(
            report=(
                "Organize remained intentionally empty for this batch because the current triage "
                "state has zero open review issues, zero skip candidates, and no review work to cluster."
            )
        ),
        services=services,
    )

    assert saved
    assert "organize" in plan["epic_triage_meta"]["triage_stages"]
    assert any(action == "triage_organize" for action, _kwargs in logs)


def test_public_stage_entrypoints_remain_callable(monkeypatch, capsys) -> None:
    called: list[str] = []
    services, _saved, _logs = _services({"epic_triage_meta": {"triage_stages": {}}})

    def _record_observe_start(*_args, **_kwargs):
        called.append("observe")
        return SimpleNamespace(status="blocked")

    monkeypatch.setattr(reflect_mod, "_cmd_stage_reflect", lambda *args, **kwargs: called.append("reflect"))
    monkeypatch.setattr(organize_mod, "_cmd_stage_organize", lambda *args, **kwargs: called.append("organize"))
    monkeypatch.setattr(observe_mod, "ensure_triage_started", _record_observe_start)

    args = _args()
    # A refused triage auto-start is a workflow gate: the public entrypoint
    # raises exit 3 now instead of printing prose and returning.
    with pytest.raises(PlanGateBlockedError) as excinfo:
        observe_mod.cmd_stage_observe(args, services=services)
    assert excinfo.value.exit_code == 3
    assert "Triage cannot start yet" in str(excinfo.value)
    assert "Triage cannot start yet" not in capsys.readouterr().out
    reflect_mod.cmd_stage_reflect(args)
    organize_mod.cmd_stage_organize(args)

    # Every public entrypoint must reach its real work: observe delegates to
    # triage auto-start, reflect/organize to their stage implementations.
    assert called == ["observe", "reflect", "organize"]


def test_reflect_rejects_incomplete_issue_accounting(monkeypatch, capsys) -> None:
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {
                    "report": "x" * 120,
                    "confirmed_at": "2026-03-09T00:00:00Z",
                }
            }
        }
    }
    open_issues = {
        "review::design::aaaabbbb": {"status": "open"},
        "review::design::ccccdddd": {"status": "open"},
    }
    services, _saved, _logs = _services(plan, open_issues=open_issues)
    monkeypatch.setattr(reflect_mod, "has_triage_in_queue", lambda _plan: True)

    with pytest.raises(TriageValidationError) as excinfo:
        reflect_mod._cmd_stage_reflect(
            _args(
                report=(
                    "Cluster alpha will handle aaaabbbb in src/a.ts after reviewing the current "
                    "resolved history and recurring dimensions. " * 2
                )
            ),
            services=services,
        )

    err = capsys.readouterr()
    # The report is this command's own argument, so the accounting refusal is a
    # usage error (exit 2) carried on the exception; stdout keeps nothing.
    assert excinfo.value.exit_code == 2
    assert "account for every open review issue exactly once" in str(excinfo.value)
    assert "Missing: ccccdddd" in str(excinfo.value)
    assert "Duplicated: aaaabbbb" in str(excinfo.value)
    assert "account for every open review issue exactly once" not in err.out
    assert "reflect" not in plan["epic_triage_meta"]["triage_stages"]


def test_reflect_preserves_observe_auto_disposition_during_fresh_persist(
    monkeypatch,
) -> None:
    plan = {
        "epic_triage_meta": {
            "issue_dispositions": {
                "review::naming::bbbb2222": {
                    "verdict": "false positive",
                    "decision": "skip",
                    "target": "duplicate-work",
                    "decision_source": "observe_auto",
                },
            },
            "triage_stages": {
                "observe": {
                    "report": "x" * 120,
                    "confirmed_at": "2026-03-09T00:00:00Z",
                }
            },
        }
    }
    open_issues = {
        "review::complexity::aaaa1111": {"status": "open"},
        "review::naming::bbbb2222": {"status": "open"},
    }
    services, saved, _logs = _services(plan, open_issues=open_issues)
    monkeypatch.setattr(reflect_mod, "has_triage_in_queue", lambda _plan: True)
    monkeypatch.setattr(reflect_mod, "auto_confirm_observe_if_attested", lambda **_kwargs: True)
    monkeypatch.setattr(reflect_mod, "validate_stage_report_length", lambda **_kwargs: True)
    monkeypatch.setattr(reflect_mod, "_validate_recurring_dimension_mentions", lambda **_kwargs: None)

    accepted = reflect_mod._cmd_stage_reflect(
        _args(
            report=(
                "## Coverage Ledger\n"
                '- aaaa1111 -> cluster "cluster-alpha"\n'
                '- bbbb2222 -> skip "duplicate-work"\n'
                "## Strategy\n"
                "Cluster alpha handles the real complexity issue while observe-auto remains skipped."
            )
        ),
        services=services,
    )

    assert accepted is True
    dispositions = plan["epic_triage_meta"]["issue_dispositions"]
    assert dispositions["review::complexity::aaaa1111"]["decision"] == "cluster"
    assert dispositions["review::complexity::aaaa1111"]["target"] == "cluster-alpha"
    assert dispositions["review::complexity::aaaa1111"]["decision_source"] == "reflect"
    assert dispositions["review::naming::bbbb2222"]["decision"] == "skip"
    assert dispositions["review::naming::bbbb2222"]["target"] == "duplicate-work"
    assert dispositions["review::naming::bbbb2222"]["decision_source"] == "observe_auto"
    ledger = plan["epic_triage_meta"]["triage_stages"]["reflect"]["disposition_ledger"]
    assert [entry["issue_id"] for entry in ledger] == ["review::complexity::aaaa1111"]
    assert saved


def test_reflect_recurring_dimension_accepts_catalog_display_label() -> None:
    # The gate refuses by raising, so acceptance is "returns None and raises
    # nothing" — the catalog display name counts as mentioning the pattern.
    assert reflect_mod._validate_recurring_dimension_mentions(
        report="The strategy directly addresses the High elegance rework pattern.",
        recurring_dims=["high_level_elegance"],
        recurring={"high_level_elegance": {"open": ["open"], "resolved": ["resolved"]}},
    ) is None


def test_reflect_recurring_dimension_accepts_canonical_snake_case() -> None:
    assert reflect_mod._validate_recurring_dimension_mentions(
        report="The strategy directly addresses the high_level_elegance rework pattern.",
        recurring_dims=["high_level_elegance"],
        recurring={"high_level_elegance": {"open": ["open"], "resolved": ["resolved"]}},
    ) is None


def test_reflect_recurring_dimension_refuses_an_unaddressed_pattern() -> None:
    # The accepting pair only proves the gate stays quiet; this proves it fires.
    # The report is this command's own argument, so the refusal is usage (exit 2)
    # and it carries the per-pattern counts the caller must address.
    with pytest.raises(TriageValidationError) as excinfo:
        reflect_mod._validate_recurring_dimension_mentions(
            report="The strategy covers everything except the looping patterns.",
            recurring_dims=["high_level_elegance"],
            recurring={"high_level_elegance": {"open": ["open"], "resolved": ["resolved"]}},
        )
    assert excinfo.value.exit_code == 2
    assert "Recurring patterns detected but not addressed in report" in str(excinfo.value)
    assert "high_level_elegance: 1 resolved, 1 still open" in str(excinfo.value)
