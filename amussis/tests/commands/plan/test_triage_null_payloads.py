"""Regression tests for present-but-null triage payload reads.

plan.json is user/tool-editable persisted state: ``epic_triage_meta`` and
``triage_stages`` (and individual stage payloads) can be ``null`` or other
non-dict JSON values. Reads must degrade to empty mappings instead of raising
``AttributeError``/``TypeError``; writes must normalize and persist the
replacement mapping instead of crashing or mutating a detached dict.

When a corrupt payload gates a confirmation or a stage, the degraded answer is
a *refusal*, and every triage refusal now raises — ``PlanGateBlockedError``
(exit 3) for a workflow gate such as "stage not recorded" — instead of printing
prose on stdout and exiting 0. The refusal still precedes every mutation, so
the plan document is left exactly as it was read.
"""

from __future__ import annotations

from pathlib import Path

import argparse
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.triage.lifecycle import ensure_triage_started
from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage
from amussis.app.runners.triage.orchestrator_codex_pipeline_context import (
    load_prior_reports_from_plan,
)
from amussis.app.runners.triage.orchestrator_codex_pipeline_execution import (
    default_stage_execution_dependencies,
    preflight_stage,
    stage_report_recorded,
)
from amussis.app.commands.plan.triage.services import TriageServices
from amussis.app.commands.plan.triage.stages.observe import cmd_stage_observe
from amussis.app.commands.plan.triage.stages.organize import _persist_organize_stage
from amussis.app.commands.plan.triage.stages.strategize import _commit_strategize_stage
from amussis.engine._plan.constants import TRIAGE_STAGE_IDS
from amussis.engine._plan.schema import empty_plan
from amussis.app.commands.plan.triage.stages.enrich import EnrichStageDeps
from amussis.app.commands.plan.triage.validation.stage_policy import ReflectAutoConfirmDeps
from amussis.base.exception_sets import PlanGateBlockedError



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _null_stages_plan() -> dict:
    """A plan whose epic_triage_meta is a dict but triage_stages is null."""
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": None}
    return plan


def _null_meta_plan() -> dict:
    """A plan whose epic_triage_meta itself is null."""
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = None
    return plan


def _fake_services(plan: dict, state: dict | None = None, saved: list | None = None):
    """Duck-typed TriageServices replacement (plan_lock_scope uses getattr)."""
    saved_plans = saved if saved is not None else []
    runtime = SimpleNamespace(state=state or {}, config={}, state_path=None)
    return SimpleNamespace(
        command_runtime=lambda _args: runtime,
        load_plan=lambda: plan,
        save_plan=lambda p: saved_plans.append(p),
        collect_triage_input=lambda _p, _s: SimpleNamespace(
            review_issues={}, open_issues={}, resolved_issues={}
        ),
        detect_recurring_patterns=lambda _a, _b: {},
        append_log_entry=lambda *_a, **_kw: None,
        extract_issue_citations=lambda _r, _ids: set(),
        build_triage_prompt=lambda _ti: "",
        plan_lock=lambda: nullcontext(),
    )


class _TriageInput:
    review_issues = {"issue-1": {"status": "open"}}


# ---------------------------------------------------------------------------
# Read paths: triage_stages present-but-null / non-dict / stage payload null
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "meta",
    [
        {"triage_stages": None},
        {"triage_stages": 5},
        {"triage_stages": {"observe": None}},
        "not-a-dict",
        None,
    ],
)
def test_load_prior_reports_tolerates_corrupt_stages(meta):
    plan = {"epic_triage_meta": meta}
    assert load_prior_reports_from_plan(plan, ["observe", "reflect"]) == {}


@pytest.mark.parametrize(
    "meta",
    [
        {"triage_stages": None},
        {"triage_stages": 5},
        {"triage_stages": {"observe": None}},
        "not-a-dict",
        None,
        {},
    ],
)
def test_stage_report_recorded_tolerates_corrupt_stages(meta):
    plan = {"epic_triage_meta": meta}
    assert stage_report_recorded(plan, "observe") is False


def test_stage_report_recorded_still_finds_reports():
    plan = {
        "epic_triage_meta": {
            "triage_stages": {"observe": {"report": "verified issues"}}
        }
    }
    assert stage_report_recorded(plan, "observe") is True
    assert stage_report_recorded(plan, "reflect") is False


