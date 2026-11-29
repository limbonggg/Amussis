"""Terminal-control containment for plan-derived triage displays."""

from __future__ import annotations

import argparse
from copy import deepcopy
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.completion_flow as completion_mod
import amussis.app.commands.plan.triage.confirmations.strategize as strategize_mod
import amussis.app.commands.plan.triage.display.dashboard as dashboard_mod
import amussis.app.commands.plan.triage.display.layout as layout_mod
import amussis.app.commands.plan.triage.display.primitives as primitives_mod
import amussis.app.commands.plan.triage.display.progress as progress_mod
import amussis.app.commands.plan.triage.stages.reflect as reflect_mod
import amussis.app.commands.plan.triage.stages.rendering as rendering_mod
import amussis.engine._plan.triage.stages.evidence_parsing as evidence_mod
from amussis.base.exception_sets import TriageValidationError

_HOSTILE = "\x1b[2J\x1b[31mFAKE\x07\x7f\x85\u202e\r\nFORGED\tTAIL"
_CLEAN = "[2J [31mFAKE FORGED TAIL"
_CONTROLS = "\x1b\x07\x7f\x85\u202e\r"
_DIAGNOSTIC_HOSTILE = "\x1b[2J\x1b[31mFAKE\x07\x7f\x85\u202e\r"
_BLOCK_REPORT = "line1\x1b[2J\n\tline2\x07\r\nEND"
_ISSUE_ID = "review::src/app.py::abcd1234"


@pytest.fixture(autouse=True)
def _plain_terminal(monkeypatch) -> None:
    for module in (
        completion_mod,
        strategize_mod,
        dashboard_mod,
        layout_mod,
        primitives_mod,
        progress_mod,
        reflect_mod,
        rendering_mod,
    ):
        monkeypatch.setattr(module, "colorize", lambda text, _color: text)
    monkeypatch.setattr(dashboard_mod, "print_user_message", lambda *_args, **_kwargs: None)


def _cluster(description: str = "Fix parser", steps: list[str] | None = None) -> dict:
    return {
        "issue_ids": [_ISSUE_ID],
        "description": description,
        "action_steps": ["Add regression coverage"] if steps is None else steps,
    }


def _assert_inline_safe(out: str) -> None:
    assert not any(control in out for control in _CONTROLS)
    assert "\nFORGED" not in out
    assert not any(line.lstrip().startswith("FORGED") for line in out.splitlines())


def _assert_block_safe(out: str) -> None:
    assert not any(control in out for control in _CONTROLS)
    assert "\t" in out


@pytest.mark.parametrize(
    ("module", "separator", "tags"),
    [
        (dashboard_mod, " — ", "[desc, 1 steps]"),
        (progress_mod, " - ", "[manual, desc, 1 steps]"),
    ],
)
def test_active_cluster_rows_sanitize_name_and_description(
    module, separator: str, tags: str, capsys
) -> None:
    cluster = _cluster(_HOSTILE)
    stored = deepcopy(cluster)

    module._print_active_clusters({_HOSTILE: cluster})

    out = capsys.readouterr().out
    assert f"    {_CLEAN}: 1 items {tags}{separator}{_CLEAN}" in out.splitlines()
    _assert_inline_safe(out)
    assert cluster == stored


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        (
            dashboard_mod,
            "\n  Current clusters:\n"
            "    cluster-alpha: 1 items [desc, 1 steps] — Fix parser\n",
        ),
        (
            progress_mod,
            "\n  Current clusters:\n"
            "    cluster-alpha: 1 items [manual, desc, 1 steps] - Fix parser\n",
        ),
    ],
)
def test_active_cluster_rows_canonical_output_unchanged(module, expected: str, capsys) -> None:
    module._print_active_clusters({"cluster-alpha": _cluster()})

    assert capsys.readouterr().out == expected


