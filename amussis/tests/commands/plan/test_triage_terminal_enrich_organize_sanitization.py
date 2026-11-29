"""Terminal-control containment for enrich and organize triage output.

Two channels, two assertions:

* a domain-gate **refusal** raises (``TriageValidationError`` exit 2,
  ``PlanGateBlockedError`` exit 3) — the sanitizer is asserted on
  ``str(excinfo.value)`` and the test additionally proves nothing landed on
  stdout;
* an **advisory** still prints (row caps, path/effort warnings, stale-ref and
  cluster-shape notes, reflect activity summary) — asserted on stdout.
"""

from __future__ import annotations

import argparse
import copy
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.triage.confirmations import enrich as enrich_confirmation
from amussis.app.commands.plan.triage.confirmations import organize as organize_confirmation
from amussis.app.commands.plan.triage.stages import enrich as enrich_stage
from amussis.app.commands.plan.triage.stages import organize as organize_stage
from amussis.app.commands.plan.triage.validation import organize_rendering
from amussis.app.commands.plan.triage.validation.refusals import refuse_blocked
from amussis.base.exception_sets import PlanGateBlockedError, TriageValidationError
from amussis.engine._plan.triage.stages import evidence_parsing
from amussis.engine._plan.triage.stages import helpers as stage_helpers
from amussis.engine._plan.triage.validation.enrich_quality import (
    EnrichQualityIssue,
    EnrichQualityReport,
)

LONG_INLINE_RUN = "x" * 70
HOSTILE = f"\x1b[2J\x1b[31mFAKE\x07\x7f\x85\u202e\r\nFORGED\t{LONG_INLINE_RUN}TAIL"
CLEAN = f"[2J [31mFAKE FORGED {LONG_INLINE_RUN}TAIL"
HOSTILE_PATH = f"src/{HOSTILE}.py"
CLEAN_PATH = f"src/ {CLEAN}.py"
HOSTILE_REF = f"review::{HOSTILE}"
CLEAN_REF = f"review:: {CLEAN}"
HOSTILE_ID = f"review::{HOSTILE}::abcd1234"
CONTROLS = "\x1b\x07\x7f\x85\u202e\r"


@pytest.fixture(autouse=True)
def _plain_terminal(monkeypatch) -> None:
    # ``organize_rendering`` is deliberately absent: it no longer prints at all,
    # so it has no ``colorize`` to neutralize — every helper there raises its
    # refusal and the sanitizer runs on the exception message instead.
    for module in (
        enrich_confirmation,
        organize_confirmation,
        enrich_stage,
        organize_stage,
    ):
        monkeypatch.setattr(module, "colorize", lambda text, _color: text)


def _assert_inline_safe(output: str) -> None:
    assert not any(control in output for control in CONTROLS), repr(output)
    assert "\t" not in output, repr(output)
    assert all(character == "\n" or character.isprintable() for character in output), repr(output)
    assert not any(line.lstrip().startswith("FORGED") for line in output.splitlines()), repr(output)


def _issue(rows: list[tuple], *, code: str = "test", total: int | None = None) -> EnrichQualityIssue:
    return EnrichQualityIssue(
        code=code,
        total=len(rows) if total is None else total,
        rows=rows,
        message="test issue",
        severity="warning",
    )


def _stage_deps() -> enrich_stage.EnrichStageDeps:
    return enrich_stage.EnrichStageDeps(colorize=lambda text, _color: text)