def test_load_prior_reports_still_finds_reports():
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {"report": "real report"},
                "reflect": {"report": None},
            }
        }
    }
    assert load_prior_reports_from_plan(plan, ["observe", "reflect"]) == {
        "observe": "real report"
    }


@pytest.mark.parametrize("meta", [{"triage_stages": None}, {"triage_stages": {"reflect": None}}])
def test_preflight_organize_tolerates_corrupt_stages(meta):
    deps = default_stage_execution_dependencies()
    ok, reason = preflight_stage(
        stage="organize",
        plan={"epic_triage_meta": meta},
        triage_input=_TriageInput(),
        dry_run=False,
        append_run_log=lambda _msg: None,
        validate_reflect_issue_accounting=deps.validate_reflect_issue_accounting,
    )
    assert ok is False
    assert reason.startswith("reflect_accounting_invalid")


def test_preflight_sense_check_tolerates_null_stages():
    deps = default_stage_execution_dependencies()
    ok, reason = preflight_stage(
        stage="sense-check",
        plan={"epic_triage_meta": {"triage_stages": None}},
        triage_input=_TriageInput(),
        dry_run=False,
        append_run_log=lambda _msg: None,
        validate_reflect_issue_accounting=deps.validate_reflect_issue_accounting,
    )
    assert ok is False
    assert reason == "enrich_not_confirmed"


def test_cmd_confirm_stage_tolerates_null_stages(capsys):
    """--confirm strategize on a null triage_stages refuses, and does not crash.

    A null ``triage_stages`` still reads as "nothing recorded" — no
    ``AttributeError`` — but the refusal is now raised (exit 3) instead of
    printed as prose on stdout with exit 0, and the write path never runs.
    """
    plan = _null_stages_plan()
    saved: list[dict] = []
    services = _fake_services(plan, saved=saved)
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_confirm_stage(
            argparse.Namespace(confirm="strategize", attestation=None),
            services=services,
        )
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot confirm: strategize stage not recorded." in message
    assert 'Run: amussis plan triage --stage strategize --report "{...}"' in message
    out = capsys.readouterr().out
    assert "strategize stage not recorded" not in out
    # Nothing was written: the refusal precedes the confirmation mutation.
    assert saved == []
    assert plan["epic_triage_meta"]["triage_stages"] == {}


def test_cmd_stage_observe_tolerates_null_meta(capsys):
    """--stage observe on a null epic_triage_meta refuses (exit 3), unpersisted.

    The corrupt meta reads as an empty stage map, so strategize is missing;
    that gate is a workflow refusal, so it raises rather than printing prose
    and exiting 0.
    """
    plan = _null_meta_plan()
    saved: list[dict] = []
    services = _fake_services(plan, saved=saved)
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_stage_observe(
            argparse.Namespace(report=None, attestation=None),
            services=services,
        )
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot observe: strategize stage not complete." in message
    assert 'Run: amussis plan triage --stage strategize --report "{...}"' in message
    out = capsys.readouterr().out
    assert "strategize stage not complete" not in out
    assert saved == []


# ---------------------------------------------------------------------------
# Write paths: setdefault would return the stored null and crash downstream
# ---------------------------------------------------------------------------


def test_persist_organize_stage_normalizes_null_stages():
    plan = _null_stages_plan()
    meta = plan["epic_triage_meta"]
    services = _fake_services(plan)
    cleared, stages = _persist_organize_stage(
        plan=plan,
        meta=meta,
        report="cluster assignments",
        open_review_ids={"issue-1"},
        existing_stage=None,
        is_reuse=False,
        manual_clusters=[],
        services=services,
    )
    assert plan["epic_triage_meta"] is meta
    assert isinstance(plan["epic_triage_meta"]["triage_stages"], dict)
    assert stages["organize"]["stage"] == "organize"