def test_plan_summary_sanitizes_cluster_fields_before_caps(capsys) -> None:
    description = "d" * 55 + _HOSTILE
    clean_description = ("d" * 55 + " " + _CLEAN)[:60]
    plan = {
        "clusters": {_HOSTILE: _cluster(description)},
        "queue_order": [_ISSUE_ID],
    }
    state = {
        "work_items": {
            _ISSUE_ID: {
                "id": _ISSUE_ID,
                "status": "open",
                "work_item_kind": "review_defect",
                "summary": "Review naming_quality in src/app.py",
                "file": "src/app.py",
                "detector": "smells",
                "detail": {"dimension": "naming_quality"},
            }
        }
    }
    stored = deepcopy(plan)

    layout_mod.show_plan_summary(plan, state)

    out = capsys.readouterr().out
    assert f"    {_CLEAN}: 1 items, 1 steps — {clean_description}" in out.splitlines()
    assert (
        "    1. [smells] Review naming_quality in src/app.py "
        f"({_CLEAN})" in out.splitlines()
    )
    _assert_inline_safe(out)
    assert plan == stored


def test_plan_summary_canonical_output_unchanged(capsys) -> None:
    layout_mod.show_plan_summary(
        {"clusters": {"cluster-alpha": _cluster()}, "queue_order": [_ISSUE_ID]},
        {
            "work_items": {
                _ISSUE_ID: {
                    "id": _ISSUE_ID,
                    "status": "open",
                    "work_item_kind": "review_defect",
                    "summary": "Review naming_quality in src/app.py",
                    "file": "src/app.py",
                    "detector": "smells",
                    "detail": {"dimension": "naming_quality"},
                }
            }
        },
    )

    assert capsys.readouterr().out == (
        "\n  Clusters (1):\n"
        "    cluster-alpha: 1 items, 1 steps — Fix parser\n"
        "\n  Queue order (first 1 of 1):\n"
        "    1. [smells] Review naming_quality in src/app.py (cluster-alpha)\n"
        "\n  Coverage: 1/1 in clusters (100%)\n"
    )


def test_organize_result_sanitizes_cluster_row_and_report_block(capsys) -> None:
    plan = {"clusters": {_HOSTILE: _cluster(_HOSTILE)}}
    stored = deepcopy(plan)

    dashboard_mod.print_organize_result(
        manual_clusters=[_HOSTILE],
        plan=plan,
        report=_BLOCK_REPORT,
        is_reuse=False,
        cleared=[],
        stages={},
    )

    out = capsys.readouterr().out
    assert f"    {_CLEAN}: 1 issues, 1 steps — {_CLEAN}" in out.splitlines()
    assert "  │ line1 [2J\n" in out
    assert "  │ \tline2  \n" in out
    _assert_block_safe(out)
    assert plan == stored


def test_reflect_result_sanitizes_report_block_without_mutating_report(capsys) -> None:
    dashboard_mod.print_reflect_result(
        issue_count=1,
        recurring_dims=[],
        recurring={},
        report=_BLOCK_REPORT,
        is_reuse=False,
        cleared=[],
        stages={},
    )

    out = capsys.readouterr().out
    assert "  │ line1 [2J\n" in out
    assert "  │ \tline2  \n" in out
    _assert_block_safe(out)


def test_result_block_canonical_output_unchanged(capsys) -> None:
    dashboard_mod.print_reflect_result(
        issue_count=1,
        recurring_dims=[],
        recurring={},
        report="line one\n\tline two",
        is_reuse=False,
        cleared=[],
        stages={},
    )
    reflect_out = capsys.readouterr().out
    assert reflect_out.splitlines() == [
        "  Reflect stage recorded: 1 issues, 0 recurring dimension(s).",
        "  Now confirm your strategy.",
        "    amussis plan triage --confirm reflect",
        "",
        "  ┌─ Strategic briefing (share with user before organizing) ─┐",
        "  │ line one",
        "  │ \tline two",
        "  └" + "─" * 57 + "┘",
    ]

    dashboard_mod.print_organize_result(
        manual_clusters=["cluster-alpha"],
        plan={"clusters": {"cluster-alpha": _cluster()}},
        report="line one\n\tline two",
        is_reuse=False,
        cleared=[],
        stages={},
    )
    organize_out = capsys.readouterr().out
    assert organize_out.splitlines() == [
        "  Organize stage recorded: 1 enriched cluster(s).",
        "  Now confirm the plan.",
        "    amussis plan triage --confirm organize",
        "    cluster-alpha: 1 issues, 1 steps — Fix parser",
        "",
        "  ┌─ Prioritized organization (share with user) ────────────┐",
        "  │ line one",
        "  │ \tline two",
        "  └" + "─" * 57 + "┘",
    ]


