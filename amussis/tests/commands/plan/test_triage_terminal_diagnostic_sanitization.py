"""Regression coverage for plan/report text crossing triage stdout boundaries."""

from __future__ import annotations

import argparse
import copy
import importlib.util
import io
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.triage.confirmations import basic as confirmations_basic
from amussis.app.commands.plan.triage.confirmations import strategize as confirmations_strategize
from amussis.app.commands.plan.triage.confirmations import shared as confirmations_shared
from amussis.app.runners.triage import (
    orchestrator_codex_pipeline_completion as pipeline_completion,
)
from amussis.app.runners.triage import orchestrator_codex_sense as codex_sense
from amussis.app.commands.plan.triage.stages import completion as completion_stage
from amussis.app.commands.plan.triage.stages import observe as observe_stage
from amussis.app.commands.plan.triage.stages import organize as organize_stage
from amussis.app.commands.plan.triage.stages import reflect as reflect_stage
from amussis.app.commands.plan.triage.stages import rendering as rendering_stage
from amussis.app.commands.plan.triage.stages import sense_check as sense_check_stage
from amussis.app.commands.plan.triage.validation import completion_policy
from amussis.app.commands.plan.triage.validation import completion_stages
from amussis.app.commands.plan.triage.validation import stage_policy
from amussis.app.commands.plan.triage.validation.refusals import refuse_usage
from amussis.engine._plan.triage.validation import completion_decisions
from amussis.app.runners.triage import stage_validation as runner_validation
from amussis.base.exception_sets import PlanGateBlockedError, TriageValidationError
from amussis.engine._plan.triage.stages import evidence_parsing


HOSTILE = (
    "\x1b[2J\x1b[31mFAKE\x07\x7f\x85\u202e\r\nFORGED\t"
    + "x" * 70
    + "TAIL"
)


def _assert_inline_stdout_safe(output: str) -> None:
    assert all(ch == "\n" or ch.isprintable() for ch in output), repr(output)
    assert not any(line.strip().startswith("FORGED") for line in output.splitlines())
    assert "TAIL" in output


def _assert_block_stdout_safe(output: str) -> None:
    assert all(ch.isprintable() or ch in "\n\t" for ch in output), repr(output)
    assert "\tline2" in output


def _noop(*_args, **_kwargs) -> None:
    return None


def _organize_validation_fixture(cluster_name: str) -> tuple[dict, dict]:
    issue_id = "review::src.py::abc12345"
    plan = {
        "clusters": {
            cluster_name: {
                "description": "Canonical cluster description",
                "issue_ids": [issue_id],
                "action_steps": [
                    {
                        "title": "Fix the issue",
                        "detail": "Update src/example.py and verify the behavior.",
                        "effort": "small",
                        "issue_refs": [issue_id],
                    }
                ],
            }
        },
        "epic_triage_meta": {
            "triage_stages": {"organize": {"report": "x" * 150}}
        },
        "queue_order": [],
    }
    state = {
        "issues": {
            issue_id: {"status": "open", "detector": "review"}
        }
    }
    return plan, state


def test_confirm_observe_sanitizes_persisted_dimension_name(capsys) -> None:
    plan = {"clusters": {}, "queue_order": []}
    stages = {
        "observe": {
            "dimension_names": [HOSTILE],
            "dimension_counts": {HOSTILE: 1},
            "issue_count": 0,
            "cited_ids": [],
        }
    }
    services = SimpleNamespace(append_log_entry=_noop, save_plan=_noop)

    # The summary is printed first; the missing attestation then refuses on the
    # exception channel, so the sanitized row must still reach stdout and the
    # refusal text must not.
    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_basic.confirm_observe(
            argparse.Namespace(),
            plan,
            stages,
            None,
            services=services,
        )

    assert excinfo.value.exit_code == 2
    # The refusal is the missing-attestation one, not an unrelated gate.
    assert '--confirm observe --attestation "I have thoroughly reviewed..."' in str(excinfo.value)
    output = capsys.readouterr().out
    _assert_inline_stdout_safe(output)
    assert "If satisfied, confirm:" not in output
    assert HOSTILE not in output
    assert stages["observe"]["dimension_names"] == [HOSTILE]
    assert stages["observe"]["dimension_counts"] == {HOSTILE: 1}


def test_confirm_reflect_sanitizes_report_preview_without_rewriting_report(capsys) -> None:
    report = "line1\x1b[2J\n\tline2\x07\u202e\r\nEND"
    plan = {"clusters": {}, "queue_order": []}
    stages = {"reflect": {"report": report}}
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state={}),
        collect_triage_input=lambda *_args: SimpleNamespace(
            review_issues={},
            open_issues={},
            resolved_issues={},
        ),
        detect_recurring_patterns=lambda *_args: {},
        append_log_entry=_noop,
        save_plan=_noop,
    )

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_basic.confirm_reflect(
            argparse.Namespace(),
            plan,
            stages,
            None,
            services=services,
        )

    assert excinfo.value.exit_code == 2
    assert '--confirm reflect --attestation "My strategy accounts for..."' in str(excinfo.value)
    output = capsys.readouterr().out
    _assert_block_stdout_safe(output)
    assert "If satisfied, confirm:" not in output
    assert stages["reflect"]["report"] == report


def test_confirm_reflect_keeps_canonical_preview_bytes(capsys) -> None:
    report = "canonical line one\n  canonical line two"
    plan = {"clusters": {}, "queue_order": []}
    stages = {"reflect": {"report": report}}
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state={}),
        collect_triage_input=lambda *_args: SimpleNamespace(
            review_issues={},
            open_issues={},
            resolved_issues={},
        ),
        detect_recurring_patterns=lambda *_args: {},
        append_log_entry=_noop,
        save_plan=_noop,
    )

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_basic.confirm_reflect(
            argparse.Namespace(),
            plan,
            stages,
            None,
            services=services,
        )

    assert excinfo.value.exit_code == 2
    assert '--confirm reflect --attestation "My strategy accounts for..."' in str(excinfo.value)
    output = capsys.readouterr().out
    assert "  │ canonical line one\n" in output
    assert "  │   canonical line two\n" in output
    assert "If satisfied, confirm:" not in output


def test_finalize_confirmation_sanitizes_plan_derived_validation_error(capsys) -> None:
    stages = {"reflect": {}}
    plan = {"clusters": {HOSTILE: {}}, "queue_order": []}
    services = SimpleNamespace(append_log_entry=_noop, save_plan=_noop)
    attestation = "I reviewed the proposed strategy and evidence in detail. " + "x" * 80

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_shared.finalize_stage_confirmation(
            plan=plan,
            stages=stages,
            request=confirmations_shared.StageConfirmationRequest(
                stage="reflect",
                attestation=attestation,
                min_attestation_len=80,
                command_hint="confirm reflect",
                validation_stage="reflect",
                validate_attestation_fn=confirmations_basic.validate_attestation,
                validation_kwargs={"cluster_names": [HOSTILE]},
                log_action="triage_confirm_reflect",
            ),
            services=services,
        )

    assert excinfo.value.exit_code == 2
    # The refusal carries the same sanitized text stdout used to carry.
    _assert_inline_stdout_safe(str(excinfo.value))
    assert HOSTILE not in str(excinfo.value)
    assert capsys.readouterr().out == ""
    assert stages == {"reflect": {}}
    assert plan["clusters"] == {HOSTILE: {}}