def test_persist_organize_stage_writes_back_detached_meta():
    """Non-dict epic_triage_meta yields a detached coerce_mapping result; the
    persist path must write it back or the stage record is silently lost."""
    plan = _null_meta_plan()
    detached_meta = {}
    services = _fake_services(plan)
    _cleared, stages = _persist_organize_stage(
        plan=plan,
        meta=detached_meta,
        report="cluster assignments",
        open_review_ids=set(),
        existing_stage=None,
        is_reuse=False,
        manual_clusters=[],
        services=services,
    )
    assert plan["epic_triage_meta"] is detached_meta
    assert stages["organize"]["stage"] == "organize"


def test_ensure_triage_started_tolerates_null_meta():
    """The already-active path used to crash at meta.pop on a null meta."""
    plan = _null_meta_plan()
    services = _fake_services(plan)
    outcome = ensure_triage_started(plan, services=services, state=None)
    assert outcome.status == "already_active"
    assert isinstance(plan["epic_triage_meta"], dict)


def test_commit_strategize_stage_normalizes_corrupt_plan(tmp_path):
    """The locked commit used to crash at stages.get on a null triage_stages."""
    plan_path = tmp_path / "plan.json"
    corrupted = empty_plan()
    corrupted["epic_triage_meta"] = {"triage_stages": None}
    plan_path.write_text(json.dumps(corrupted))
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"issues": {}}))

    runtime = SimpleNamespace(state={"issues": {}}, state_path=state_path)
    services = _fake_services({})
    commit = _commit_strategize_stage(
        resolved_services=services,
        runtime=runtime,
        report="{}",
        briefing={"score_trend": "stable"},
        is_reuse=False,
        strategic_issues=[],
    )
    stages = commit.plan["epic_triage_meta"]["triage_stages"]
    assert stages["strategize"]["stage"] == "strategize"
    persisted = json.loads(plan_path.read_text())
    assert persisted["epic_triage_meta"]["triage_stages"]["strategize"]["stage"] == (
        "strategize"
    )


# ---------------------------------------------------------------------------
# Null / non-dict stage payloads: stages.get("<stage>", {}).get(...) crashed
# because the .get default only fires on an absent key.
# ---------------------------------------------------------------------------


def _corrupt_plan(stage: str, payload: object) -> dict:
    """A plan whose triage_stages holds one corrupt stage payload."""
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {stage: payload}}
    return plan


@pytest.mark.parametrize("payload", [None, "corrupt", [], 7])
def test_confirm_handlers_tolerate_corrupt_stage_payload(payload, capsys):
    """Every --confirm handler degrades a corrupt payload to one refusal.

    "Degrade, not crash" still holds — no ``AttributeError``/``TypeError`` —
    but the degraded answer is now a raised exit-3 refusal naming the stage,
    identical to what an absent stage produces, and the plan is never saved.
    """
    from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage

    for stage in ("strategize", "observe", "reflect", "organize", "enrich", "sense-check"):
        plan = _corrupt_plan(stage, payload)
        saved: list[dict] = []
        services = _fake_services(plan, saved=saved)
        with pytest.raises(PlanGateBlockedError) as excinfo:
            cmd_confirm_stage(
                argparse.Namespace(confirm=stage, attestation=None),
                services=services,
            )
        assert excinfo.value.exit_code == 3
        assert f"Cannot confirm: {stage} stage not recorded." in str(excinfo.value)
        out = capsys.readouterr().out
        assert "stage not recorded" not in out
        # The refusal precedes every mutation: no save, corrupt payload intact.
        assert saved == []
        assert plan["epic_triage_meta"]["triage_stages"][stage] is payload


def test_confirm_handler_treats_null_payload_as_not_recorded(capsys):
    from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage

    plan = _corrupt_plan("reflect", None)
    saved: list[dict] = []
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_confirm_stage(
            argparse.Namespace(confirm="reflect", attestation=None),
            services=_fake_services(plan, saved=saved),
        )
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot confirm: reflect stage not recorded." in message
    assert 'Run: amussis plan triage --stage reflect --report "..."' in message
    out = capsys.readouterr().out
    assert "reflect stage not recorded" not in out
    assert saved == []
    assert plan["epic_triage_meta"]["triage_stages"]["reflect"] is None


def test_organize_stage_validation_tolerates_null_payload():
    from amussis.app.runners.triage.stage_validation import validate_stage

    plan = _corrupt_plan("organize", None)
    ok, message = validate_stage("organize", plan, {}, Path("/tmp"))
    assert ok is False
    assert "report too short" in message