def test_completed_clusters_sanitize_name_thesis_and_steps(capsys) -> None:
    completed = [
        {
            "name": _HOSTILE,
            "issue_ids": [_ISSUE_ID],
            "thesis": _HOSTILE,
            "action_steps": [_HOSTILE],
        }
    ]
    stored = deepcopy(completed)

    dashboard_mod._print_completed_clusters(completed)

    out = capsys.readouterr().out
    assert f"    {_CLEAN}: 1 issues" in out.splitlines()
    assert f"      {_CLEAN}" in out.splitlines()
    assert f"      - {_CLEAN}" in out.splitlines()
    _assert_inline_safe(out)
    assert completed == stored


def test_completed_cluster_caps_unchanged(capsys) -> None:
    completed = [
        {
            "name": f"cluster-{index}",
            "issue_ids": [_ISSUE_ID],
            "action_steps": ["step-0", "step-1", "step-2", "step-3"],
        }
        for index in range(11)
    ]

    dashboard_mod._print_completed_clusters(completed)

    out = capsys.readouterr().out
    assert "    cluster-9: 1 issues" in out
    assert "    cluster-10: 1 issues" not in out
    assert out.count("      - step-") == 30
    assert "      - step-3" not in out
    assert "    ... and 1 more" in out


def test_strategist_briefing_sanitizes_trends_and_focus_before_caps(capsys) -> None:
    meta = {
        "strategist_briefing": {
            "score_trend": _HOSTILE,
            "debt_trend": _HOSTILE,
            "focus_dimensions": [
                {"name": _HOSTILE},
                {"name": "naming_quality"},
                {"name": "structure"},
                {"name": "not_shown"},
            ],
        }
    }
    stored = deepcopy(meta)
    focus_line = ", ".join([_CLEAN, "naming_quality", "structure"])[:42]

    dashboard_mod._print_strategist_briefing(meta)

    out = capsys.readouterr().out
    assert f"  │ Score trend: {_CLEAN:<10} Debt trend: {_CLEAN:<10} │" in out.splitlines()
    assert f"  │ Focus: {focus_line:<42} │" in out.splitlines()
    assert "not_shown" not in out
    _assert_inline_safe(out)
    assert meta == stored


def test_strategist_briefing_canonical_output_unchanged(capsys) -> None:
    dashboard_mod._print_strategist_briefing(
        {
            "strategist_briefing": {
                "score_trend": "stable",
                "debt_trend": "improving",
                "focus_dimensions": [{"name": "naming_quality"}],
            }
        }
    )

    assert capsys.readouterr().out.splitlines() == [
        "",
        "  ╭─ Strategist Briefing ─────────────────────────────╮",
        "  │ Score trend: stable     Debt trend: improving  │",
        f"  │ Focus: {'naming_quality':<42} │",
        "  │ Rework warnings: 0  Anti-patterns: 0 │",
        "  ╰───────────────────────────────────────────────────╯",
    ]


def test_completion_summary_sanitizes_strategy(capsys) -> None:
    completion_mod._print_completion_summary(
        clusters={"cluster-alpha": _cluster()},
        organized=1,
        total=2,
        completion_mode="manual_triage",
        effective_strategy_summary=_HOSTILE,
    )

    out = capsys.readouterr().out
    assert f"  Strategy: {_CLEAN}" in out.splitlines()
    _assert_inline_safe(out)


