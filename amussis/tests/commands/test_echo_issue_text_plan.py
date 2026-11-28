"""Work-item text rendered by ``plan`` queue, cluster and triage displays.

The scanned repository is hostile: ``summary``, ``file``, ``detail`` and issue
ids can carry ANSI escapes, BEL, bidi overrides or newlines. Every display
helper here must pass those values through ``safe_display`` at the print site,
clean before truncating, keep its caps/counters/gates, and leave the stored
work item byte-for-byte untouched.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.issue_id_display as issue_id_mod
import amussis.app.commands.plan.cluster.ops_display as cluster_display_mod
import amussis.app.commands.plan.queue_render as queue_render_mod
import amussis.app.commands.plan.triage.display.dashboard as dashboard_mod
import amussis.app.commands.plan.triage.display.layout as layout_mod
import amussis.app.commands.plan.triage.display.progress as progress_mod
import amussis.app.commands.plan.triage.stages.rendering as stage_rendering_mod
from amussis.base.output.terminal import safe_display

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and an
# embedded newline followed by a forged line: every class the sanitizer covers.
_HOSTILE = "\x1b[2J\x1b[31mFAKE\x07\u202e\nFORGED"
_CLEAN = safe_display(_HOSTILE, limit=0)
_HOSTILE_FID = "review::FAKE" + _HOSTILE
_HOSTILE_SHORT = safe_display(issue_id_mod.short_issue_id(_HOSTILE_FID), limit=0)

_CANONICAL_FID = "review::src/app.py::abcd1234"
_CANONICAL_SHORT = "abcd1234"
_CANONICAL_SUMMARY = "Review naming_quality in src/app.py"
_CANONICAL_FILE = "src/app.py"
_CANONICAL_DIM = "naming_quality"
_CANONICAL_SUGGESTION = "rename value"


def _identity(text: str, _color: str) -> str:
    """Colourless ``colorize`` so whole lines can be compared literally."""
    return text


def _assert_clean_line(line: str) -> None:
    """One rendered line carries no hostile character and no forged break."""
    assert "\x1b" not in line
    assert "\x07" not in line
    assert "\u202e" not in line
    assert "\n" not in line
    assert all(ch.isprintable() for ch in line)
    assert "FAKE" in line
    assert not line.lstrip().startswith("FORGED")


def _assert_forged_line_cannot_start(out: str) -> None:
    assert "\nFORGED" not in out
    assert not any(line.strip().startswith("FORGED") for line in out.splitlines())


def _canonical_issue() -> dict:
    return {
        "id": _CANONICAL_FID,
        "summary": _CANONICAL_SUMMARY,
        "file": _CANONICAL_FILE,
        "detector": "smells",
        "detail": {
            "dimension": _CANONICAL_DIM,
            "suggestion": _CANONICAL_SUGGESTION,
            "lines": [12, 34],
        },
    }


def _hostile_issue() -> dict:
    return {
        "id": _HOSTILE_FID,
        "summary": _HOSTILE,
        "file": _HOSTILE,
        "detector": "smells",
        "detail": {
            "dimension": _HOSTILE,
            "suggestion": _HOSTILE,
            "lines": [12, 34],
        },
    }


def _stored(issue: dict) -> dict:
    stored = dict(issue)
    if "detail" in issue:
        stored["detail"] = dict(issue["detail"])
    return stored


# ---------------------------------------------------------------------------
# plan queue: collapsed-cluster banner (name, summary, command)
# ---------------------------------------------------------------------------


def _banner_item(**overrides) -> dict:
    item = {
        "id": "cluster::alpha",
        "cluster_name": "alpha-cluster",
        "summary": _CANONICAL_SUMMARY,
        "primary_command": "amussis plan show alpha-cluster",
        "member_count": 3,
        "action_type": "manual_fix",
        "members": [],
    }
    item.update(overrides)
    return item


def test_cluster_banner_sanitizes_name_summary_and_command(monkeypatch, capsys) -> None:
    monkeypatch.setattr(queue_render_mod, "colorize", _identity)
    item = _banner_item(
        id=_HOSTILE_FID,
        cluster_name=_HOSTILE,
        summary=_HOSTILE,
        primary_command="Run " + _HOSTILE,
    )
    stored = _stored(item)

    queue_render_mod._render_cluster_banner(item, 1, set())

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"     Cluster: {_CLEAN}" in lines
    assert f"     {_CLEAN}" in lines
    assert f"     Run:      Run {_CLEAN}" in lines
    assert f"     Drill in: amussis plan queue --cluster {_CLEAN}" in lines
    for line in lines:
        if "FAKE" in line:
            _assert_clean_line(line)
    _assert_forged_line_cannot_start(out)
    assert item == stored
    assert item["summary"] == _HOSTILE


def test_cluster_banner_canonical_output_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(queue_render_mod, "colorize", _identity)
    item = _banner_item()

    queue_render_mod._render_cluster_banner(item, 1, set())

    out = capsys.readouterr().out
    bar = "  " + "\u2500" * 50
    expected = "\n".join(
        [
            bar,
            "  1. [auto] Grouped task \u2014 3 items",
            "     Cluster: alpha-cluster",
            f"     {_CANONICAL_SUMMARY}",
            "     Run:      amussis plan show alpha-cluster",
            "     Drill in: amussis plan queue --cluster alpha-cluster",
            bar,
        ]
    ) + "\n"
    assert out == expected


# ---------------------------------------------------------------------------
# plan cluster show: one cluster member (id, file, summary, suggestion)
# ---------------------------------------------------------------------------


def test_cluster_member_sanitizes_id_file_summary_and_suggestion(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cluster_display_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    cluster_display_mod._print_cluster_member(1, issue["id"], issue)

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == f"    1. {safe_display(_HOSTILE_FID, limit=0)}"
    assert lines[1] == f"       File: {safe_display(_HOSTILE + ' at lines: 12, 34', limit=0)}"
    assert lines[2] == f"       {_CLEAN}"
    assert lines[3] == f"       Suggestion: {_CLEAN}"
    for line in lines:
        _assert_clean_line(line)
    _assert_forged_line_cannot_start(out)
    assert issue == stored
    assert issue["detail"]["suggestion"] == _HOSTILE


def test_cluster_member_canonical_output_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cluster_display_mod, "colorize", _identity)

    cluster_display_mod._print_cluster_member(1, _CANONICAL_FID, _canonical_issue())

    assert capsys.readouterr().out == (
        f"    1. {_CANONICAL_FID}\n"
        f"       File: {_CANONICAL_FILE} at lines: 12, 34\n"
        f"       {_CANONICAL_SUMMARY}\n"
        f"       Suggestion: {_CANONICAL_SUGGESTION}\n"
    )


@pytest.mark.parametrize(
    ("lines", "file_line"),
    [
        (5, f"{_CANONICAL_FILE} at lines: 5"),
        (True, _CANONICAL_FILE),
        ({"bad": 1}, _CANONICAL_FILE),
    ],
)
def test_cluster_member_survives_malformed_lines(
    monkeypatch, capsys, lines, file_line
) -> None:
    """Plan cluster rendering reads ``lines`` as a list, never as a scalar/dict."""
    monkeypatch.setattr(cluster_display_mod, "colorize", _identity)
    issue = {
        "summary": _CANONICAL_SUMMARY,
        "file": _CANONICAL_FILE,
        "detail": {"lines": lines},
    }

    cluster_display_mod._print_cluster_member(1, _CANONICAL_FID, issue)

    out = capsys.readouterr().out
    assert f"    1. {_CANONICAL_FID}\n" in out
    assert f"       File: {file_line}\n" in out
    assert issue["detail"]["lines"] == lines


def test_cluster_member_filters_malformed_line_entries(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cluster_display_mod, "colorize", _identity)
    issue = {
        "summary": _CANONICAL_SUMMARY,
        "file": _CANONICAL_FILE,
        "detail": {"lines": [12, True, "34", 34]},
    }

    cluster_display_mod._print_cluster_member(1, _CANONICAL_FID, issue)

    out = capsys.readouterr().out
    assert f"       File: {_CANONICAL_FILE} at lines: 12, 34\n" in out
    assert issue["detail"]["lines"] == [12, True, "34", 34]


def test_cluster_member_suggestion_cleans_before_200_cap(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cluster_display_mod, "colorize", _identity)
    suggestion = "x" * 195 + _HOSTILE

    cluster_display_mod._print_cluster_member(
        1, _CANONICAL_FID, {"summary": "s", "detail": {"suggestion": suggestion}}
    )

    line = capsys.readouterr().out.splitlines()[-1]
    assert line == "       Suggestion: " + safe_display(suggestion, limit=0)[:200]
    assert "\x1b" not in line


# ---------------------------------------------------------------------------
# triage layout: dashboard header new-issue line (summary, dimension, id)
# ---------------------------------------------------------------------------


def _header_si(*, issue: dict, fid: str, new: set[str]) -> SimpleNamespace:
    return SimpleNamespace(
        review_issues={fid: issue},
        existing_clusters=[],
        new_since_last=new,
        resolved_since_last=set(),
    )


def test_dashboard_header_sanitizes_new_issue_line(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    monkeypatch.setattr(layout_mod, "print_stage_progress", lambda _stages, _plan: None)
    issue = _hostile_issue()
    stored = _stored(issue)
    si = _header_si(issue=issue, fid=_HOSTILE_FID, new={_HOSTILE_FID})

    layout_mod.print_dashboard_header(si, {}, {}, {})

    out = capsys.readouterr().out
    expected = f"    * [{_HOSTILE_SHORT}] {_CLEAN} ({_CLEAN})"
    assert expected in out.splitlines()
    _assert_clean_line(expected)
    assert "New since last triage: 1" in out
    _assert_forged_line_cannot_start(out)
    assert issue == stored
    assert issue["summary"] == _HOSTILE


def test_dashboard_header_canonical_line_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    monkeypatch.setattr(layout_mod, "print_stage_progress", lambda _stages, _plan: None)
    si = _header_si(issue=_canonical_issue(), fid=_CANONICAL_FID, new={_CANONICAL_FID})

    layout_mod.print_dashboard_header(si, {}, {}, {})

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"    * [{_CANONICAL_SHORT}] {_CANONICAL_SUMMARY} ({_CANONICAL_DIM})" in lines
    assert "New since last triage: 1" in out


def test_dashboard_header_no_new_issues_gate_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    monkeypatch.setattr(layout_mod, "print_stage_progress", lambda _stages, _plan: None)
    si = SimpleNamespace(
        review_issues={},
        existing_clusters=[],
        new_since_last=set(),
        resolved_since_last={"review::a::b"},
    )

    layout_mod.print_dashboard_header(si, {}, {}, {})

    out = capsys.readouterr().out
    assert "* [" not in out
    assert "Resolved since last triage: 1" in out


# ---------------------------------------------------------------------------
# triage layout: issues by dimension (dimension, summary, suggestion)
# ---------------------------------------------------------------------------


def test_issues_by_dimension_sanitizes_every_text_field(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    layout_mod.print_issues_by_dimension({_HOSTILE_FID: issue})

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"    {_CLEAN} (1):" in lines
    assert f"      [{_HOSTILE_SHORT}] {_CLEAN}" in lines
    assert f"        \u2192 {_CLEAN}" in lines
    for line in lines:
        if "FAKE" in line:
            _assert_clean_line(line)
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_issues_by_dimension_canonical_lines_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)

    layout_mod.print_issues_by_dimension({_CANONICAL_FID: _canonical_issue()})

    lines = capsys.readouterr().out.splitlines()
    assert f"    {_CANONICAL_DIM} (1):" in lines
    assert f"      [{_CANONICAL_SHORT}] {_CANONICAL_SUMMARY}" in lines
    assert f"        \u2192 {_CANONICAL_SUGGESTION}" in lines


def test_issues_by_dimension_suggestion_cleans_before_120_cap(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    suggestion = "y" * 115 + _HOSTILE
    issue = _canonical_issue()
    issue["detail"] = {**issue["detail"], "suggestion": suggestion}

    layout_mod.print_issues_by_dimension({_CANONICAL_FID: issue})

    suggestion_line = next(
        line for line in capsys.readouterr().out.splitlines() if "\u2192" in line
    )
    assert suggestion_line == "        \u2192 " + safe_display(suggestion, limit=0)[:120]
    assert "\x1b" not in suggestion_line


# ---------------------------------------------------------------------------
# triage layout: compact plan summary queue (summary, id fallback)
# ---------------------------------------------------------------------------


def test_show_plan_summary_sanitizes_queue_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    layout_mod.show_plan_summary(
        {"clusters": {}, "queue_order": [_HOSTILE_FID]},
        {"work_items": {_HOSTILE_FID: issue}},
    )

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"    1. [smells] {_CLEAN}" in lines
    _assert_clean_line(f"    1. [smells] {_CLEAN}")
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_show_plan_summary_canonical_line_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)

    layout_mod.show_plan_summary(
        {"clusters": {}, "queue_order": [_CANONICAL_FID]},
        {"work_items": {_CANONICAL_FID: _canonical_issue()}},
    )

    lines = capsys.readouterr().out.splitlines()
    assert f"    1. [smells] {_CANONICAL_SUMMARY}" in lines


def test_show_plan_summary_cleans_before_60_cap(monkeypatch, capsys) -> None:
    monkeypatch.setattr(layout_mod, "colorize", _identity)
    summary = "z" * 55 + _HOSTILE
    issue = _canonical_issue()
    issue["summary"] = summary

    layout_mod.show_plan_summary(
        {"clusters": {}, "queue_order": [_CANONICAL_FID]},
        {"work_items": {_CANONICAL_FID: issue}},
    )

    expected = "    1. [smells] " + safe_display(summary, limit=0)[:60]
    assert expected in capsys.readouterr().out.splitlines()
    assert "\x1b" not in expected


# ---------------------------------------------------------------------------
# triage dashboard: unclustered issue list
# ---------------------------------------------------------------------------


def test_dashboard_unclustered_sanitizes_id_dimension_and_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dashboard_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    dashboard_mod._print_unclustered_issues([_HOSTILE_FID], {_HOSTILE_FID: issue})

    out = capsys.readouterr().out
    expected = f"    [{_HOSTILE_SHORT}] [{_CLEAN}] {_CLEAN}"
    assert expected in out.splitlines()
    _assert_clean_line(expected)
    assert "issues not yet in a cluster" in out
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_dashboard_unclustered_canonical_line_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dashboard_mod, "colorize", _identity)

    dashboard_mod._print_unclustered_issues(
        [_CANONICAL_FID], {_CANONICAL_FID: _canonical_issue()}
    )

    lines = capsys.readouterr().out.splitlines()
    assert f"    [{_CANONICAL_SHORT}] [{_CANONICAL_DIM}] {_CANONICAL_SUMMARY}" in lines


def test_dashboard_unclustered_counter_and_ten_item_cap_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dashboard_mod, "colorize", _identity)
    fids = [f"review::src/file{i}.py::id{i:04d}" for i in range(11)]
    open_issues = {fid: _canonical_issue() for fid in fids}

    dashboard_mod._print_unclustered_issues(fids, open_issues)

    out = capsys.readouterr().out
    assert "  11 issues not yet in a cluster:" in out
    assert out.count(_CANONICAL_SUMMARY) == 10
    assert "    ... and 1 more" in out


# ---------------------------------------------------------------------------
# triage dashboard: resolved-issue deltas
# ---------------------------------------------------------------------------


def test_resolved_deltas_sanitizes_id_dimension_and_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dashboard_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    dashboard_mod._print_resolved_issue_deltas(
        {_HOSTILE_FID: {**issue, "status": "resolved"}}
    )

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert f"    [resolved] [{_CLEAN}] {_CLEAN}" in lines
    assert f"      {safe_display(_HOSTILE_FID, limit=0)}" in lines
    for line in lines:
        if "FAKE" in line:
            _assert_clean_line(line)
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_resolved_deltas_canonical_lines_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dashboard_mod, "colorize", _identity)

    dashboard_mod._print_resolved_issue_deltas(
        {_CANONICAL_FID: {**_canonical_issue(), "status": "resolved"}}
    )

    lines = capsys.readouterr().out.splitlines()
    assert f"    [resolved] [{_CANONICAL_DIM}] {_CANONICAL_SUMMARY}" in lines
    assert f"      {_CANONICAL_FID}" in lines


# ---------------------------------------------------------------------------
# triage progress: unclustered issue list
# ---------------------------------------------------------------------------


def test_progress_unclustered_sanitizes_id_dimension_and_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(progress_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)

    progress_mod._print_unclustered_issues(
        {"clusters": {}}, {_HOSTILE_FID: issue}, [_HOSTILE_FID]
    )

    out = capsys.readouterr().out
    expected = f"    [{_HOSTILE_SHORT}] [{_CLEAN}] {_CLEAN}"
    assert expected in out.splitlines()
    _assert_clean_line(expected)
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_progress_unclustered_canonical_line_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(progress_mod, "colorize", _identity)

    progress_mod._print_unclustered_issues(
        {"clusters": {}}, {_CANONICAL_FID: _canonical_issue()}, [_CANONICAL_FID]
    )

    lines = capsys.readouterr().out.splitlines()
    assert f"    [{_CANONICAL_SHORT}] [{_CANONICAL_DIM}] {_CANONICAL_SUMMARY}" in lines


def test_progress_unclustered_empty_gate_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(progress_mod, "colorize", _identity)

    progress_mod._print_unclustered_issues({"clusters": {}}, {}, [])

    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# triage stages: new issues since last triage
# ---------------------------------------------------------------------------


def test_stage_new_issues_sanitizes_id_and_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(stage_rendering_mod, "colorize", _identity)
    issue = _hostile_issue()
    stored = _stored(issue)
    si = SimpleNamespace(
        new_since_last={_HOSTILE_FID},
        review_issues={_HOSTILE_FID: issue},
    )

    stage_rendering_mod._print_new_issues_since_last(si)

    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "  1 new issue(s) since last triage:"
    assert lines[1] == f"    * [{_HOSTILE_SHORT}] {_CLEAN}"
    _assert_clean_line(lines[1])
    _assert_forged_line_cannot_start(out)
    assert issue == stored


def test_stage_new_issues_canonical_output_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(stage_rendering_mod, "colorize", _identity)
    si = SimpleNamespace(
        new_since_last={_CANONICAL_FID},
        review_issues={_CANONICAL_FID: _canonical_issue()},
    )

    stage_rendering_mod._print_new_issues_since_last(si)

    assert capsys.readouterr().out == (
        "  1 new issue(s) since last triage:\n"
        f"    * [{_CANONICAL_SHORT}] {_CANONICAL_SUMMARY}\n"
        "\n"
    )


# ---------------------------------------------------------------------------
# triage strategize stage: briefing focus names and strategic-issue summaries
# ---------------------------------------------------------------------------


def _strategize(tmp_path, monkeypatch, *, focus_name: str, issue_summary: str) -> dict:
    import argparse
    import json

    import amussis.app.commands.plan.triage.stages.strategize as strategize_mod
    from amussis.engine._plan.constants import TRIAGE_STAGE_IDS
    from amussis.engine._plan.persistence import load_plan, save_plan
    from amussis.engine._plan.schema import empty_plan

    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {}}
    plan_path = tmp_path / "plan.json"
    save_plan(plan, plan_path)
    state = {"scan_count": 1, "scan_history": [], "dimension_scores": {}, "work_items": {}}
    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(
            state=state, state_path=tmp_path / "state.json"
        ),
        load_plan=lambda: plan,
        save_plan=lambda _plan: None,
        append_log_entry=lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(strategize_mod, "load_progression", lambda: [])
    monkeypatch.setattr(
        strategize_mod,
        "append_progression_event",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        strategize_mod,
        "collect_strategist_input",
        lambda *_args, **_kwargs: SimpleNamespace(
            rework_loops=[SimpleNamespace(dimension=focus_name)],
            score_trajectory=SimpleNamespace(trend="stable"),
            debt_trajectory=SimpleNamespace(trend="stable"),
        ),
    )
    report = json.dumps(
        {
            "score_trend": "stable",
            "debt_trend": "stable",
            "executive_summary": "x" * 120,
            "observe_guidance": "y" * 60,
            "reflect_guidance": "z" * 60,
            "organize_guidance": "o" * 60,
            "sense_check_guidance": "s" * 60,
            "focus_dimensions": [{"name": focus_name}],
            "strategic_issues": [
                {
                    "identifier": "one",
                    "summary": issue_summary,
                    "priority": "high",
                    "recommendation": "r",
                    "dimensions_affected": ["naming_quality"],
                }
            ],
        }
    )
    strategize_mod.cmd_stage_strategize(
        argparse.Namespace(report=report), services=services
    )
    return load_plan(plan_path)


def test_strategize_sanitizes_focus_names_and_issue_summaries(
    tmp_path, monkeypatch, capsys
) -> None:
    persisted = _strategize(
        tmp_path, monkeypatch, focus_name=_HOSTILE, issue_summary=f"Plan {_HOSTILE}"
    )

    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "\x07" not in out
    assert "\u202e" not in out
    _assert_forged_line_cannot_start(out)
    focus_line = next(line for line in out.splitlines() if "Focus dimensions:" in line)
    _assert_clean_line(focus_line)
    assert _CLEAN in focus_line
    issue_line = next(line for line in out.splitlines() if "strategy::one" in line)
    _assert_clean_line(issue_line)
    assert f"Plan {_CLEAN}" in issue_line

    briefing = persisted["epic_triage_meta"]["strategist_briefing"]
    assert briefing["focus_dimensions"][0]["name"] == _HOSTILE


def test_strategize_canonical_lines_byte_identical(tmp_path, monkeypatch, capsys) -> None:
    _strategize(
        tmp_path, monkeypatch, focus_name="naming", issue_summary="Hydrate the port"
    )

    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "  Focus dimensions: naming" in lines
    assert "    strategy::one [high] — Hydrate the port" in lines