def test_finalize_confirmation_prints_clean_but_persists_raw_attestation(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(confirmations_shared, "utc_now", lambda: "2026-01-01T00:00:00Z")
    attestation = HOSTILE + " confirmed the reflect strategy. " + "x" * 80
    stages = {"reflect": {}}
    plan = {"clusters": {}, "queue_order": []}
    saved: list[dict] = []
    logs: list[dict] = []
    services = SimpleNamespace(
        append_log_entry=lambda _plan, action, **kwargs: logs.append(
            {"action": action, **kwargs}
        ),
        save_plan=lambda current_plan: saved.append(current_plan),
    )

    ok = confirmations_shared.finalize_stage_confirmation(
        plan=plan,
        stages=stages,
        request=confirmations_shared.StageConfirmationRequest(
            stage="reflect",
            attestation=attestation,
            min_attestation_len=80,
            command_hint="confirm reflect",
            validation_stage="reflect",
            validate_attestation_fn=lambda *_args, **_kwargs: None,
            log_action="triage_confirm_reflect",
        ),
        services=services,
    )

    _assert_inline_stdout_safe(capsys.readouterr().out)
    assert ok is True
    assert stages["reflect"]["confirmed_text"] == attestation
    assert saved == [plan]
    assert logs[0]["detail"]["attestation"] == attestation


def test_finalize_confirmation_keeps_canonical_success_line(monkeypatch, capsys) -> None:
    monkeypatch.setattr(confirmations_shared, "utc_now", lambda: "2026-01-01T00:00:00Z")
    attestation = "I confirmed the canonical reflect strategy after reviewing the evidence."
    stages = {"reflect": {}}
    services = SimpleNamespace(append_log_entry=_noop, save_plan=_noop)

    assert confirmations_shared.finalize_stage_confirmation(
        plan={"clusters": {}, "queue_order": []},
        stages=stages,
        request=confirmations_shared.StageConfirmationRequest(
            stage="reflect",
            attestation=attestation,
            min_attestation_len=10,
            command_hint="confirm reflect",
            validation_stage="reflect",
            validate_attestation_fn=lambda *_args, **_kwargs: None,
            log_action="triage_confirm_reflect",
        ),
        services=services,
    )
    assert capsys.readouterr().out == f'  ✓ Reflect confirmed: "{attestation}"\n'


def test_confirm_stage_sanitizes_plan_derived_attestation_error(capsys) -> None:
    stage_record: dict = {}
    saved: list[dict] = []
    attestation = "I reviewed every proposed change in detail. " + "x" * 80

    with pytest.raises(TriageValidationError) as excinfo:
        stage_policy.confirm_stage(
            plan={"clusters": {HOSTILE: {}}},
            stage_record=stage_record,
            attestation=attestation,
            request=stage_policy.AutoConfirmStageRequest(
                stage_name="organize",
                stage_label="Organize",
                blocked_heading="blocked",
                confirm_cmd="confirm organize",
                inline_hint="hint",
                cluster_names=[HOSTILE],
            ),
            save_plan_fn=saved.append,
        )

    assert excinfo.value.exit_code == 2
    _assert_inline_stdout_safe(str(excinfo.value))
    assert HOSTILE not in str(excinfo.value)
    assert capsys.readouterr().out == ""
    assert stage_record == {}
    assert saved == []


def test_completion_strategy_sanitizes_persisted_summary(capsys) -> None:
    meta = {"strategy_summary": HOSTILE}
    original = copy.deepcopy(meta)

    assert completion_policy._resolve_completion_strategy(None, meta=meta) is None

    _assert_inline_stdout_safe(capsys.readouterr().out)
    assert meta == original


def test_completion_readiness_sanitizes_gap_row_and_keeps_plan_raw(
    monkeypatch,
    capsys,
) -> None:
    plan = {"clusters": {HOSTILE: {"issue_ids": ["review::id"], "action_steps": []}}}
    original = copy.deepcopy(plan)
    monkeypatch.setattr(
        completion_decisions,
        "active_triage_issue_scope",
        lambda *_args: {"review::id"},
    )
    monkeypatch.setattr(
        completion_decisions,
        "scoped_manual_clusters_with_issues",
        lambda *_args: ["canonical"],
    )
    monkeypatch.setattr(
        completion_decisions,
        "unenriched_clusters",
        lambda *_args: [(HOSTILE, ["detail"])],
    )

    readiness = completion_policy.evaluate_completion_readiness(plan, None)

    _assert_inline_stdout_safe(capsys.readouterr().out)
    assert readiness.ok is False
    assert readiness.message == "1 cluster(s) still need enrichment."
    assert plan == original


def test_completion_readiness_returns_sanitized_advisory_names(monkeypatch, capsys) -> None:
    plan = {"clusters": {HOSTILE: {"issue_ids": ["review::id"]}}}
    original = copy.deepcopy(plan)
    monkeypatch.setattr(
        completion_decisions,
        "active_triage_issue_scope",
        lambda *_args: {"review::id"},
    )
    monkeypatch.setattr(
        completion_decisions,
        "scoped_manual_clusters_with_issues",
        lambda *_args: ["canonical"],
    )
    monkeypatch.setattr(completion_decisions, "unenriched_clusters", lambda *_args: [])
    monkeypatch.setattr(completion_decisions, "unclustered_review_issues", lambda *_args: [])
    monkeypatch.setattr(
        completion_decisions,
        "triage_scoped_plan",
        lambda current_plan, _state: current_plan,
    )
    monkeypatch.setattr(
        completion_decisions,
        "triage_coverage",
        lambda *_args, **_kwargs: (1, 1, []),
    )
    monkeypatch.setattr(
        completion_decisions,
        "_find_all_trivial_clusters",
        lambda _clusters: [HOSTILE],
    )

    readiness = completion_policy.evaluate_completion_readiness(plan, None)

    assert capsys.readouterr().out == ""
    assert readiness.ok is True
    _assert_inline_stdout_safe(readiness.message)
    assert readiness.message.startswith(
        "Advisory: all action steps are marked trivial in cluster(s): "
    )
    assert plan == original


@pytest.mark.parametrize("sink", ["require-enrich", "auto-enrich", "require-organize"])
def test_completion_stage_rows_sanitize_cluster_names(monkeypatch, capsys, sink) -> None:
    plan = {"clusters": {HOSTILE: {"issue_ids": ["review::id"]}}}
    original = copy.deepcopy(plan)
    underspec = [(HOSTILE, 1, 2)]

    if sink == "require-enrich":
        monkeypatch.setattr(
            completion_decisions,
            "_first_missing_recorded_stage",
            lambda *_args, **_kwargs: "enrich",
        )
        ok = completion_stages._require_enrich_stage_for_complete(
            plan=plan,
            meta={},
            stages={},
            underspec=underspec,
        )
    elif sink == "auto-enrich":
        ok = completion_stages._auto_confirm_enrich_for_complete(
            plan=plan,
            stages={"enrich": {}},
            attestation=None,
            underspec=underspec,
        )
    else:
        monkeypatch.setattr(
            completion_decisions,
            "_first_missing_recorded_stage",
            lambda *_args, **_kwargs: "organize",
        )
        monkeypatch.setattr(
            completion_decisions,
            "unenriched_clusters",
            lambda _plan: [(HOSTILE, ["detail"])],
        )
        ok = completion_stages._require_organize_stage_for_complete(
            plan=plan,
            meta={},
            stages={},
        )

    _assert_inline_stdout_safe(capsys.readouterr().out)
    assert ok is False
    assert plan == original
    assert underspec == [(HOSTILE, 1, 2)]


def test_completion_stage_canonical_row_is_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        completion_decisions,
        "_first_missing_recorded_stage",
        lambda *_args, **_kwargs: "enrich",
    )

    assert not completion_stages._require_enrich_stage_for_complete(
        plan={"clusters": {}},
        meta={},
        stages={},
        underspec=[("canonical", 1, 2)],
    )
    assert "    canonical: 1/2 steps need enrichment\n" in capsys.readouterr().out