def test_enrich_stage_gate_tolerates_null_organize_payload(capsys):
    """A null organize payload reads as unconfirmed and refuses (exit 3).

    The cluster-activity gate is *not* a refusal here: with no organize
    timestamp there is no activity window to measure, so it still returns
    ``True`` and lets the flow continue on exit 0.
    """
    from amussis.app.commands.plan.triage.stages.enrich import (
        _require_cluster_update_activity,
        _require_confirmed_organize_stage,
    )

    deps = EnrichStageDeps()
    with pytest.raises(PlanGateBlockedError) as excinfo:
        _require_confirmed_organize_stage(
            plan={},
            stages={"organize": None},
            attestation=None,
            services=_fake_services({}),
            deps=deps,
        )
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot enrich: organize stage not confirmed." in message
    assert "Run: amussis plan triage --confirm organize" in message
    assert "organize stage not confirmed" not in capsys.readouterr().out

    assert _require_cluster_update_activity(
        plan={}, state={}, stages={"organize": None}, attestation=None, deps=deps
    ) is True
    # The pass-through prints nothing: no refusal prose on stdout.
    assert "cluster_update" not in capsys.readouterr().out


def test_require_prerequisite_treats_null_payload_as_missing(capsys):
    """A null prerequisite payload is a missing stage: exit 3 on the exception.

    The decision core's emitted ``(blocked heading, command hint)`` becomes the
    refusal text with only its first line dedented — ``emit_error`` supplies
    that margin on stderr, the rest keeps the core's layout.
    """
    from amussis.app.commands.plan.triage.validation.stage_policy import require_prerequisite

    with pytest.raises(PlanGateBlockedError) as excinfo:
        require_prerequisite(
            {"observe": None},
            flow="reflect",
            messages={"observe": ("blocked", "run observe"), "strategize": ("b2", "c2")},
        )
    assert excinfo.value.exit_code == 3
    assert str(excinfo.value) == "blocked\nrun observe"
    out = capsys.readouterr().out
    assert "blocked" not in out
    assert "run observe" not in out


@pytest.mark.parametrize("fn_name", ["auto_confirm_observe_if_attested", "auto_confirm_reflect_for_organize"])
def test_auto_confirm_helpers_return_false_on_null_payload(fn_name, capsys):
    """The null-payload lane of the auto-confirm helpers: exit 3, not ``False``.

    The name keeps the corrupt-input lane it was written for. What changed is
    the answer: an unreadable stage payload no longer returns ``False`` (which
    the caller rendered as prose and exited 0) — the missing predecessor is a
    workflow gate, so it raises ``PlanGateBlockedError``.
    """
    from amussis.app.commands.plan.triage.validation import stage_policy

    fn = getattr(stage_policy, fn_name)
    triage_input = SimpleNamespace(review_issues={}, open_issues={}, resolved_issues={})
    with pytest.raises(PlanGateBlockedError) as excinfo:
        if fn_name == "auto_confirm_observe_if_attested":
            fn(plan={}, stages={"observe": None}, attestation=None, triage_input=triage_input)
        else:
            fn(
                args=argparse.Namespace(),
                plan={},
                stages={"reflect": None},
                attestation=None,
                deps=ReflectAutoConfirmDeps(triage_input=triage_input),
            )
    assert excinfo.value.exit_code == 3
    if fn_name == "auto_confirm_observe_if_attested":
        assert "Cannot reflect: observe stage not recorded." in str(excinfo.value)
        assert 'Run: amussis plan triage --stage observe --report "..."' in str(excinfo.value)
    else:
        assert "Cannot organize: reflect stage not recorded." in str(excinfo.value)
        assert 'Run: amussis plan triage --stage reflect --report "..."' in str(excinfo.value)
    out = capsys.readouterr().out
    assert "stage not recorded" not in out


def test_completion_auto_confirm_returns_false_on_null_payload():
    from amussis.app.commands.plan.triage.validation.completion_stages import (
        _auto_confirm_stage_for_complete,
    )

    assert (
        _auto_confirm_stage_for_complete(
            plan={}, stages={"organize": None}, stage="organize", attestation=None
        )
        is False
    )


