"""Direct tests for triage stage-policy and reflect-accounting helpers."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from amussis.base.exception_sets import CommandError
from amussis.app.commands.plan.triage import workflow as triage_workflow_mod
from amussis.app.commands.plan.triage.stages import rendering as triage_rendering_mod
from amussis.engine._plan.triage.stages import evidence_parsing as evidence_parsing_mod
from amussis.engine._plan.triage.validation import (
    reflect_accounting as reflect_accounting_mod,
)
from amussis.app.commands.plan.triage.validation import (
    stage_policy as stage_policy_mod,
)
from amussis.engine.plan_triage import compute_triage_progress


def test_confirm_stage_records_confirmation(monkeypatch) -> None:
    monkeypatch.setattr(stage_policy_mod, "utc_now", lambda: "2026-03-12T12:00:00Z")
    saved: list[dict] = []
    plan = {"clusters": {}}
    stage_record: dict[str, str] = {}

    ok = stage_policy_mod.confirm_stage(
        plan=plan,
        stage_record=stage_record,
        attestation=(
            "I verified the observe stage against the naming_quality findings "
            "in this batch and confirmed the stage summary is accurate."
        ),
        request=stage_policy_mod.AutoConfirmStageRequest(
            stage_name="observe",
            stage_label="Observe",
            blocked_heading="blocked",
            confirm_cmd="cmd",
            inline_hint="hint",
            dimensions=["naming_quality"],
        ),
        save_plan_fn=lambda current_plan: saved.append(dict(current_plan)),
    )

    assert ok is True
    assert stage_record["confirmed_at"] == "2026-03-12T12:00:00Z"
    assert "verified the observe stage" in stage_record["confirmed_text"]
    assert len(saved) == 1


def test_compute_triage_progress_blocks_sense_check_until_enrich_confirmed() -> None:
    # strategize is recorded and confirmed for real: the stage view no longer
    # synthesizes a phantom "legacy" strategize, so a fixture that wants to
    # exercise a later gate must carry the earlier stages itself.
    stages = {
        "strategize": {"report": "brief", "confirmed_at": "2026-03-12T11:00:00Z"},
        "observe": {"report": "obs", "confirmed_at": "2026-03-12T12:00:00Z"},
        "reflect": {"report": "ref", "confirmed_at": "2026-03-12T12:05:00Z"},
        "organize": {"report": "org", "confirmed_at": "2026-03-12T12:10:00Z"},
        "enrich": {"report": "ready but not confirmed"},
    }

    progress = compute_triage_progress(stages)

    assert progress.current_stage is None
    assert progress.next_command == "amussis plan triage --confirm enrich"
    assert progress.blocked_reason == (
        "Verify accuracy, structure & value blocked until Make steps executor-ready (detail, refs) is confirmed."
    )


def test_validate_reflect_accounting_accepts_coverage_ledger() -> None:
    report = """