@pytest.mark.parametrize("blocking", [True, False])
def test_observe_evidence_diagnostics_preserve_canonical_multiline(
    monkeypatch,
    capsys,
    blocking,
) -> None:
    report = "Observed the issue with source evidence. " + "x" * 60 + HOSTILE
    plan = {
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"strategize": {}}},
    }
    issue_id = "review::src.py::abc12345"
    issues = {issue_id: {"status": "open", "detector": "review"}}
    failure = evidence_parsing.EvidenceFailure(
        code="canonical-evidence",
        message="Canonical first line\n  indented TAIL",
        blocking=blocking,
    )
    monkeypatch.setattr(observe_stage, "observe_dimension_breakdown", lambda _si: ({}, []))
    monkeypatch.setattr(
        evidence_parsing,
        "parse_observe_evidence",
        lambda *_args: evidence_parsing.ObserveEvidence(),
    )
    monkeypatch.setattr(evidence_parsing, "parse_cluster_verdicts", lambda _report: [])
    monkeypatch.setattr(
        evidence_parsing,
        "validate_observe_evidence",
        lambda *_args: [failure],
    )
    monkeypatch.setattr(confirmations_basic, "_undo_observe_auto_skips", lambda *_args: 0)
    monkeypatch.setattr(observe_stage, "cascade_clear_dispositions", _noop)
    saved: list[dict] = []
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state={}),
        load_plan=lambda: plan,
        collect_triage_input=lambda *_args: SimpleNamespace(
            review_issues=issues,
            open_issues=issues,
            resolved_issues={},
        ),
        extract_issue_citations=lambda *_args: set(),
        save_plan=lambda current_plan: saved.append(copy.deepcopy(current_plan)),
        append_log_entry=_noop,
    )
    args = argparse.Namespace(report=report, attestation=None)

    def _record_observe() -> None:
        observe_stage._observe_stage_locked(
            args,
            resolved_services=services,
            has_triage_in_queue_fn=lambda _plan: True,
            inject_triage_stages_fn=_noop,
        )

    if blocking:
        # A blocking evidence failure is a refusal now: the canonical bytes
        # ride the exception (exit 2) and nothing reaches stdout.
        with pytest.raises(TriageValidationError) as excinfo:
            _record_observe()

        assert excinfo.value.exit_code == 2
        refusal = str(excinfo.value)
        assert refusal == "REJECTED: Canonical first line\n  indented TAIL"
        _assert_inline_stdout_safe(refusal)
        assert "Canonical first line" not in capsys.readouterr().out
        assert saved == []
        assert "observe" not in plan["epic_triage_meta"]["triage_stages"]
    else:
        # An advisory warning is not a refusal: it stays on stdout, exit 0.
        _record_observe()

        output = capsys.readouterr().out
        _assert_inline_stdout_safe(output)
        assert "  Warning: Canonical first line\n  indented TAIL\n" in output
        assert saved
        assert saved[-1]["epic_triage_meta"]["triage_stages"]["observe"]["report"] == report

    assert failure.message == "Canonical first line\n  indented TAIL"
    assert args.report == report


def test_sense_check_evidence_diagnostic_sanitizes_real_cluster_failure(capsys) -> None:
    report = "The report contains source evidence but does not name a cluster. " + "x" * 80
    cluster_names = [HOSTILE]
    failures = evidence_parsing.validate_report_references_clusters(report, cluster_names)
    assert failures
    message = failures[0].message
    display = failures[0].display_message
    assert display is not None

    assert "\x1b" in message
    assert HOSTILE in message
    assert "\n  The report must mention" in message
    _assert_inline_stdout_safe(display)
    assert HOSTILE not in display
    assert display.startswith("Report references none of the 1 cluster name(s).\n")
    assert "\n  The report must mention" in display
    assert "\n  Cluster names: " in display
    assert cluster_names == [HOSTILE]

    sense_check_stage._print_evidence_failures(
        failures,
        stage_label="sense-check",
        colorize_fn=lambda text, _style: text,
        style="red",
    )

    assert capsys.readouterr().out == f"  REJECTED: {display}\n"
    assert failures[0].message == message


def test_pipeline_validation_prints_sanitized_producer_message_and_keeps_plan_raw(
    tmp_path: Path,
    capsys,
) -> None:
    plan, state = _organize_validation_fixture(HOSTILE)
    original = copy.deepcopy(plan)
    expected_ok, diagnostic = runner_validation.validate_stage_diagnostic(
        "organize",
        plan,
        state,
        tmp_path,
    )
    assert expected_ok is False
    assert diagnostic is not None
    _assert_inline_stdout_safe(diagnostic.display)
    assert "\x1b" in diagnostic.raw
    logs: list[str] = []

    ok, result, report = pipeline_completion.validate_and_confirm_stage(
        stage="organize",
        args=argparse.Namespace(state=None),
        services=SimpleNamespace(load_plan=lambda: plan),
        triage_input=SimpleNamespace(),
        state=state,
        repo_root=tmp_path,
        stage_start=time.monotonic(),
        append_run_log=logs.append,
    )

    output = capsys.readouterr().out
    _assert_inline_stdout_safe(output)
    assert "\n  The report must mention" in output
    assert ok is False
    assert result["status"] == "validation_failed"
    assert result["error"] == diagnostic.raw
    assert report == ""
    assert len(logs) == 1
    assert logs[0].endswith("error=" + diagnostic.raw)
    assert plan == original