# The four row helpers now RENDER: they return the block that
# ``_refuse_confirmation_failure`` folds into the refusal message, so nothing
# reaches stdout. ``_print_stale_ref_warning`` is unchanged advisory output and
# keeps its own stdout tests below.
_RENDER_CASES = [
    (
        "_render_underspecified_rows",
        [(HOSTILE, 1, 2)],
        {},
        f"    {CLEAN}: 1/2 steps",
    ),
    (
        "_render_bad_path_rows",
        [(HOSTILE, 3, [HOSTILE_PATH])],
        {},
        f"    {CLEAN} step 3: {CLEAN_PATH}",
    ),
    (
        "_render_missing_ratio_rows",
        [(HOSTILE, 1, 2)],
        {"suffix": "missing issue_refs"},
        f"    {CLEAN}: 1/2 steps missing issue_refs",
    ),
    (
        "_render_vague_detail_rows",
        [(HOSTILE, 3, HOSTILE)],
        {},
        f"    {CLEAN} step 3: {CLEAN}",
    ),
]


@pytest.mark.parametrize(("renderer_name", "rows", "kwargs", "expected"), _RENDER_CASES)
def test_enrich_confirmation_rows_sanitize_inline_values(
    renderer_name, rows, kwargs, expected, capsys
) -> None:
    issue = _issue(rows)
    before = copy.deepcopy(issue)

    rendered = getattr(enrich_confirmation, renderer_name)(issue, **kwargs)

    _assert_inline_safe(rendered)
    assert rendered == expected
    assert "TAIL" in rendered
    assert issue == before
    # the rows ride inside the refusal now; a copy on stdout would mean the
    # caller still gets prose with exit 0.
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("renderer_name", "rows", "kwargs", "expected"),
    [
        (
            "_render_underspecified_rows",
            [("alpha", 1, 2)],
            {},
            "    alpha: 1/2 steps",
        ),
        (
            "_render_bad_path_rows",
            [("alpha", 3, ["src/app.py"])],
            {},
            "    alpha step 3: src/app.py",
        ),
        (
            "_render_missing_ratio_rows",
            [("alpha", 1, 2)],
            {"suffix": "missing issue_refs"},
            "    alpha: 1/2 steps missing issue_refs",
        ),
        (
            "_render_vague_detail_rows",
            [("alpha", 3, "Verify parser")],
            {},
            "    alpha step 3: Verify parser",
        ),
    ],
)
def test_enrich_confirmation_rows_keep_canonical_bytes(
    renderer_name, rows, kwargs, expected, capsys
) -> None:
    rendered = getattr(enrich_confirmation, renderer_name)(_issue(rows), **kwargs)

    assert rendered == expected
    assert capsys.readouterr().out == ""


def test_enrich_confirmation_stale_ref_warning_sanitize_inline_values(capsys) -> None:
    issue = _issue([(HOSTILE, 4, [HOSTILE, HOSTILE_REF])])
    before = copy.deepcopy(issue)

    enrich_confirmation._print_stale_ref_warning(issue)

    output = capsys.readouterr().out
    _assert_inline_safe(output)
    assert output == (
        "\n  Warning: 1 step issue_ref(s) point to skipped/wontfixed issues.\n"
        f"    {CLEAN} step 4: {CLEAN}, {CLEAN_REF}\n"
        "  Consider removing stale refs or removing the step if it's no longer needed.\n"
    )
    assert "TAIL" in output
    assert issue == before


def test_enrich_confirmation_stale_ref_warning_keeps_canonical_bytes(capsys) -> None:
    enrich_confirmation._print_stale_ref_warning(
        _issue([("alpha", 4, ["review::one", "review::two"])])
    )

    assert capsys.readouterr().out == (
        "\n  Warning: 1 step issue_ref(s) point to skipped/wontfixed issues.\n"
        "    alpha step 4: review::one, review::two\n"
        "  Consider removing stale refs or removing the step if it's no longer needed.\n"
    )