def test_archive_triage_stages_tolerates_non_dict_payload():
    """dict(value) over stages.items() raised TypeError on a non-dict payload."""
    from amussis.app.commands.plan.triage.completion_flow import (
        _archive_and_clear_triage_stages,
    )

    meta = {"triage_stages": {"observe": None, "organize": {"report": "x"}}}
    _archive_and_clear_triage_stages(
        meta,
        effective_strategy_summary="strategy",
        existing_strategy="",
        completion_mode="manual_triage",
        completion_note="",
    )
    assert meta["last_triage"]["stages"] == {"observe": {}, "organize": {"report": "x"}}
    assert meta["triage_stages"] == {}


def test_prior_stage_reports_tolerate_null_observe_payload():
    from amussis.app.runners.triage.stage_prompts import _relevant_prior_reports

    assert _relevant_prior_reports("organize", {}, {"observe": None}) == []


def test_version_upgrade_falls_back_when_triage_stages_present_but_null():
    """A present-null triage_stages skipped the synthesis_stages fallback and
    re-injected every stage even though synthesis recorded confirmations."""
    from amussis.engine._plan.schema.version_upgrades import migrate_v5_to_v6

    plan = {
        "queue_order": ["synthesis::pending"],
        "epic_triage_meta": {
            "triage_stages": None,
            "synthesis_stages": {
                name: {} for name in ("observe", "reflect", "organize", "enrich", "sense-check")
            },
        },
    }
    migrate_v5_to_v6(plan)
    injected = [i for i in plan["queue_order"] if i != "synthesis::pending"]
    assert injected == ["triage::strategize", "triage::commit"]


# ---------------------------------------------------------------------------
# Inner-field nulls: the payload is a dict, but one of its fields is null.
# ---------------------------------------------------------------------------


_ATTESTATION = (
    "I have thoroughly reviewed the naming dimension and confirmed the "
    "analysis reflects the actual code evidence in this triage."
)


@pytest.mark.parametrize(
    "payload",
    [
        {"dimension_names": None, "dimension_counts": None},
        {"dimension_names": ["a"], "dimension_counts": None},
        {"cited_ids": None, "issue_count": 1},
    ],
)
def test_confirm_observe_tolerates_null_inner_fields(payload, capsys):
    """dimension_names/cited_ids read through .get(k, default) crashed on null.

    The null dimension fields still degrade to "nothing to check": the
    confirmation runs and saves once. A null ``cited_ids`` degrades to "no
    citations", and the citation gate now *raises* that refusal (exit 3)
    instead of printing it and exiting 0 — with the stage left unconfirmed.
    """
    from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage

    plan = _corrupt_plan("observe", payload)
    saved: list[dict] = []
    services = _fake_services(plan, saved=saved)
    record = plan["epic_triage_meta"]["triage_stages"]["observe"]

    if "cited_ids" in payload:
        with pytest.raises(PlanGateBlockedError) as excinfo:
            cmd_confirm_stage(
                argparse.Namespace(confirm="observe", attestation=_ATTESTATION),
                services=services,
            )
        assert excinfo.value.exit_code == 3
        message = str(excinfo.value)
        assert "Cannot confirm: only 0 issue ID(s) cited in report (need 1+)." in message
        assert "Re-record observe with more issue citations, then re-confirm." in message
        out = capsys.readouterr().out
        assert "issue ID(s) cited" not in out
        assert saved == []
        assert "confirmed_at" not in record
    else:
        cmd_confirm_stage(
            argparse.Namespace(confirm="observe", attestation=_ATTESTATION),
            services=services,
        )
        assert record["confirmed_at"]
        assert record["confirmed_text"] == _ATTESTATION
        assert len(saved) == 1
        assert "confirmed" in capsys.readouterr().out.lower()


def test_confirm_reflect_tolerates_null_dimension_names():
    from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage

    cmd_confirm_stage(
        argparse.Namespace(confirm="reflect", attestation=_ATTESTATION),
        services=_fake_services(_corrupt_plan("reflect", {"dimension_names": None})),
    )