def test_sense_content_progress_sanitizes_stdout_but_keeps_prompt_and_log_raw(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    for dirname in ("prompts", "output", "logs"):
        (tmp_path / dirname).mkdir()
    plan = {"clusters": {HOSTILE: {}}}
    original = copy.deepcopy(plan)
    logs: list[str] = []

    def fake_config(**kwargs):
        cluster_name = kwargs["cluster_name"]
        index = kwargs["batch_index"]
        return codex_sense.SenseBatchConfig(
            label=f"content:{cluster_name}",
            prompt=HOSTILE,
            prompt_file=kwargs["prompts_dir"] / f"content-{index}.md",
            output_file=kwargs["output_dir"] / f"content-{index}.txt",
            log_file=kwargs["logs_dir"] / f"content-{index}.log",
        )

    monkeypatch.setattr(codex_sense, "_content_batch_config", fake_config)

    tasks, batch_meta = codex_sense._content_tasks_and_meta(
        clusters=[HOSTILE],
        plan=plan,
        repo_root=tmp_path,
        prompts_dir=tmp_path / "prompts",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
        timeout_seconds=60,
        dry_run=True,
        policy_text="policy",
        content_mode="output_only",
        cli_command="amussis",
        log=logs.append,
    )

    _assert_inline_stdout_safe(capsys.readouterr().out)
    assert tasks == {}
    assert batch_meta[0][0] == f"content:{HOSTILE}"
    assert (tmp_path / "prompts" / "content-0.md").read_bytes().decode() == HOSTILE
    assert logs == [f"sense-check-content batch=1 cluster={HOSTILE}"]
    assert plan == original


def test_sense_non_dry_run_parallel_renderer_sanitizes_label_but_logs_raw(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    for dirname in ("prompts", "output", "logs"):
        (tmp_path / dirname).mkdir()

    def fake_stage_runner(**_kwargs):
        return codex_sense.TriageStageRunResult(exit_code=0)

    monkeypatch.setattr(codex_sense, "active_stage_runner", lambda: fake_stage_runner)
    logs: list[str] = []
    tasks, _batch_meta = codex_sense._content_tasks_and_meta(
        clusters=[HOSTILE],
        plan={"clusters": {HOSTILE: {}}},
        repo_root=tmp_path,
        prompts_dir=tmp_path / "prompts",
        output_dir=tmp_path / "output",
        logs_dir=tmp_path / "logs",
        timeout_seconds=60,
        dry_run=False,
        policy_text="policy",
        content_mode="output_only",
        cli_command="amussis",
        log=logs.append,
    )

    assert set(tasks) == {0}
    assert codex_sense._content_failures(
        tasks=tasks,
        clusters=[HOSTILE],
        log=logs.append,
    ) == []

    output = capsys.readouterr().out
    _assert_inline_stdout_safe(output)
    assert "started" in output
    assert "done" in output
    assert f"sense-check-batch-start content:{HOSTILE}" in logs
    assert any(
        entry.startswith(f"sense-check-batch-done content:{HOSTILE} code=0 ")
        for entry in logs
    )


def test_confirm_observe_sanitizes_persisted_dimension_count(capsys) -> None:
    stages = {
        "observe": {
            "dimension_names": ["canonical_dimension"],
            "dimension_counts": {"canonical_dimension": HOSTILE},
            "issue_count": 0,
            "cited_ids": [],
        }
    }
    original = copy.deepcopy(stages)
    services = SimpleNamespace(append_log_entry=_noop, save_plan=_noop)

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_basic.confirm_observe(
            argparse.Namespace(),
            {"clusters": {}, "queue_order": []},
            stages,
            None,
            services=services,
        )

    assert excinfo.value.exit_code == 2
    assert '--confirm observe --attestation "I have thoroughly reviewed..."' in str(excinfo.value)
    output = capsys.readouterr().out
    _assert_inline_stdout_safe(output)
    assert "If satisfied, confirm:" not in output
    assert HOSTILE not in output
    assert stages == original


def test_reflect_attestation_error_keeps_canonical_multiline(capsys) -> None:
    dimensions = ["dim_one", "dim_two"]
    cluster_names = ["cluster_one", "cluster_two"]
    expected = (
        "Attestation must reference at least one dimension or cluster name.\n"
        "  Valid dimensions: dim_one, dim_two\n"
        "  Valid clusters: cluster_one, cluster_two"
    )
    attestation = "I reviewed the work without naming any summary entry."
    error = confirmations_basic.validate_attestation_diagnostic(
        attestation,
        "reflect",
        dimensions=dimensions,
        cluster_names=cluster_names,
    )
    assert error is not None
    assert error.raw == expected

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_shared.finalize_stage_confirmation(
            plan={"clusters": {}, "queue_order": []},
            stages={"reflect": {}},
            request=confirmations_shared.StageConfirmationRequest(
                stage="reflect",
                attestation=attestation,
                min_attestation_len=10,
                command_hint="confirm reflect",
                validation_stage="reflect",
                validate_attestation_fn=confirmations_basic.validate_attestation_diagnostic,
                validation_kwargs={
                    "dimensions": dimensions,
                    "cluster_names": cluster_names,
                },
                log_action="triage_confirm_reflect",
            ),
            services=SimpleNamespace(append_log_entry=_noop, save_plan=_noop),
        )

    assert excinfo.value.exit_code == 2
    # The refusal keeps the canonical multiline layout byte-for-byte, and it
    # no longer reaches stdout with the "\n  " print prefix.
    assert str(excinfo.value) == expected
    assert capsys.readouterr().out == ""
    assert dimensions == ["dim_one", "dim_two"]
    assert cluster_names == ["cluster_one", "cluster_two"]


def test_attestation_error_sanitizes_names_before_multiline_composition() -> None:
    dimensions = [HOSTILE]
    cluster_names = [HOSTILE]

    error = confirmations_basic.validate_attestation_diagnostic(
        "I reviewed the work without naming any summary entry.",
        "reflect",
        dimensions=dimensions,
        cluster_names=cluster_names,
    )

    assert error is not None
    _assert_inline_stdout_safe(error.display)
    assert HOSTILE not in error.display
    assert "\x1b" in error.raw
    dim_list_raw = error.raw.split("\n  Valid dimensions: ", 1)[1]
    cluster_list_raw = dim_list_raw.split("\n  Valid clusters: ", 1)[1]
    assert HOSTILE in dim_list_raw
    assert HOSTILE in cluster_list_raw
    assert "\n  Valid dimensions:" in error.display
    assert "\n  Valid clusters:" in error.display
    assert dimensions == [HOSTILE]
    assert cluster_names == [HOSTILE]


def test_confirm_stage_keeps_canonical_multiline_attestation_error(capsys) -> None:
    dimensions = ["dim_one"]
    cluster_names = ["cluster_one"]
    attestation = "I reviewed the work without naming any summary entry. " + "x" * 80
    expected = confirmations_basic.validate_attestation(
        attestation,
        "reflect",
        dimensions=dimensions,
        cluster_names=cluster_names,
    )
    assert expected is not None

    with pytest.raises(TriageValidationError) as excinfo:
        stage_policy.confirm_stage(
            plan={"clusters": {}},
            stage_record={},
            attestation=attestation,
            request=stage_policy.AutoConfirmStageRequest(
                stage_name="reflect",
                stage_label="Reflect",
                blocked_heading="blocked",
                confirm_cmd="confirm reflect",
                inline_hint="hint",
                dimensions=dimensions,
                cluster_names=cluster_names,
            ),
            save_plan_fn=_noop,
        )

    assert excinfo.value.exit_code == 2
    # The canonical multiline layout survives the channel change byte-for-byte;
    # only the stdout "  " print prefix does not.
    assert str(excinfo.value) == expected
    assert capsys.readouterr().out == ""


def test_cluster_evidence_message_keeps_canonical_multiline() -> None:
    failures = evidence_parsing.validate_report_references_clusters(
        "I organized everything and it looks great.",
        ["fix-auth-bugs", "refactor-api"],
    )

    assert failures[0].message == (
        "Report references none of the 2 cluster name(s).\n"
        "\n"
        "  The report must mention at least one cluster by name to prove\n"
        "  awareness of the plan structure.\n"
        "\n"
        "  Cluster names: fix-auth-bugs, refactor-api"
    )


def test_cluster_evidence_validation_still_uses_raw_names() -> None:
    cluster_names = [HOSTILE]

    assert evidence_parsing.validate_report_references_clusters(HOSTILE, cluster_names) == []
    assert cluster_names == [HOSTILE]


def test_multiple_evidence_failures_keep_canonical_multiline(capsys) -> None:
    failures = [
        evidence_parsing.EvidenceFailure(
            code="first",
            message="First line\n  indented detail",
            blocking=True,
        ),
        evidence_parsing.EvidenceFailure(
            code="second",
            message="Second line\n\n  final detail",
            blocking=False,
        ),
    ]

    sense_check_stage._print_evidence_failures(
        failures,
        stage_label="sense-check",
        colorize_fn=lambda text, _style: text,
        style="red",
    )

    assert capsys.readouterr().out == (
        "  REJECTED: First line\n"
        "  indented detail\n"
        "\n"
        "  Warning: Second line\n"
        "\n"
        "  final detail\n"
    )
    assert failures[0].message == "First line\n  indented detail"
    assert failures[1].message == "Second line\n\n  final detail"


def test_runner_validation_keeps_canonical_multiline_error(
    tmp_path: Path,
    capsys,
) -> None:
    plan, state = _organize_validation_fixture("canonical-cluster")
    expected = (
        "Report references none of the 1 cluster name(s).\n"
        "\n"
        "  The report must mention at least one cluster by name to prove\n"
        "  awareness of the plan structure.\n"
        "\n"
        "  Cluster names: canonical-cluster"
    )

    ok, message = runner_validation.validate_stage("organize", plan, state, tmp_path)
    assert ok is False
    assert message == expected

    pipeline_ok, result, report = pipeline_completion.validate_and_confirm_stage(
        stage="organize",
        args=argparse.Namespace(state=None),
        services=SimpleNamespace(load_plan=lambda: plan),
        triage_input=SimpleNamespace(),
        state=state,
        repo_root=tmp_path,
        stage_start=time.monotonic(),
        append_run_log=_noop,
    )

    assert pipeline_ok is False
    assert result["error"] == expected
    assert report == ""
    assert capsys.readouterr().out == (
        f"  Stage organize: validation failed: {expected}\n"
        "  Re-run to resume.\n"
    )


def test_organize_warning_sanitizes_cluster_name_fragment(monkeypatch) -> None:
    plan = {"clusters": {}}
    original = copy.deepcopy(plan)
    monkeypatch.setattr(runner_validation, "_cluster_file_overlaps", lambda _plan: [])
    monkeypatch.setattr(
        runner_validation,
        "_clusters_with_directory_scatter",
        lambda _plan: [(HOSTILE, 5, 6)],
    )
    monkeypatch.setattr(
        runner_validation,
        "_clusters_with_high_step_ratio",
        lambda _plan: [],
    )

    warnings = runner_validation._organize_stage_warnings(plan)

    assert len(warnings) == 1
    _assert_inline_stdout_safe(warnings[0].display)
    assert HOSTILE not in warnings[0].display
    assert warnings[0].display.startswith("Theme-grouped clusters (5+ dirs): ")
    assert "\x1b" in warnings[0].raw
    assert HOSTILE in warnings[0].raw
    assert plan == original


def test_organize_gap_message_sanitizes_cluster_name_fragment(
    monkeypatch,
    tmp_path: Path,
) -> None:
    plan, state = _organize_validation_fixture(HOSTILE)
    original = copy.deepcopy(plan)
    monkeypatch.setattr(
        runner_validation,
        "unenriched_clusters",
        lambda *_args: [(HOSTILE, ["detail"])],
    )
    stages = plan["epic_triage_meta"]["triage_stages"]

    ok, diagnostic = runner_validation._validate_organize_stage(plan, state, stages)

    assert ok is False
    assert diagnostic is not None
    _assert_inline_stdout_safe(diagnostic.display)
    assert HOSTILE not in diagnostic.display
    assert diagnostic.display.startswith("Unenriched clusters: ")
    assert "\x1b" in diagnostic.raw
    assert HOSTILE in diagnostic.raw
    assert plan == original


@pytest.mark.parametrize("case", ["duplicates", "missing", "extras"])
def test_sense_decision_target_messages_sanitize_fragments(
    monkeypatch,
    tmp_path: Path,
    case,
) -> None:
    issue_id = "review::src.py::abc12345"
    if case == "duplicates":
        targets = ["canonical"]
        entries = {"canonical": "keep"}
        duplicates = [HOSTILE]
        prefix = "Sense-check report duplicates decision targets: "
    elif case == "missing":
        targets = [HOSTILE]
        entries = {"canonical": "keep"}
        duplicates = []
        prefix = "Sense-check report missing decision(s) for: "
    else:
        targets = ["canonical"]
        entries = {"canonical": "keep", HOSTILE: "skip"}
        duplicates = []
        prefix = "Sense-check report references non-live target(s): "
    report = "Verified src/example.py and the canonical cluster. " + "x" * 80
    plan = {
        "clusters": {
            "canonical": {
                "description": "Canonical cluster",
                "issue_ids": [issue_id],
                "action_steps": [
                    {
                        "title": "Fix",
                        "detail": "Update src/example.py and verify behavior.",
                        "effort": "small",
                        "issue_refs": [issue_id],
                    }
                ],
            }
        },
        "epic_triage_meta": {
            "triage_stages": {
                "sense-check": {"report": report, "value_targets": targets}
            }
        },
    }
    state = {"issues": {issue_id: {"status": "open", "detector": "review"}}}
    original_plan = copy.deepcopy(plan)
    parsed = evidence_parsing.DecisionLedger(
        entries=dict(entries),
        duplicates=list(duplicates),
    )
    original_parsed = copy.deepcopy(parsed)
    monkeypatch.setattr(runner_validation, "run_enrich_quality_checks", lambda *_a, **_k: [])
    monkeypatch.setattr(runner_validation, "validate_report_has_file_paths", lambda _r: [])
    monkeypatch.setattr(runner_validation, "validate_report_references_clusters", lambda *_a: [])
    monkeypatch.setattr(
        runner_validation,
        "parse_value_check_decision_ledger",
        lambda _report: parsed,
    )

    ok, diagnostic = runner_validation._validate_sense_check_stage(
        plan,
        state,
        tmp_path,
        plan["epic_triage_meta"]["triage_stages"],
    )

    assert ok is False
    assert diagnostic is not None
    _assert_inline_stdout_safe(diagnostic.display)
    assert HOSTILE not in diagnostic.display
    assert diagnostic.display.startswith(prefix)
    assert "\x1b" in diagnostic.raw
    assert HOSTILE in diagnostic.raw
    assert diagnostic.raw.startswith(prefix)
    assert plan == original_plan
    assert parsed == original_parsed


def test_completion_cycle_message_sanitizes_cluster_name_and_keeps_plan_raw(
    monkeypatch,
) -> None:
    plan = {
        "clusters": {
            HOSTILE: {
                "issue_ids": ["review::id"],
                "depends_on_clusters": [HOSTILE],
            }
        }
    }
    original = copy.deepcopy(plan)
    monkeypatch.setattr(
        completion_decisions,
        "active_triage_issue_scope",
        lambda *_args: {"review::id"},
    )
    monkeypatch.setattr(
        completion_decisions,
        "scoped_manual_clusters_with_issues",
        lambda *_args: ["canonical"],
    )
    monkeypatch.setattr(completion_decisions, "unenriched_clusters", lambda *_args: [])
    monkeypatch.setattr(completion_decisions, "unclustered_review_issues", lambda *_args: [])
    monkeypatch.setattr(
        completion_decisions,
        "triage_scoped_plan",
        lambda current_plan, _state: current_plan,
    )

    readiness = completion_policy.evaluate_completion_readiness(plan, None)

    assert readiness.ok is False
    _assert_inline_stdout_safe(readiness.message)
    assert HOSTILE not in readiness.message
    assert readiness.message.startswith("Cluster ")
    assert readiness.message.endswith(" depends on itself.")
    assert plan == original
    assert completion_policy._validate_cluster_dependency_cycles(
        {"canonical": {"depends_on_clusters": ["canonical"]}}
    ) == (False, "Cluster canonical depends on itself.")


# ---------------------------------------------------------------------------
# The refusal channel carries the whole control-sequence class, not one form
# ---------------------------------------------------------------------------

#: Every escape class the delta's CSI-only stripper missed, in one captured
#: block: OSC (``\x1b]…\x07``), Fe (``\x1bM``), the save/restore cursor pair
#: (``\x1b7``/``\x1b8``), charset selection (``\x1b(B``), a lone ESC, DEL, C1, a
#: bidi override and a bare CR. A CSI-only regex leaves all of them, and
#: ``str.splitlines()`` then treats the surviving C1 as a line break -- so the
#: refusal gained a line the gate never printed, on top of the sequences a log
#: file was never supposed to collect.
_HOSTILE_BLOCK = (
    "  Guidance line\x1b]0;forged title\x07\x1bM\x1b7\x1b8\x1b(B\x1b\x7f\x85\u202e\r\n"
    "  second line\x1b[2J tail"
)

#: The bytes a refusal must never carry, whichever escape form hid them.
_CONTROL_BYTES = ("\x1b", "\x07", "\x7f", "\x85", "\u202e", "\r")


def _assert_control_free(text: str) -> None:
    for ch in _CONTROL_BYTES:
        assert ch not in text, (repr(ch), repr(text))


def _assert_hostile_block_refusal_safe(refusal: str) -> None:
    """Assert the shared expectation for all three completion refusal sites.

    ``safe_block`` rewrites control bytes and keeps the block's own newlines,
    so the two-line guidance stays two lines with its margin intact while every
    escape class is gone -- including the CSI form the old regex did strip.
    """
    _assert_control_free(refusal)
    lines = refusal.splitlines()
    assert len(lines) == 2, repr(refusal)
    assert lines[0].startswith("Guidance line"), repr(lines[0])
    assert "]0;forged title" in lines[0]
    assert lines[1] == "  second line [2J tail", repr(lines[1])


@pytest.mark.parametrize("channel", ["gate", "lookup", "readiness"])
def test_completion_refusals_strip_every_escape_class_not_just_csi(
    monkeypatch,
    capsys,
    channel,
) -> None:
    """One hostile captured block, refused through each of the three sites.

    The completion gates render their guidance and the refusal rides the
    exception to stderr, so this is the boundary the delta's own contract puts
    beyond the terminal: a driver prints it and a log file keeps it.
    """

    def _emit() -> None:
        print(_HOSTILE_BLOCK, end="")

    if channel == "gate":
        with pytest.raises(TriageValidationError) as excinfo:
            completion_stage._run_refusing_gate(
                lambda: (_emit(), False)[1], refuse_usage, "fallback"
            )
        assert excinfo.value.exit_code == 2
    elif channel == "lookup":
        with pytest.raises(TriageValidationError) as excinfo:
            completion_stage._run_refusing_lookup(
                lambda: (_emit(), None)[1], refuse_usage, "fallback"
            )
        assert excinfo.value.exit_code == 2
    else:
        plan = {"epic_triage_meta": {"triage_stages": {"organize": {}}}}
        services = SimpleNamespace(
            load_plan=lambda: plan,
            save_plan=_noop,
            command_runtime=lambda _args: SimpleNamespace(state={}),
            append_log_entry=_noop,
        )
        monkeypatch.setattr(completion_stage, "has_triage_in_queue", lambda _plan: True)
        monkeypatch.setattr(completion_stage, "active_triage_issue_scope", lambda *_args: set())
        monkeypatch.setattr(completion_stage, "triage_scoped_plan", lambda _plan, _state: _plan)
        monkeypatch.setattr(completion_stage, "_underspecified_steps", lambda _plan: [])
        monkeypatch.setattr(completion_stage, "sync_undispositioned_triage_meta", lambda *_a, **k: [])
        for name in (
            "_require_organize_stage_for_complete",
            "_auto_confirm_stage_for_complete",
            "_require_enrich_stage_for_complete",
            "_auto_confirm_enrich_for_complete",
            "_require_sense_check_stage_for_complete",
        ):
            monkeypatch.setattr(completion_stage, name, lambda **_kw: True)

        def _readiness(*_args, **_kwargs):
            _emit()
            return SimpleNamespace(
                ok=False, stage_gate_failed=False, message="", organized=0, total=0
            )

        monkeypatch.setattr(completion_stage, "evaluate_completion_readiness", _readiness)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            completion_stage._cmd_triage_complete(
                SimpleNamespace(strategy=None, attestation=None), services=services
            )

    _assert_hostile_block_refusal_safe(str(excinfo.value))
    # The refusal never also reached stdout: the capture is not a print.
    assert "Guidance line" not in capsys.readouterr().out


def test_triage_completion_has_no_second_escape_sanitizer() -> None:
    """The leaky CSI-only regex is gone, not kept beside the canonical one.

    ``_strip_ansi`` was the last line of defence on three refusal sites and it
    matched only ``CSI``; the canonical sanitizer in
    :mod:`amussis.base.output.terminal` is the single mechanism now, so a
    local escape regex in this module would be a second convention.
    """
    source = Path(completion_stage.__file__).read_text(encoding="utf-8")

    assert "_strip_ansi" not in source
    assert "_ANSI_ESCAPE_RE" not in source
    assert "\\x1b" not in source
    assert not hasattr(completion_stage, "_strip_ansi")
    assert not hasattr(completion_stage, "_ANSI_ESCAPE_RE")


# ---------------------------------------------------------------------------
# REFLECT accounting: the token resolver is not a sanitizer
# ---------------------------------------------------------------------------

def _reflect_flow_services(plan: dict, open_issues: dict) -> tuple[SimpleNamespace, list[dict]]:
    saved: list[dict] = []
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state={}),
        load_plan=lambda: plan,
        save_plan=lambda current: saved.append(current.copy()),
        collect_triage_input=lambda _plan, _state: SimpleNamespace(
            open_issues=open_issues, resolved_issues={}
        ),
        extract_issue_citations=lambda _report, _valid_ids: set(),
        append_log_entry=_noop,
        detect_recurring_patterns=lambda _open, _resolved: {},
    )
    return services, saved