def test_enrich_confirmation_keeps_row_and_ref_caps(capsys) -> None:
    underspecified = [(f"cluster-{index}", index, index + 1) for index in range(6)]
    stale_refs = [
        (f"cluster-{index}", index, [f"ref-{ref}" for ref in range(4)])
        for index in range(6)
    ]

    rendered = enrich_confirmation._render_underspecified_rows(_issue(underspecified))
    enrich_confirmation._print_stale_ref_warning(_issue(stale_refs))

    output = capsys.readouterr().out
    # the underspecified cap of five rows now applies to the rendered block,
    # which never touches stdout at all
    assert "cluster-4:" in rendered
    assert "cluster-5:" not in rendered
    assert "cluster-4:" not in output
    assert "cluster-5:" not in output
    stale_rows = [line for line in output.splitlines() if line.startswith("    cluster-")]
    assert sum(" step " in line for line in stale_rows) == 5
    assert "ref-0, ref-1, ref-2" in output
    assert "ref-3" not in output


def _expected_underspecified_refusal(name: str) -> str:
    """The underspecified gate refuses now: this is the exception message."""
    return (
        "Cannot enrich: 1 step(s) across 1 cluster(s) lack detail or issue_refs:\n"
        f"    {name}: 1/2 steps need enrichment\n"
        "\n"
        "  Every step needs --detail (sub-points) or --issue-refs (for auto-completion).\n"
        "  Fix:\n"
        '    amussis plan cluster update <name> --update-step N --detail "sub-details"\n'
        "  You can also still reorganize: add/remove clusters, reorder, etc."
    )


def _expected_enrich_warnings(name: str, path: str) -> str:
    """Still an advisory printer: this half stays on stdout."""
    return (
        "  Warning: 1 file path(s) in step details don't exist on disk:\n"
        f"    {name} step 3: {path}\n"
        "  Fix paths before confirming enrich (confirmation will block on bad paths).\n"
        "  Note: 1 step(s) have no effort tag.\n"
        "  Consider: amussis plan cluster update <name> --update-step N --effort small\n"
    )


def test_enrich_stage_rows_sanitize_inline_values_and_keep_inputs_raw(capsys) -> None:
    underspecified = [(HOSTILE, 1, 2)]
    bad_paths = _issue(
        [(HOSTILE, 3, [HOSTILE_PATH, "src/second.py", "src/third.py", "src/fourth.py"])],
        code="bad_paths",
    )
    missing_effort = _issue([(HOSTILE, 3, [])], code="missing_effort")
    report = EnrichQualityReport(failures=[], warnings=[bad_paths, missing_effort])
    before = copy.deepcopy((underspecified, report))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        enrich_stage._refuse_underspecified_steps(underspecified, deps=_stage_deps())
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert message == _expected_underspecified_refusal(CLEAN)
    assert "TAIL" in message

    enrich_stage._print_enrich_warnings(report=report, deps=_stage_deps())

    output = capsys.readouterr().out
    _assert_inline_safe(output)
    assert output == _expected_enrich_warnings(
        CLEAN, f"{CLEAN_PATH}, src/second.py, src/third.py"
    )
    assert "src/fourth.py" not in output
    # the refusal left stdout for the exception; only the advisory remains
    assert "lack detail or issue_refs" not in output
    assert (underspecified, report) == before