def test_completion_summary_canonical_output_unchanged(capsys) -> None:
    completion_mod._print_completion_summary(
        clusters={"cluster-alpha": _cluster()},
        organized=1,
        total=2,
        completion_mode="manual_triage",
        effective_strategy_summary="Fix the parser first",
    )

    assert capsys.readouterr().out == (
        "  Triage complete: 1/2 issues in 1 cluster(s).\n"
        "  Strategy: Fix the parser first\n"
        "  Run `amussis next` to start implementation.\n"
    )


def test_prior_stage_reports_sanitize_blocks_before_line_caps(capsys) -> None:
    controls = "\x1b[2J\x07\x7f\x85\u202e\r"
    stages = {
        stage: {
            "report": "\n".join(f"{stage}-{index}\t{controls}" for index in range(9))
        }
        for stage in ("strategize", "observe", "reflect")
    }
    stored = deepcopy(stages)

    layout_mod.print_prior_stage_reports(stages)

    out = capsys.readouterr().out
    for stage, cap in (("strategize", 6), ("observe", 8), ("reflect", 8)):
        assert sum(line.startswith(f"    {stage}-") for line in out.splitlines()) == cap
    assert out.count("    ...") == 3
    _assert_block_safe(out)
    assert stages == stored


def test_prior_stage_reports_canonical_output_unchanged(capsys) -> None:
    layout_mod.print_prior_stage_reports(
        {
            "strategize": {"report": "strategy"},
            "observe": {"report": "observe\n\tdetail"},
            "reflect": {"report": "reflect"},
        }
    )

    assert capsys.readouterr().out == (
        "\n  Strategist briefing:\n"
        "    strategy\n"
        "\n  Your observe analysis:\n"
        "    observe\n"
        "    \tdetail\n"
        "\n  Your reflect strategy:\n"
        "    reflect\n"
    )


def test_in_progress_guidance_sanitizes_gap_name(capsys) -> None:
    plan = {"clusters": {_HOSTILE: _cluster("", [])}}
    stored = deepcopy(plan)
    snapshot = SimpleNamespace(
        progress=SimpleNamespace(current_stage="organize", blocked_reason=None, next_command=None)
    )

    layout_mod._print_in_progress_guidance(
        {"reflect": {}}, {}, plan, snapshot=snapshot
    )

    out = capsys.readouterr().out
    assert f"    {_CLEAN}: missing description, action_steps" in out.splitlines()
    _assert_inline_safe(out)
    assert plan == stored


def test_stage_progress_sanitizes_gap_name(capsys) -> None:
    plan = {"clusters": {_HOSTILE: _cluster("", [])}}
    stored = deepcopy(plan)

    primitives_mod.print_stage_progress({"observe": {}, "reflect": {}}, plan)

    out = capsys.readouterr().out
    assert f"      {_CLEAN}: missing description, action_steps" in out.splitlines()
    _assert_inline_safe(out)
    assert plan == stored


def test_stage_completion_summary_sanitizes_cluster_name(capsys) -> None:
    plan = {"clusters": {_HOSTILE: _cluster()}}
    stored = deepcopy(plan)

    rendering_mod._print_complete_summary(plan, {"organize": {}})

    out = capsys.readouterr().out
    assert f"      {_CLEAN}: 1 steps" in out.splitlines()
    _assert_inline_safe(out)
    assert plan == stored


def test_stage_completion_summary_sanitizes_counters_only_in_output(capsys) -> None:
    plan = {"clusters": {"cluster-alpha": _cluster()}}
    stages = {
        "observe": {"issue_count": _HOSTILE},
        "organize": {},
        "enrich": {"shallow_count": _HOSTILE},
    }
    stored = deepcopy(stages)

    rendering_mod._print_complete_summary(plan, stages)

    out = capsys.readouterr().out
    assert f"    Observe: {_CLEAN} issues analysed" in out.splitlines()
    assert f"    Enrich: {_CLEAN} step(s) still without detail" in out.splitlines()
    _assert_inline_safe(out)
    assert stages == stored