def test_reflect_accounting_refusal_sanitizes_hostile_issue_id(
    monkeypatch,
    capsys,
) -> None:
    """Two issues sharing a short hash force the FULL ``review::<file>::<hash>``.

    :func:`display_reflect_issue_tokens` is a token resolver: it hands back the
    short hash when it is unambiguous and the whole issue id when it is not. The
    file segment of that id is repository-controlled, so a filename carrying
    control sequences used to reach stderr verbatim on the reflect refusal.
    """
    hostile_id = f"review::{HOSTILE}::abc12345"
    canonical_id = "review::other.py::abc12345"
    plan = {
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {"report": "x" * 120, "confirmed_at": "2026-03-09T00:00:00Z"}
            }
        }
    }
    services, saved = _reflect_flow_services(plan, {hostile_id: {"status": "open"}, canonical_id: {"status": "open"}})
    monkeypatch.setattr(reflect_stage, "has_triage_in_queue", lambda _plan: True)

    with pytest.raises(TriageValidationError) as excinfo:
        reflect_stage._cmd_stage_reflect(
            argparse.Namespace(
                report=(
                    "Cluster alpha will handle the naming issue in src/a.ts after "
                    "reviewing the current resolved history and recurring dimensions. " * 2
                ),
                attestation=None,
            ),
            services=services,
        )

    refusal = str(excinfo.value)
    assert excinfo.value.exit_code == 2
    _assert_inline_stdout_safe(refusal)
    _assert_control_free(refusal)
    assert "Missing: " in refusal
    assert HOSTILE not in refusal
    assert hostile_id not in refusal
    assert canonical_id in refusal  # a canonical token passes through byte-identical
    assert saved == []
    assert "Missing:" not in capsys.readouterr().out