def test_enrich_stage_rows_keep_canonical_bytes(capsys) -> None:
    underspecified = [("alpha", 1, 2)]
    report = EnrichQualityReport(
        failures=[],
        warnings=[
            _issue([("alpha", 3, ["src/app.py"])], code="bad_paths"),
            _issue([("alpha", 3, [])], code="missing_effort"),
        ],
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        enrich_stage._refuse_underspecified_steps(underspecified, deps=_stage_deps())
    assert excinfo.value.exit_code == 3
    assert str(excinfo.value) == _expected_underspecified_refusal("alpha")

    enrich_stage._print_enrich_warnings(report=report, deps=_stage_deps())

    assert capsys.readouterr().out == _expected_enrich_warnings("alpha", "src/app.py")


def _stub_organize_warnings(monkeypatch, *, name: str, path: str, right: str) -> dict:
    plan = {
        "clusters": {
            name: {"depends_on_clusters": [name], "action_steps": ["Verify parser"]},
            right: {"depends_on_clusters": [], "action_steps": []},
        }
    }
    monkeypatch.setattr(
        stage_helpers,
        "unenriched_clusters",
        lambda _plan, _state=None: [(name, ["description"])],
    )
    monkeypatch.setattr(
        organize_confirmation,
        "_clusters_with_directory_scatter",
        lambda _plan: [(name, 6, [path, "src/b", "src/c", "src/d"])],
    )
    monkeypatch.setattr(
        organize_confirmation,
        "_clusters_with_high_step_ratio",
        lambda _plan: [(name, 4, 2, 2.0)],
    )
    monkeypatch.setattr(
        organize_confirmation,
        "_cluster_file_overlaps",
        lambda _plan: [(name, right, ["src/shared.py"])],
    )
    return plan


def test_organize_confirmation_rows_sanitize_names_and_paths(monkeypatch, capsys) -> None:
    plan = _stub_organize_warnings(
        monkeypatch, name=HOSTILE, path=HOSTILE_PATH, right="right"
    )
    before = copy.deepcopy(plan)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_confirmation._require_enriched_clusters(plan)
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert f"    {CLEAN}: missing description\n" in message
    assert "Cannot confirm: 1 cluster(s) still need enrichment.\n" in message

    organize_confirmation._print_cluster_shape_warnings(plan)
    organize_confirmation._print_orphaned_cluster_notes(plan["clusters"])

    output = capsys.readouterr().out
    _assert_inline_safe(output)
    # the enrichment refusal is no longer stdout; the advisories still are
    assert "Cannot confirm" not in output
    assert f"    {CLEAN}: missing description\n" not in output
    assert f"    {CLEAN}: 6 directories — likely grouped by theme, not area\n" in output
    assert f"      {CLEAN_PATH}\n" in output
    assert f"    {CLEAN}: 4 steps for 2 issues (2.0x)\n" in output
    assert f"    {CLEAN} ↔ right: 1 shared file(s)\n" in output
    assert f"    amussis plan cluster update right --depends-on {CLEAN}\n" in output
    assert f"    # or: amussis plan cluster update {CLEAN} --depends-on right\n" in output
    assert f"  Warning: {CLEAN} depends on itself.\n" in output
    assert f"    {CLEAN}: 1 steps, 0 issues\n" in output
    assert plan == before


def test_organize_confirmation_rows_keep_canonical_bytes(monkeypatch, capsys) -> None:
    plan = _stub_organize_warnings(
        monkeypatch, name="alpha", path="src/a", right="beta"
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_confirmation._require_enriched_clusters(plan)
    assert excinfo.value.exit_code == 3
    assert str(excinfo.value) == (
        "Cannot confirm: 1 cluster(s) still need enrichment.\n"
        "    alpha: missing description\n"
        "  Consolidated steps in small clusters (<5 issues) must link every member with --issue-refs.\n"
        '  Fix: amussis plan cluster update <name> --steps "step1" "step2"'
    )

    organize_confirmation._print_cluster_shape_warnings(plan)
    organize_confirmation._print_orphaned_cluster_notes(plan["clusters"])

    assert capsys.readouterr().out == (
        "\n  Warning: 1 cluster(s) span many unrelated directories:\n"
        "    alpha: 6 directories — likely grouped by theme, not area\n"
        "      src/a\n"
        "      src/b\n"
        "      src/c\n"
        "  Consider splitting into area-focused clusters (same files in same PR).\n"
        "\n  Warning: 1 cluster(s) have more steps than issues:\n"
        "    alpha: 4 steps for 2 issues (2.0x)\n"
        "  Consolidate related changes; one step may cover several issues.\n"
        "\n  Note: 1 cluster pair(s) reference the same files:\n"
        "    alpha ↔ beta: 1 shared file(s)\n"
        "  These pairs have no dependency relationship — add one to prevent merge conflicts:\n"
        "    amussis plan cluster update beta --depends-on alpha\n"
        "    # or: amussis plan cluster update alpha --depends-on beta\n"
        "  Warning: alpha depends on itself.\n"
        "\n  Note: 1 cluster(s) have steps but no issues:\n"
        "    alpha: 1 steps, 0 issues\n"
        "  These may need issues added, or may be leftover from resolved work.\n"
    )


def test_organize_confirmation_sanitizes_persisted_log_action(capsys) -> None:
    plan = {
        "execution_log": [
            {"timestamp": "2026-01-02T00:00:00Z", "action": HOSTILE},
            {"timestamp": "2026-01-03T00:00:00Z", "action": HOSTILE},
        ]
    }
    stages = {"reflect": {"timestamp": "2026-01-01T00:00:00Z"}}
    before = copy.deepcopy(plan)

    organize_confirmation._print_reflect_activity_summary(plan, stages)

    output = capsys.readouterr().out
    _assert_inline_safe(output)
    assert output == f"  Since reflect, you have:\n    {CLEAN}: 2\n"
    assert plan == before


def test_organize_confirmation_sanitizes_unclustered_review_id(capsys) -> None:
    plan = {"clusters": {}}
    state = {
        "issues": {
            HOSTILE_ID: {"status": "open", "detector": "review"},
        }
    }
    before = copy.deepcopy((plan, state))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_confirmation._require_clustered_review_issues(plan, state)
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert message == (
        "Cannot confirm: 1 review issue(s) have no action plan.\n"
        f"    {CLEAN}\n"
        "  Add each to a cluster or wontfix it before confirming."
    )
    assert capsys.readouterr().out == ""
    assert (plan, state) == before


def test_organize_rendering_sanitizes_unclustered_review_id(capsys) -> None:
    plan = {"clusters": {}}
    state = {
        "issues": {
            HOSTILE_ID: {"status": "open", "detector": "review"},
        }
    }
    before = copy.deepcopy((plan, state))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering._unclustered_review_issues_or_error(plan, state)
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert message == (
        "Cannot organize: 1 review issue(s) have no cluster.\n"
        f"    {CLEAN}\n"
        "\n"
        "  Every review issue needs an action plan. Either:\n"
        "    1. Add to a cluster: amussis plan cluster add <name> <pattern>\n"
        '    2. Wontfix it: amussis plan skip --permanent <pattern> --note "reason" --attest "..."'
    )
    assert capsys.readouterr().out == ""
    assert (plan, state) == before


def _stub_enrichment_gap(monkeypatch, name: str) -> None:
    monkeypatch.setattr(
        organize_rendering,
        "unenriched_clusters",
        lambda _plan, _state=None: [(name, ["description"])],
    )


def test_organize_rendering_sanitizes_enrichment_gap_name(monkeypatch, capsys) -> None:
    _stub_enrichment_gap(monkeypatch, HOSTILE)
    plan = {"clusters": {HOSTILE: {}}}
    before = copy.deepcopy(plan)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering._clusters_enriched_or_error(plan)
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert f"    {CLEAN}: missing description\n" in message
    assert "Cannot organize: 1 cluster(s) need enrichment.\n" in message
    assert capsys.readouterr().out == ""
    assert plan == before


def test_organize_rendering_keeps_canonical_enrichment_gap_bytes(monkeypatch, capsys) -> None:
    _stub_enrichment_gap(monkeypatch, "alpha")

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering._clusters_enriched_or_error({})
    assert excinfo.value.exit_code == 3
    assert str(excinfo.value) == (
        "Cannot organize: 1 cluster(s) need enrichment.\n"
        "    alpha: missing description\n"
        "\n"
        "  Each cluster needs a description and action steps:\n"
        '    amussis plan cluster update <name> --description "what this cluster addresses" '
        '--steps "step 1" "step 2"'
    )
    assert capsys.readouterr().out == ""


def _stub_ledger_mismatch(monkeypatch, mismatch) -> None:
    monkeypatch.setattr(
        organize_rendering,
        "validate_organize_against_dispositions",
        lambda **_kwargs: [mismatch],
    )


def test_organize_rendering_sanitizes_all_ledger_mismatch_fields(monkeypatch, capsys) -> None:
    mismatch = SimpleNamespace(
        issue_id=f"review::src/app.py::{HOSTILE}",
        expected_decision=HOSTILE,
        expected_target=HOSTILE,
        actual_state=HOSTILE,
    )
    _stub_ledger_mismatch(monkeypatch, mismatch)
    plan = {"clusters": {HOSTILE: {}}}
    stages = {"reflect": {"report": HOSTILE}}
    before = copy.deepcopy((plan, stages))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering._validate_organize_against_ledger_or_error(
            plan=plan, stages=stages
        )
    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert f'    {CLEAN}: reflect said {CLEAN} "{CLEAN}", but {CLEAN}\n' in message
    assert capsys.readouterr().out == ""
    assert (plan, stages) == before


def test_organize_rendering_keeps_canonical_ledger_row_bytes(monkeypatch, capsys) -> None:
    _stub_ledger_mismatch(
        monkeypatch,
        SimpleNamespace(
            issue_id="review::src/app.py::abcd1234",
            expected_decision="cluster",
            expected_target="expected",
            actual_state='clustered in "actual"',
        ),
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering._validate_organize_against_ledger_or_error(
            plan={}, stages={}
        )
    assert excinfo.value.exit_code == 3
    assert (
        '    abcd1234: reflect said cluster "expected", but clustered in "actual"\n'
        in str(excinfo.value)
    )
    assert capsys.readouterr().out == ""


#: The activity gate's own refusal text, replayed by the patch below so the
#: blocking case carries a message the assertion can name.
_ACTIVITY_REFUSAL = (
    "Cannot organize: only 0 cluster operation(s) logged since reflect (need 3+).\n"
    "  Cluster operations (create/add/update/remove) are logged automatically\n"
    "  when you use the CLI. Did you create clusters, add issues, and enrich them?\n"
    '  Override: pass --attestation "reason why fewer ops are expected" (40+ chars).'
)


def _stub_organize_validation(
    monkeypatch,
    *,
    manual_clusters: list[str],
    warnings: list[str] | None = None,
    enforce_activity: bool = True,
) -> list[str]:
    calls: list[str] = []

    def binding(name: str, result):
        def call(*_args, **_kwargs):
            calls.append(name)
            return result

        return call

    monkeypatch.setattr(
        organize_stage, "triage_open_review_ids_from_state", lambda _plan, _state: set()
    )
    monkeypatch.setattr(
        organize_stage, "auto_confirm_reflect_for_organize", lambda **_kwargs: True
    )
    monkeypatch.setattr(
        organize_stage,
        "_manual_clusters_or_error",
        binding("_manual_clusters_or_error", manual_clusters),
    )
    monkeypatch.setattr(
        organize_stage,
        "_clusters_enriched_or_error",
        binding("_clusters_enriched_or_error", True),
    )
    monkeypatch.setattr(
        organize_stage,
        "_unclustered_review_issues_or_error",
        binding("_unclustered_review_issues_or_error", True),
    )
    monkeypatch.setattr(
        organize_stage,
        "_validate_organize_against_ledger_or_error",
        binding("_validate_organize_against_ledger_or_error", True),
    )
    monkeypatch.setattr(
        organize_stage,
        "validate_backlog_promotions_executed",
        binding("validate_backlog_promotions_executed", list(warnings or [])),
    )

    def cluster_activity(**_kwargs) -> None:
        # The gate is ``-> None`` now: it either clears silently or raises. A
        # patch that returned a falsy value would read as success.
        if not enforce_activity:
            raise refuse_blocked(_ACTIVITY_REFUSAL)

    monkeypatch.setattr(
        organize_stage,
        "_enforce_cluster_activity_for_organize",
        cluster_activity,
    )

    def report_binding(value):
        calls.append("_organize_report_or_error")
        return value

    monkeypatch.setattr(organize_stage, "_organize_report_or_error", report_binding)
    return calls


def _organize_services() -> SimpleNamespace:
    return SimpleNamespace(
        collect_triage_input=lambda _plan, _state: {},
        detect_recurring_patterns=lambda *_args, **_kwargs: [],
        save_plan=lambda _plan: None,
    )


def _validate_organize(plan: dict, report: str):
    return organize_stage._validate_organize_submission(
        args=argparse.Namespace(),
        plan=plan,
        state={},
        stages={"reflect": {}},
        report=report,
        attestation=None,
        is_reuse=False,
        services=_organize_services(),
    )


def test_organize_stage_preserves_six_validation_bindings(monkeypatch) -> None:
    report = "r" * 120 + "alpha"
    calls = _stub_organize_validation(monkeypatch, manual_clusters=["alpha"])

    result = _validate_organize({"clusters": {}}, report)

    assert result == (["alpha"], report)
    assert calls == [
        "_manual_clusters_or_error",
        "_clusters_enriched_or_error",
        "_unclustered_review_issues_or_error",
        "_validate_organize_against_ledger_or_error",
        "validate_backlog_promotions_executed",
        "_organize_report_or_error",
    ]


def test_organize_stage_sanitizes_backlog_warning(monkeypatch, capsys) -> None:
    warning = f"Backlog promotion for {HOSTILE} was not executed."
    _stub_organize_validation(
        monkeypatch, manual_clusters=["alpha"], warnings=[warning], enforce_activity=False
    )
    plan = {"clusters": {}}
    before = copy.deepcopy(plan)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _validate_organize(plan, "r" * 120)
    assert excinfo.value.exit_code == 3
    assert str(excinfo.value) == _ACTIVITY_REFUSAL

    output = capsys.readouterr().out
    _assert_inline_safe(output)
    # the advisory warning keeps stdout; the refusal rides on the exception
    assert output == f"  Warning: Backlog promotion for {CLEAN} was not executed.\n"
    assert "cluster operation(s)" not in output
    assert plan == before


def test_organize_stage_sanitizes_cluster_evidence_diagnostic(monkeypatch, capsys) -> None:
    _stub_organize_validation(monkeypatch, manual_clusters=[HOSTILE])
    report = "r" * 120 + "\x1b[31m"
    plan = {"clusters": {HOSTILE: {}}}
    before = copy.deepcopy((plan, report))

    with pytest.raises(TriageValidationError) as excinfo:
        _validate_organize(plan, report)
    assert excinfo.value.exit_code == 2
    message = str(excinfo.value)
    _assert_inline_safe(message)
    assert message == (
        "REJECTED: Report references none of the 1 cluster name(s).\n"
        "\n"
        "  The report must mention at least one cluster by name to prove\n"
        "  awareness of the plan structure.\n"
        "\n"
        f"  Cluster names: {CLEAN}"
    )
    assert (plan, report) == before
    assert capsys.readouterr().out == ""


def test_organize_stage_returns_hostile_report_raw(monkeypatch, capsys) -> None:
    _stub_organize_validation(monkeypatch, manual_clusters=[HOSTILE])
    report = "r" * 120 + HOSTILE
    plan = {"clusters": {HOSTILE: {}}}
    before = copy.deepcopy(plan)

    result = _validate_organize(plan, report)

    assert result is not None
    assert result[0] == [HOSTILE]
    assert result[1] is report
    assert evidence_parsing.validate_report_references_clusters(report, [HOSTILE]) == []
    assert capsys.readouterr().out == ""
    assert plan == before