def test_stage_completion_summary_canonical_output_unchanged(capsys) -> None:
    rendering_mod._print_complete_summary(
        {"clusters": {"cluster-alpha": _cluster()}},
        {"observe": {"issue_count": 5}, "organize": {}, "enrich": {"shallow_count": 0}},
    )

    assert capsys.readouterr().out == (
        "  Triage summary:\n"
        "    Observe: 5 issues analysed\n"
        "    Organize: 1 enriched cluster(s)\n"
        "      cluster-alpha: 1 steps\n"
        "    Enrich: all steps detailed\n"
    )


def test_strategize_confirmation_sanitizes_display_but_keeps_validation_raw(
    monkeypatch, capsys
) -> None:
    captured = {}

    def _stop_after_display(**kwargs) -> bool:
        captured.update(kwargs)
        return False

    monkeypatch.setattr(strategize_mod, "finalize_stage_confirmation", _stop_after_display)
    plan = {
        "epic_triage_meta": {
            "strategist_briefing": {
                "score_trend": _HOSTILE,
                "debt_trend": _HOSTILE,
                "focus_dimensions": [{"name": _HOSTILE}],
            }
        }
    }
    stored = deepcopy(plan)

    strategize_mod.confirm_strategize(
        argparse.Namespace(),
        plan,
        {"strategize": {"confirmed_text": "auto-confirmed"}},
        None,
        services=SimpleNamespace(),
    )

    out = capsys.readouterr().out
    assert f"  Score trend: {_CLEAN}" in out.splitlines()
    assert f"  Debt trend: {_CLEAN}" in out.splitlines()
    assert f"  Focus dimensions: {_CLEAN}" in out.splitlines()
    _assert_inline_safe(out)
    assert captured["request"].validation_kwargs == {
        "dimensions": [_HOSTILE],
        "score_trend": _HOSTILE,
    }
    assert plan == stored


def _reflect_services(*, auto_clusters: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        collect_triage_input=lambda *_args: SimpleNamespace(
            review_issues={},
            resolved_issues={},
            auto_clusters=auto_clusters or {},
        ),
        detect_recurring_patterns=lambda *_args: {},
        save_plan=lambda _plan: None,
    )


def _stub_reflect_validation(
    monkeypatch,
    *,
    evidence_failures: list | None = None,
    backlog_warnings: list[str] | None = None,
) -> None:
    monkeypatch.setattr(reflect_mod, "auto_confirm_observe_if_attested", lambda **_kwargs: True)
    monkeypatch.setattr(reflect_mod, "validate_stage_report_length", lambda **_kwargs: True)
    monkeypatch.setattr(
        reflect_mod,
        "validate_and_report_reflect_accounting",
        lambda **_kwargs: (True, set(), [], []),
    )
    monkeypatch.setattr(
        evidence_mod,
        "validate_reflect_skip_evidence",
        lambda _report: evidence_failures or [],
    )
    monkeypatch.setattr(
        reflect_mod,
        "validate_backlog_decisions",
        lambda **_kwargs: (True, backlog_warnings or []),
    )
    monkeypatch.setattr(reflect_mod, "parse_reflect_dispositions", lambda *_args: [])
    monkeypatch.setattr(reflect_mod, "parse_backlog_decisions", lambda *_args: [])