def test_reflect_accounting_renderer_canonical_tokens_are_byte_identical(capsys) -> None:
    """The ledger diagnostics a runner consumes do not gain spacing from this fix."""
    rendering_stage.validate_and_report_reflect_accounting(
        report="nothing accounted for",
        valid_ids={"review::src/a.py::aaaabbbb", "review::src/b.py::ccccdddd"},
    )

    assert capsys.readouterr().out == (
        "  Reflect report must account for every open review issue exactly once.\n"
        "    Missing: aaaabbbb, ccccdddd\n"
        "  Fix the reflect blueprint before running organize.\n"
        "  Expected format — include a ## Coverage Ledger section:\n"
        '    - <token> -> cluster "cluster-name"\n'
        '    - <token> -> skip "reason"\n'
        "  Use the exact required ledger token for each issue.\n"
    )


# ---------------------------------------------------------------------------
# OBSERVE evidence: the three presence kinds must declare a display copy
# ---------------------------------------------------------------------------

_OBSERVE_PRESENCE_CODES = {
    "missing_verdict_reasoning",
    "missing_files_read",
    "missing_recommendation",
}


def test_observe_presence_failures_declare_sanitized_display_copy() -> None:
    """Every data-bearing observe kind ships a raw and a clean copy."""
    hostile = evidence_parsing.ObserveAssessment(
        issue_hash=HOSTILE,
        verdict="genuine\x1bM",
        verdict_reasoning="",
        files_read=[],
        recommendation="",
    )
    failures = evidence_parsing.validate_observe_evidence(
        evidence_parsing.ObserveEvidence(entries=[hostile]), issue_count=1
    )

    assert {failure.code for failure in failures} == _OBSERVE_PRESENCE_CODES
    for failure in failures:
        # The machine-readable copy keeps the report's own bytes.
        assert HOSTILE in failure.message
        assert failure.display_message is not None
        # The display copy carries the same guidance, minus the control bytes.
        _assert_inline_stdout_safe(failure.display_message)
        _assert_control_free(failure.display_message)
        assert HOSTILE not in failure.display_message
        assert "\t" not in failure.display_message
        assert "[2J [31mFAKE FORGED " in failure.display_message
        assert "] genuine M" in failure.display_message