## Coverage Ledger
- abc12345 -> cluster "triage-runtime"
- def67890 -> skip "duplicate"
""".strip()

    ok, cited, missing, duplicates = reflect_accounting_mod.validate_reflect_accounting(
        report=report,
        valid_ids={
            "review::runtime::abc12345",
            "review::runtime::def67890",
        },
    )

    assert ok is True
    assert cited == {
        "review::runtime::abc12345",
        "review::runtime::def67890",
    }
    assert missing == []
    assert duplicates == []


def test_engine_reflect_accounting_is_pure(capsys) -> None:
    report = '## Coverage Ledger\n- abc12345 -> cluster "triage-runtime"\n'
    valid_ids = {
        "review::runtime::abc12345",
        "review::runtime::def67890",
    }

    result = reflect_accounting_mod.validate_reflect_accounting(
        report=report,
        valid_ids=valid_ids,
    )

    assert capsys.readouterr().out == ""
    assert result == (
        False,
        {"review::runtime::abc12345"},
        ["review::runtime::def67890"],
        [],
    )


def test_app_reflect_accounting_reports_failure_diagnostics(capsys) -> None:
    report = '## Coverage Ledger\n- abc12345 -> cluster "triage-runtime"\n'
    valid_ids = {
        "review::runtime::abc12345",
        "review::runtime::def67890",
    }

    result = triage_rendering_mod.validate_and_report_reflect_accounting(
        report=report,
        valid_ids=valid_ids,
    )

    output = capsys.readouterr().out
    assert result == (
        False,
        {"review::runtime::abc12345"},
        ["review::runtime::def67890"],
        [],
    )
    for diagnostic in (
        "Reflect report must account for every open review issue exactly once.",
        "Missing: def67890",
        "Fix the reflect blueprint before running organize.",
        "Expected format — include a ## Coverage Ledger section:",
        '- <token> -> cluster "cluster-name"',
        '- <token> -> skip "reason"',
        "Use the exact required ledger token for each issue.",
    ):
        assert diagnostic in output


def test_reflect_short_ids_keep_exact_case_buckets() -> None:
    valid_ids = {
        "review::runtime::ABC12345",
        "review::runtime::abc12345",
    }

    assert reflect_accounting_mod.required_reflect_issue_tokens(valid_ids) == [
        "ABC12345",
        "abc12345",
    ]
    for token, issue_id in (
        ("ABC12345", "review::runtime::ABC12345"),
        ("abc12345", "review::runtime::abc12345"),
    ):
        parsed = reflect_accounting_mod.parse_reflect_dispositions(
            f'## Coverage Ledger\n- {token} -> cluster "triage-runtime"\n',
            valid_ids,
        )
        assert [entry.issue_id for entry in parsed] == [issue_id]


def test_observe_short_ids_normalize_case_collisions() -> None:
    valid_ids = {
        "review::runtime::ABC12345",
        "review::runtime::abc12345",
    }

    assert evidence_parsing_mod.resolve_short_hash_to_full_id("ABC12345", valid_ids) is None
    assert evidence_parsing_mod.resolve_short_hash_to_full_id("abc12345", valid_ids) is None
    assert evidence_parsing_mod.resolve_short_hash_to_full_id(
        "abc12345", {"review::runtime::ABC12345"}
    ) == "review::runtime::ABC12345"


def test_reflect_lowercase_hex_fallback_preserves_exact_case() -> None:
    issue_id = "review::runtime::ABC12345"
    report = '## Coverage Ledger\n- abc12345 -> cluster "triage-runtime"\n'

    assert reflect_accounting_mod.validate_reflect_accounting(
        report=report,
        valid_ids={issue_id},
    ) == (False, set(), [issue_id], [])


def test_reflect_decorated_exact_case_token_still_parses() -> None:
    upper_id = "review::runtime::issue:ABC12345"
    lower_id = "review::runtime::issue:abc12345"
    report = '## Coverage Ledger\n- issue:ABC12345 -> cluster "triage-runtime"\n'

    parsed = reflect_accounting_mod.parse_reflect_dispositions(
        report,
        {upper_id, lower_id},
    )

    assert [entry.issue_id for entry in parsed] == [upper_id]


def test_observe_three_id_case_collision_stays_ambiguous() -> None:
    valid_ids = {
        "review::runtime::ABC12345",
        "review::runtime::AbC12345",
        "review::runtime::abc12345",
    }

    assert evidence_parsing_mod.resolve_short_hash_to_full_id("abc12345", valid_ids) is None


def test_read_report_file_raises_command_error_for_missing_file() -> None:
    with pytest.raises(CommandError, match="--report-file not found"):
        triage_workflow_mod._read_report_file("missing-report.txt")


def test_run_staged_runner_raises_command_error_for_invalid_stage() -> None:
    args = argparse.Namespace(runner="codex", only_stages="observe,invalid")

    with pytest.raises(CommandError, match="Unknown stage"):
        triage_workflow_mod._run_staged_runner(
            args,
            services=object(),  # type: ignore[arg-type]
        )


def test_run_staged_runner_raises_command_error_for_unknown_runner() -> None:
    args = argparse.Namespace(runner="invalid", only_stages=None)

    with pytest.raises(CommandError, match="Unknown runner"):
        triage_workflow_mod._run_staged_runner(
            args,
            services=object(),  # type: ignore[arg-type]
        )


def test_reflect_accounting_module_is_file_backed() -> None:
    module_path = Path(reflect_accounting_mod.__file__)
    assert module_path.name == "reflect_accounting.py"