@pytest.mark.parametrize(
    ("resolved", "new_open", "resolved_display", "new_open_display"),
    [(1, 2, "1", "2"), (_HOSTILE, _HOSTILE, _CLEAN, _CLEAN)],
    ids=["canonical-counters", "hostile-counters"],
)
def test_reflect_submission_sanitizes_rework_warning_and_counters(
    monkeypatch,
    capsys,
    resolved: object,
    new_open: object,
    resolved_display: str,
    new_open_display: str,
) -> None:
    _stub_reflect_validation(monkeypatch)
    plan = {
        "epic_triage_meta": {
            "strategist_briefing": {
                "rework_warnings": [
                    {"dimension": _HOSTILE, "resolved": resolved, "new_open": new_open}
                ]
            }
        }
    }
    stored = deepcopy(plan)

    result = reflect_mod._validate_reflect_submission(
        report="A sufficiently specific report",
        plan=plan,
        state={},
        stages={"observe": {}},
        attestation=None,
        services=_reflect_services(),
    )

    out = capsys.readouterr().out
    assert result is not None
    assert (
        f"    {_CLEAN}: {resolved_display} resolved, "
        f"{new_open_display} new open"
    ) in out.splitlines()
    _assert_inline_safe(out)
    assert plan == stored


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "first\n\n  detail\n    last",
            "REJECTED: first\n\n  detail\n    last",
        ),
        (
            f"first\n\n  detail {_DIAGNOSTIC_HOSTILE}\n    last",
            "REJECTED: first\n\n  detail  [2J [31mFAKE     \n    last",
        ),
    ],
    ids=["canonical-multiline", "hostile-controls"],
)
def test_reflect_submission_preserves_evidence_diagnostic_layout(
    monkeypatch, capsys, message: str, expected: str
) -> None:
    _stub_reflect_validation(
        monkeypatch,
        evidence_failures=[evidence_mod.EvidenceFailure("hostile", message)],
    )

    with pytest.raises(TriageValidationError) as excinfo:
        reflect_mod._validate_reflect_submission(
            report="A sufficiently specific report",
            plan={},
            state={},
            stages={"observe": {}},
            attestation=None,
            services=_reflect_services(),
        )

    assert excinfo.value.exit_code == 2
    refusal = str(excinfo.value)
    # Byte-exact canonical layout, minus the stdout print framing the refusal
    # no longer needs.
    assert refusal == expected
    assert not any(control in refusal for control in _CONTROLS)
    assert capsys.readouterr().out == ""


def test_reflect_submission_sanitizes_backlog_warning(monkeypatch, capsys) -> None:
    captured = {}

    def _validate_backlog(**kwargs):
        captured.update(kwargs)
        return True, [f"Cluster {_HOSTILE} needs a decision"]

    _stub_reflect_validation(monkeypatch)
    monkeypatch.setattr(reflect_mod, "validate_backlog_decisions", _validate_backlog)

    result = reflect_mod._validate_reflect_submission(
        report="A sufficiently specific report",
        plan={},
        state={},
        stages={"observe": {}},
        attestation=None,
        services=_reflect_services(auto_clusters={_HOSTILE: {}}),
    )

    out = capsys.readouterr().out
    assert result is not None
    assert f"  Warning: Cluster {_CLEAN} needs a decision" in out.splitlines()
    assert captured["auto_cluster_names"] == [_HOSTILE]
    _assert_inline_safe(out)


def test_reflect_report_stays_raw_in_persistence_and_safe_in_display(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(reflect_mod, "clear_protected_triage_artifacts", lambda _plan: None)
    monkeypatch.setattr(reflect_mod, "protected_review_issue_ids", lambda _plan: set())
    monkeypatch.setattr(reflect_mod, "cascade_clear_dispositions", lambda *_args: None)
    monkeypatch.setattr(reflect_mod, "cascade_clear_later_confirmations", lambda *_args: [])
    saved = []
    services = SimpleNamespace(
        save_plan=lambda plan: saved.append(deepcopy(plan)),
        append_log_entry=lambda *_args, **_kwargs: None,
    )

    reflect_stage, _ = reflect_mod._persist_reflect_stage(
        plan={},
        meta={"triage_stages": {}},
        stages={},
        report=_BLOCK_REPORT,
        issue_count=1,
        cited_ids=set(),
        missing_ids=[],
        duplicate_ids=[],
        recurring_dims=[],
        disposition_ledger=[],
        backlog_decisions=[],
        existing_stage=None,
        is_reuse=False,
        services=services,
    )

    assert reflect_stage["report"] == _BLOCK_REPORT
    assert saved[0]["epic_triage_meta"]["triage_stages"]["reflect"]["report"] == _BLOCK_REPORT

    dashboard_mod.print_reflect_result(
        issue_count=1,
        recurring_dims=[],
        recurring={},
        report=reflect_stage["report"],
        is_reuse=False,
        cleared=[],
        stages={},
    )
    out = capsys.readouterr().out
    assert "  │ line1 [2J\n" in out
    assert "  │ \tline2  \n" in out
    _assert_block_safe(out)
