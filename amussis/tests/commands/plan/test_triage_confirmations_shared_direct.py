"""Direct tests for triage confirmation shared helpers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.confirmations.shared as shared_mod
from amussis.base.exception_sets import PlanGateBlockedError, TriageValidationError


def test_ensure_stage_is_confirmable_guards_missing_and_already_confirmed(capsys) -> None:
    # A stage that was never recorded is a workflow gate: re-running --confirm
    # cannot clear it, so the guard raises (exit 3) instead of printing prose
    # and returning False on exit 0.
    with pytest.raises(PlanGateBlockedError) as excinfo:
        shared_mod.ensure_stage_is_confirmable({}, stage="observe")
    assert excinfo.value.exit_code == 3
    missing = str(excinfo.value)
    assert "Cannot confirm: observe stage not recorded" in missing
    assert 'Run: amussis plan triage --stage observe --report "..."' in missing
    assert "not recorded" not in capsys.readouterr().out

    # Already confirmed is NOT a refusal: confirming twice is idempotent, so it
    # stays an exit-0 no-op reported on stdout and returns False.
    stages = {"observe": {"confirmed_at": "2026-01-01T00:00:00Z"}}
    assert shared_mod.ensure_stage_is_confirmable(stages, stage="observe") is False
    confirmed_out = capsys.readouterr().out
    assert "Observe stage already confirmed" in confirmed_out


def test_ensure_stage_is_confirmable_accepts_unconfirmed_stage() -> None:
    stages = {"observe": {"confirmed_at": None}}
    assert shared_mod.ensure_stage_is_confirmable(stages, stage="observe") is True


def test_finalize_stage_confirmation_rejects_short_attestation(capsys) -> None:
    # With --confirm the attestation IS the argument, so a too-short one is a
    # usage refusal (exit 2): rewrite the argument and the same command works.
    logged: list[tuple] = []
    saved: list[dict] = []
    services = SimpleNamespace(
        append_log_entry=lambda *_a, **_k: logged.append(_a),
        save_plan=lambda *a, **_k: saved.append(a),
    )
    stages = {"observe": {}}
    with pytest.raises(TriageValidationError) as excinfo:
        shared_mod.finalize_stage_confirmation(
            plan={"queue_order": []},
            stages=stages,
            request=shared_mod.StageConfirmationRequest(
                stage="observe",
                attestation="short",
                min_attestation_len=10,
                command_hint="amussis plan triage --confirm observe ...",
                validation_stage="observe",
                validate_attestation_fn=lambda *_a, **_k: None,
                log_action="triage_confirm_observe",
                not_satisfied_hint="Re-run observe first.",
            ),
            services=services,
        )
    assert excinfo.value.exit_code == 2
    message = str(excinfo.value)
    assert "Attestation too short (5 chars, min 10)." in message
    assert "If satisfied, confirm" in message
    assert "amussis plan triage --confirm observe ..." in message
    assert "Re-run observe first." in message
    # The refusal precedes the write: nothing logged, nothing saved, no state.
    assert "confirmed_at" not in stages["observe"]
    assert logged == []
    assert saved == []
    out = capsys.readouterr().out
    assert "Attestation too short" not in out
    assert "If satisfied, confirm" not in out


def test_finalize_stage_confirmation_sets_state_and_logs(monkeypatch, capsys) -> None:
    logs: list[dict] = []
    saved: list[dict] = []
    purged: list[str] = []
    monkeypatch.setattr(shared_mod, "purge_triage_stage", lambda _plan, stage: purged.append(stage))
    services = SimpleNamespace(
        append_log_entry=lambda _plan, action, **kwargs: logs.append(
            {"action": action, "kwargs": kwargs}
        ),
        save_plan=lambda plan: saved.append(plan),
    )

    stages = {"reflect": {}}
    plan = {"queue_order": ["workflow::reflect"]}
    ok = shared_mod.finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=shared_mod.StageConfirmationRequest(
            stage="reflect",
            attestation="validated the reflect strategy and conflict resolution path",
            min_attestation_len=10,
            command_hint="amussis plan triage --confirm reflect ...",
            validation_stage="reflect",
            validate_attestation_fn=lambda *_a, **_k: None,
            validation_kwargs={"cluster_names": ["epic/a"]},
            log_action="triage_confirm_reflect",
            log_detail={"cluster_count": 1},
        ),
        services=services,
    )

    assert ok is True
    assert stages["reflect"]["confirmed_text"].startswith("validated the reflect")
    assert "confirmed_at" in stages["reflect"]
    assert purged == ["reflect"]
    assert logs and logs[0]["action"] == "triage_confirm_reflect"
    assert saved and saved[0] is plan
    out = capsys.readouterr().out
    assert "Reflect confirmed" in out