def test_observe_presence_failure_canonical_bytes_unchanged() -> None:
    """A canonical hash/verdict formats identically in both copies."""
    entry = evidence_parsing.ObserveAssessment(
        issue_hash="34580232",
        verdict="false positive",
        verdict_reasoning="",
        files_read=[],
        recommendation="",
    )
    failures = evidence_parsing.validate_observe_evidence(
        evidence_parsing.ObserveEvidence(entries=[entry]), issue_count=1
    )
    by_code = {failure.code: failure for failure in failures}

    assert set(by_code) == _OBSERVE_PRESENCE_CODES
    assert by_code["missing_verdict_reasoning"].message.startswith(
        "1 of 1 assessment(s) have no verdict_reasoning.\n"
    )
    assert by_code["missing_files_read"].message.startswith(
        "1 of 1 assessment(s) have no files_read.\n"
    )
    assert by_code["missing_recommendation"].message.startswith(
        "1 of 1 assessment(s) have no recommendation.\n"
    )
    for failure in failures:
        assert failure.display_message == failure.message
    assert (
        "  Entries missing reasoning:\n    [34580232] false positive"
        in by_code["missing_verdict_reasoning"].display_message
    )


def test_observe_refusal_carries_sanitized_presence_failure(monkeypatch, capsys) -> None:
    """The observe refusal reaches stderr with no control bytes at all."""
    report = "Observed the issue with source evidence. " + "x" * 60 + HOSTILE
    plan = {
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"strategize": {}}},
    }
    issue_id = "review::src.py::abc12345"
    issues = {issue_id: {"status": "open", "detector": "review"}}
    hostile = evidence_parsing.ObserveAssessment(
        issue_hash=HOSTILE,
        verdict="genuine\x07",
        verdict_reasoning="",
        files_read=[],
        recommendation="",
    )
    monkeypatch.setattr(observe_stage, "observe_dimension_breakdown", lambda _si: ({}, []))
    monkeypatch.setattr(
        evidence_parsing,
        "parse_observe_evidence",
        lambda *_args: evidence_parsing.ObserveEvidence(entries=[hostile]),
    )
    monkeypatch.setattr(evidence_parsing, "parse_cluster_verdicts", lambda _report: [])
    monkeypatch.setattr(confirmations_basic, "_undo_observe_auto_skips", lambda *_args: 0)
    monkeypatch.setattr(observe_stage, "cascade_clear_dispositions", _noop)
    saved: list[dict] = []
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state={}),
        load_plan=lambda: plan,
        collect_triage_input=lambda *_args: SimpleNamespace(
            review_issues=issues, open_issues=issues, resolved_issues={}
        ),
        extract_issue_citations=lambda *_args: set(),
        save_plan=lambda current_plan: saved.append(copy.deepcopy(current_plan)),
        append_log_entry=_noop,
    )

    with pytest.raises(TriageValidationError) as excinfo:
        observe_stage._observe_stage_locked(
            argparse.Namespace(report=report, attestation=None),
            resolved_services=services,
            has_triage_in_queue_fn=lambda _plan: True,
            inject_triage_stages_fn=_noop,
        )

    refusal = str(excinfo.value)
    assert excinfo.value.exit_code == 2
    _assert_inline_stdout_safe(refusal)
    _assert_control_free(refusal)
    assert refusal.startswith("REJECTED:")
    assert HOSTILE not in refusal
    assert saved == []
    assert "observe" not in plan["epic_triage_meta"]["triage_stages"]
    assert "REJECTED" not in capsys.readouterr().out


def test_evidence_display_formatter_sanitizes_a_fallback_message() -> None:
    """A failure kind with no display copy is not trusted to be static text.

    The fallback is the one place a failure reaches the terminal without having
    declared a display copy, so it is rewritten too rather than trusted. It
    keeps the block's newlines -- the layout the templates depend on -- and the
    raw machine-readable twin still ships the report's own bytes untouched.
    """
    failure = evidence_parsing.EvidenceFailure(
        code="future-kind", message=f"Static lead-in\n    {HOSTILE}"
    )

    formatted = evidence_parsing.format_evidence_failures_for_display(
        [failure], stage_label="observe"
    )

    _assert_control_free(formatted)
    assert HOSTILE not in formatted
    assert formatted.startswith("  REJECTED: Static lead-in\n    ")
    assert failure.message == f"Static lead-in\n    {HOSTILE}"
    assert evidence_parsing.format_evidence_failures([failure], stage_label="observe") == (
        f"  REJECTED: Static lead-in\n    {HOSTILE}"
    )


def test_evidence_display_formatter_rewrites_a_leaky_declared_copy() -> None:
    """A producer that forgets ``safe_display`` cannot reach the refusal.

    This is the case the per-site wrappers never covered: the display copy
    exists, so the fallback branch is not taken, and the only thing between it
    and stderr is the formatter's own rewrite. The rewrite is idempotent, so a
    correctly composed copy passes through byte-identically -- which is what
    makes hardening the choke point cheaper than hardening four call sites.
    """
    leaky = evidence_parsing.EvidenceFailure(
        code="future-data-kind",
        message=f"Static lead-in\n    {HOSTILE}",
        display_message=f"Static lead-in\n    {HOSTILE}",
    )
    composed = evidence_parsing.EvidenceFailure(
        code="well-behaved-kind",
        message=f"Static lead-in\n    {HOSTILE}",
        display_message="Static lead-in\n    [2J [31mFAKE FORGED xTAIL",
    )

    leaky_formatted = evidence_parsing.format_evidence_failures_for_display(
        [leaky], stage_label="organize"
    )
    _assert_control_free(leaky_formatted)
    assert HOSTILE not in leaky_formatted
    assert leaky_formatted.startswith("  REJECTED: Static lead-in\n    ")

    canonical = evidence_parsing.format_evidence_failures_for_display(
        [composed], stage_label="organize"
    )
    assert canonical == "  REJECTED: Static lead-in\n    [2J [31mFAKE FORGED xTAIL"


# ---------------------------------------------------------------------------
# The refusal boundary is one mechanism, not four call-site wrappers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("stage_module", ["observe", "reflect", "organize", "sense_check"])
def test_every_evidence_refusal_routes_through_the_single_choke_point(
    stage_module,
) -> None:
    """All four evidence refusals raise the formatter's output, unwrapped.

    The advisory this replaces was "two sites wrap, two do not" -- a boundary
    that holds only while every call site remembers. Moving the rewrite into
    :func:`format_evidence_failures_for_display` makes the guarantee a property
    of the function every site already calls, so a fifth site inherits it and a
    second `safe_block` copy at the call site would be the duplication this
    guard forbids.
    """
    modules = {
        "observe": observe_stage,
        "reflect": reflect_stage,
        "organize": organize_stage,
        "sense_check": sense_check_stage,
    }
    source = Path(modules[stage_module].__file__).read_text(encoding="utf-8")
    tight = "".join(source.split())

    assert "format_evidence_failures_for_display(" in tight
    assert "refuse_usage(format_evidence_failures_for_display(" in tight
    assert "safe_block(format_evidence_failures_for_display(" not in tight


def _stub_organize_gates(monkeypatch, cluster_names: list[str]) -> None:
    """Clear every organize gate except the cluster-reference evidence check."""
    monkeypatch.setattr(
        organize_stage, "triage_open_review_ids_from_state", lambda _plan, _state: set()
    )
    monkeypatch.setattr(organize_stage, "auto_confirm_reflect_for_organize", lambda **_kw: True)
    monkeypatch.setattr(
        organize_stage, "_manual_clusters_or_error", lambda _plan, open_review_ids=None: list(cluster_names)
    )
    monkeypatch.setattr(organize_stage, "_clusters_enriched_or_error", lambda _plan, _state: True)
    monkeypatch.setattr(
        organize_stage, "_unclustered_review_issues_or_error", lambda _plan, _state: True
    )
    monkeypatch.setattr(
        organize_stage, "_validate_organize_against_ledger_or_error", lambda **_kw: True
    )
    monkeypatch.setattr(organize_stage, "validate_backlog_promotions_executed", lambda **_kw: [])
    monkeypatch.setattr(
        organize_stage, "_enforce_cluster_activity_for_organize", lambda **_kw: True
    )
    monkeypatch.setattr(organize_stage, "_organize_report_or_error", lambda report: report)