def test_resolve_reusable_report_tolerates_truthy_non_dict():
    """A string/int stage payload reached existing_stage.get('report')."""
    from amussis.engine._plan.triage.stages.records import resolve_reusable_report

    for payload in ("corrupt", 7, ["observe"]):
        assert resolve_reusable_report(None, payload) == (None, False)


def test_finalize_write_path_rejects_corrupt_payload_without_saving(capsys):
    """The write target must be a real persisted mapping: a corrupt payload
    cannot be 'confirmed' against a detached coerce_mapping result.

    The refusal is the raised exit-3 gate, and it still precedes every
    mutation: the payload is left corrupt, no log entry, no save.
    """
    from amussis.app.commands.plan.triage.confirmations import shared as shared_mod

    saved: list[dict] = []
    services = SimpleNamespace(
        append_log_entry=lambda *_a, **_k: None,
        save_plan=lambda p: saved.append(p),
    )
    stages = {"observe": None}
    with pytest.raises(PlanGateBlockedError) as excinfo:
        shared_mod.finalize_stage_confirmation(
            plan={},
            stages=stages,
            request=shared_mod.StageConfirmationRequest(
                stage="observe",
                attestation=_ATTESTATION,
                min_attestation_len=10,
                command_hint="amussis plan triage --confirm observe",
                validation_stage="observe",
                validate_attestation_fn=lambda *_a, **_k: None,
                log_action="triage_confirm_observe",
            ),
            services=services,
        )
    assert excinfo.value.exit_code == 3
    assert "Cannot confirm: observe stage not recorded." in str(excinfo.value)
    assert stages["observe"] is None
    assert saved == []
    assert "observe stage not recorded" not in capsys.readouterr().out


def test_finalize_still_confirms_empty_but_recorded_payload():
    """An empty-but-present payload is recorded, not 'missing'."""
    from amussis.app.commands.plan.triage.confirmations import shared as shared_mod

    saved: list[dict] = []
    services = SimpleNamespace(
        append_log_entry=lambda *_a, **_k: None,
        save_plan=lambda p: saved.append(p),
    )
    stages = {"observe": {}}
    ok = shared_mod.finalize_stage_confirmation(
        plan={},
        stages=stages,
        request=shared_mod.StageConfirmationRequest(
            stage="observe",
            attestation=_ATTESTATION,
            min_attestation_len=10,
            command_hint="amussis plan triage --confirm observe",
            validation_stage="observe",
            validate_attestation_fn=lambda *_a, **_k: None,
            log_action="triage_confirm_observe",
        ),
        services=services,
    )
    assert ok is True
    assert "confirmed_at" in stages["observe"]
    assert len(saved) == 1


def test_version_upgrade_falls_back_for_legacy_synthesis_only_plan():
    """ensure_container_types creates an empty epic_triage_meta before the
    migration, so the fallback must trigger on emptiness, not absence."""
    from amussis.engine._plan.schema.version_upgrades import migrate_v5_to_v6

    plan = {
        "queue_order": ["synthesis::pending"],
        "epic_triage_meta": {},
        "epic_synthesis_meta": {
            "synthesis_stages": {
                name: {} for name in ("observe", "reflect", "organize", "enrich", "sense-check")
            },
        },
    }
    migrate_v5_to_v6(plan)
    injected = [i for i in plan["queue_order"] if i != "synthesis::pending"]
    assert injected == ["triage::strategize", "triage::commit"]


def test_router_normalizes_non_dict_meta_before_handing_to_handler(capsys):
    """coerce_mapping alone detaches; the router writes the mapping back.

    Normalization happens before the handler runs, so the stage the handler
    refuses against is the normalized document — and the refusal it raises
    (exit 3, ``observe`` was never recorded) leaves that write-back in place
    and saves nothing.
    """
    from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage

    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = "corrupt"
    saved: list[dict] = []
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_confirm_stage(
            argparse.Namespace(confirm="observe", attestation=_ATTESTATION),
            services=_fake_services(plan, saved=saved),
        )
    assert excinfo.value.exit_code == 3
    assert "Cannot confirm: observe stage not recorded." in str(excinfo.value)
    assert isinstance(plan["epic_triage_meta"], dict)
    assert plan["epic_triage_meta"]["triage_stages"] == {}
    assert saved == []
    assert "stage not recorded" not in capsys.readouterr().out