def _organize_refusal(monkeypatch) -> str:
    """Run the real organize submission and return the refusal it raises."""
    services = SimpleNamespace(
        collect_triage_input=lambda _plan, _state: {},
        detect_recurring_patterns=lambda *_args, **_kwargs: [],
        save_plan=lambda _plan: None,
    )

    with pytest.raises(TriageValidationError) as excinfo:
        organize_stage._validate_organize_submission(
            args=argparse.Namespace(),
            plan={"clusters": {}},
            state={"issues": {}},
            stages={"observe": {}, "reflect": {}},
            report="x" * 120,
            attestation=None,
            is_reuse=False,
            services=services,
        )

    assert excinfo.value.exit_code == 2
    return str(excinfo.value)


def test_organize_refusal_is_plain_text_without_a_call_site_wrapper(
    monkeypatch,
) -> None:
    """The site the advisory named, proven at runtime rather than by inspection.

    The failure carries no ``display_message``, so this is the whole chain with
    nothing between it and stderr: raw repository-derived bytes -> the formatter
    choke point -> ``refuse_usage``. organize declares no wrapper of its own, and
    the template's layout still survives -- the rewrite touches bytes, not lines.
    """
    _stub_organize_gates(monkeypatch, [HOSTILE])
    monkeypatch.setattr(
        evidence_parsing,
        "validate_report_references_clusters",
        lambda _report, _clusters: [
            evidence_parsing.EvidenceFailure(
                code="future-organize-kind",
                message=f"Report references none of the 1 cluster name(s).\n    {HOSTILE}",
            )
        ],
    )

    refusal = _organize_refusal(monkeypatch)

    _assert_control_free(refusal)
    assert HOSTILE not in refusal
    assert refusal.startswith("REJECTED: Report references none of the 1 cluster name(s).\n    ")


def test_organize_refusal_sanitizes_cluster_names_through_the_same_choke_point(
    monkeypatch,
) -> None:
    """The real producer's display copy rides the same unwrapped route.

    A no-regression guard: the cluster name was already safe-displayed by the
    producer before this fix, so it passed at HEAD too. What it pins is that the
    site keeps routing the formatter's value straight into ``refuse_usage`` --
    the guarantee the choke point now provides is only as good as that route.
    """
    _stub_organize_gates(monkeypatch, [HOSTILE])

    refusal = _organize_refusal(monkeypatch)

    _assert_control_free(refusal)
    assert HOSTILE not in refusal
    assert refusal.startswith("REJECTED: Report references none of the 1 cluster name(s).")
    assert "\n\n  The report must mention at least one cluster by name to prove" in refusal
    assert "  Cluster names: " in refusal
    assert "TAIL" in refusal


def test_reflect_skip_evidence_channel_needs_no_call_site_wrapper() -> None:
    """Why removing reflect's site wrapper for the skip channel cost nothing.

    The skip check only fires on an *empty* reason and its hash group is
    ``[0-9a-f]{6,}``, so no report line can contribute a control byte to the
    message -- let alone a line break, since ``report.splitlines()`` has already
    consumed ``\r``, ``\x85`` and ``\u2028``. The channel is therefore doubly
    safe: the producer cannot carry the bytes, and the choke point rewrites them
    if a future kind relaxes that.
    """
    hostile_reports = [
        "Skip: [abc123] (\x1b[2J)\n",
        "Skip: [abc123] (\x07)\n",
        "Skip: [abc123] (\x7f)\n",
        "Skip: [abc123] (\u202e)\n",
        "Skip: [abc123] (\x85tail)\n",
        "Skip: [abc123] (\u2028tail)\n",
        "Skip: [abc123] (\rtail)\n",
        "Skip: [\x1b[31mabc123] (a reason)\n",
    ]
    for report in hostile_reports:
        assert evidence_parsing.validate_reflect_skip_evidence(report) == [], repr(report)

    failures = evidence_parsing.validate_reflect_skip_evidence("Skip: [abc123] (   )\n")
    assert failures and failures[0].display_message is None  # the raw fallback branch

    formatted = evidence_parsing.format_evidence_failures_for_display(
        failures, stage_label="reflect"
    )
    _assert_control_free(formatted)
    assert formatted.splitlines()[-1] == '    [abc123] ""'


def test_sense_check_advisory_print_is_control_free_even_when_a_producer_forgets(
    capsys,
) -> None:
    """The non-blocking path shares the choke point, so it inherits the rewrite."""
    failure = evidence_parsing.EvidenceFailure(
        code="future-data-kind",
        message=f"Static lead-in\n    {HOSTILE}",
        display_message=f"Static lead-in\n    {HOSTILE}",
        blocking=False,
    )

    sense_check_stage._print_evidence_failures(
        [failure],
        stage_label="sense-check",
        colorize_fn=lambda text, _style: text,
        style="yellow",
    )

    out = capsys.readouterr().out
    _assert_control_free(out)
    assert HOSTILE not in out
    assert out.startswith("  Warning: Static lead-in\n    ")
    assert "TAIL" in out


# ---------------------------------------------------------------------------
# The success-path replay: colour survives, hostile fragments do not
# ---------------------------------------------------------------------------

class _TtyStdout(io.StringIO):
    """A stdout that reports itself as a terminal, so ``colorize`` colours."""

    def isatty(self) -> bool:
        return True


def test_completion_replay_keeps_colour_but_never_replays_hostile_fragments(monkeypatch) -> None:
    """The replay is verbatim, so its safety lives in the printer.

    ``_TtyMirror`` mirrors the real stdout's TTY status, so a gate's own colour
    escapes survive into the replay -- stripping them would cost the operator
    the rendering they were promised. What must not survive is a repo-derived
    fragment, and that is decided where the fragment is composed:
    :func:`_print_new_issues_since_last` safe-displays the issue id and the
    summary. This drives that real printer through the real replay wrapper.
    """
    hostile_id = HOSTILE  # an id with no ``::`` separator is echoed whole by short_issue_id
    si = SimpleNamespace(
        new_since_last=[hostile_id],
        review_issues={hostile_id: {"summary": "A \x1b[2J naming issue\x07\u202e"}},
    )
    monkeypatch.delenv("NO_COLOR", raising=False)
    tty = _TtyStdout()
    monkeypatch.setattr(sys, "stdout", tty)

    passed = completion_stage._run_refusing_gate(
        lambda: (rendering_stage._print_new_issues_since_last(si), True)[1],
        refuse_usage,
        "fallback",
    )

    assert passed is True
    replayed = tty.getvalue()
    # The gate's own colour and margin survive the capture untouched.
    assert "\033[36m  1 new issue(s) since last triage:" in replayed
    assert "\033[0m" in replayed
    # Nothing the repository wrote rides along.
    assert HOSTILE not in replayed
    _assert_control_free(replayed.replace("\033[36m", "").replace("\033[0m", ""))
    assert "\x1b[2J naming" not in replayed
    assert "A [2J naming issue" in replayed
    assert "TAIL" in replayed


def test_completion_recovery_rows_sanitize_issue_ids_and_keep_them_raw(
    monkeypatch, capsys
) -> None:
    """The recovery preview is display text; the persisted set stays raw."""
    hostile_id = f"review::{HOSTILE}::abc12345"
    canonical_id = "review::other.py::11112222"
    plan = {"epic_triage_meta": {}}
    saved: list[dict] = []
    monkeypatch.setattr(
        completion_stage,
        "sync_undispositioned_triage_meta",
        lambda *_args, **_kwargs: [hostile_id, canonical_id],
    )
    services = SimpleNamespace(save_plan=lambda _p: saved.append(copy.deepcopy(_p)))

    missing = completion_stage._record_incomplete_recovery(
        plan=plan,
        state={},
        services=services,
        reason="completion validation failed",
    )

    out = capsys.readouterr().out
    _assert_inline_stdout_safe(out)
    _assert_control_free(out)
    assert HOSTILE not in out
    assert hostile_id not in out
    assert canonical_id in out
    assert missing == [hostile_id, canonical_id]
    assert saved
