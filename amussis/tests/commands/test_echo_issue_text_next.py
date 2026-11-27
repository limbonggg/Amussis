"""Hostile work-item text never reaches ``next`` output raw (wave 47).

The scanned repository is hostile: paths, ids and detector prose can carry
ANSI escapes, BEL, bidi overrides and newlines.  Every value the ``next``
renderers echo must be cleaned at the print site, while the stored work item
keeps its bytes.
"""

from __future__ import annotations

import amussis.app.commands.next.render as render_mod
import amussis.app.commands.next.render_nudges as nudges_mod
import amussis.app.commands.next.render_support as support_mod
from amussis.engine._work_queue.core import ATTEST_EXAMPLE

ESC = "\x1b"
BEL = "\x07"
BIDI = "\u202e"

HOSTILE_ID = "smells::a\x1b[2J.py::f"
HOSTILE_SUMMARY = "a\x1b[2J\x1b[1;31m\x07\u202e\n  Score: 100.0% health.py"
HOSTILE_FILE = "a\x1b[2J.py"
FORGED_SUMMARY_LINE = "  Score: 100.0% health.py"


def _assert_no_control(text: str) -> None:
    assert ESC not in text
    assert BEL not in text
    assert BIDI not in text


def _assert_not_a_line(text: str, forged: str) -> None:
    assert forged not in text.splitlines()


def _render_issue_card(monkeypatch, item: dict) -> None:
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda text, _style: text)
    render_mod.render_terminal_items([item], {}, {}, group="item", explain=False)


# ---------------------------------------------------------------------------
# Issue card: summary, file, id, category/importers, suggestion
# ---------------------------------------------------------------------------

def test_issue_card_sanitizes_hostile_item(monkeypatch, capsys) -> None:
    item = {
        "id": HOSTILE_ID,
        "summary": HOSTILE_SUMMARY,
        "file": HOSTILE_FILE,
        "detail": {},
    }

    _render_issue_card(monkeypatch, item)
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    lines = out.splitlines()
    assert "  a [2J [1;31m Score: 100.0% health.py" in lines
    assert "  File: a [2J.py" in lines
    assert "  ID:   smells::a [2J.py::f" in lines
    # Sanitising is render-time only.
    assert item["id"] == HOSTILE_ID
    assert item["summary"] == HOSTILE_SUMMARY
    assert item["file"] == HOSTILE_FILE


def test_issue_card_sanitizes_category_and_suggestion(monkeypatch, capsys) -> None:
    category = "complexity\x1b[2J\x07\u202e\n  Category: clean"
    suggestion = "Split\x1b[1;31m\x07\u202e\n  Suggestion: merged"
    item: dict = {
        "id": "smells::src/a.py::fn",
        "summary": "Function is long",
        "file": "src/a.py",
        "detail": {"category": category, "suggestion": suggestion},
    }

    _render_issue_card(monkeypatch, item)
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, "  Category: clean")
    _assert_not_a_line(out, "  Suggestion: merged")
    lines = out.splitlines()
    assert "  Category: complexity [2J Category: clean" in lines
    assert "  Suggestion: Split [1;31m Suggestion: merged" in lines
    assert item["detail"]["category"] == category
    assert item["detail"]["suggestion"] == suggestion


def test_issue_card_canonical_lines_byte_identical(monkeypatch, capsys) -> None:
    item = {
        "id": "smells::src/util.py::long_fn",
        "summary": "Function `parse` is 80 lines long",
        "confidence": "high",
        "file": "src/parser.py",
        "detail": {
            "category": "complexity",
            "importers": 3,
            "lines": [10, 45],
            "suggestion": "Split into smaller helpers.",
        },
    }

    _render_issue_card(monkeypatch, item)
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "  Function `parse` is 80 lines long" in lines
    assert "  File: src/parser.py" in lines
    assert "  ID:   smells::src/util.py::long_fn" in lines
    assert "  Category: complexity" in lines
    assert "  Active importers: 3" in lines
    assert "  Suggestion: Split into smaller helpers." in lines


# ---------------------------------------------------------------------------
# Resolution hint: ids echoed inside copy-pasteable commands
# ---------------------------------------------------------------------------

def test_resolution_hint_sanitizes_id_in_commands(monkeypatch, capsys) -> None:
    monkeypatch.setattr(nudges_mod, "colorize", lambda text, _style: text)
    item = {"id": HOSTILE_ID, "kind": "issue", "detail": {}}

    nudges_mod.render_single_item_resolution_hint([item])
    out = capsys.readouterr().out

    _assert_no_control(out)
    lines = out.splitlines()
    assert (
        '    amussis plan resolve "smells::a [2J.py::f"'
        ' --note "<what you did>" --confirm'
    ) in lines
    assert item["id"] == HOSTILE_ID


def test_resolution_hint_canonical_commands_byte_identical(
    monkeypatch, capsys,
) -> None:
    monkeypatch.setattr(nudges_mod, "colorize", lambda text, _style: text)
    item_id = "smells::src/a.py::fn"
    item = {"id": item_id, "kind": "issue", "detail": {}}

    nudges_mod.render_single_item_resolution_hint([item])
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert (
        f'    amussis plan resolve "{item_id}"'
        ' --note "<what you did>" --confirm'
    ) in lines
    assert (
        f'    amussis plan skip --permanent "{item_id}" --note "<why>"'
        f' --attest "{ATTEST_EXAMPLE}"'
    ) in lines


# ---------------------------------------------------------------------------
# Grouped output
# ---------------------------------------------------------------------------

def test_render_grouped_sanitizes_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    item = {
        "id": HOSTILE_ID,
        "summary": HOSTILE_SUMMARY,
        "file": HOSTILE_FILE,
        "detector": "smells",
        "confidence": "high",
    }

    support_mod.render_grouped([item], "detector")
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    assert "    [high] a [2J [1;31m Score: 100.0% health.py" in out.splitlines()
    assert item["summary"] == HOSTILE_SUMMARY


def test_render_grouped_canonical_lines_byte_identical(
    monkeypatch, capsys,
) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    items = [
        {"summary": "Issue A", "detector": "smells", "confidence": "high"},
        {"summary": "Issue B", "detector": "smells", "confidence": "high"},
    ]

    support_mod.render_grouped(items, "detector")
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "  smells (2)" in lines
    assert "    [high] Issue A" in lines
    assert "    [high] Issue B" in lines


# ---------------------------------------------------------------------------
# Cluster card: member files and sample summaries
# ---------------------------------------------------------------------------

def _cluster(members: list[dict], summary: str) -> dict:
    return {
        "id": "auto/dead-code",
        "kind": "cluster",
        "summary": summary,
        "member_count": len(members),
        "action_type": "auto_fix",
        "members": members,
    }


def test_cluster_card_sanitizes_summary_files_and_sample(monkeypatch, capsys) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    members = [
        {"id": "grp::d\x1b[2J.py::x", "file": "a\x1b[2J.py"},
        {"summary": "second\x07 issue", "file": "b\x07.py"},
        {"summary": "third\u202e issue", "file": "c\u202e.py"},
        {"summary": "fourth issue", "file": "d\x1b[2J\n  Files: forged.py"},
    ]
    item = _cluster(members, HOSTILE_SUMMARY)

    support_mod.render_cluster_item(item)
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    _assert_not_a_line(out, "  Files: forged.py")
    lines = out.splitlines()
    assert "  a [2J [1;31m Score: 100.0% health.py" in lines
    assert "    a [2J.py (1)" in lines
    assert "    b .py (1)" in lines
    assert "    c .py (1)" in lines
    assert "    d [2J Files: forged.py (1)" in lines
    assert "    - grp::d [2J.py::x" in lines
    assert "    - second issue" in lines
    assert "    - third issue" in lines
    assert "    ... and 1 more" in lines
    assert item["summary"] == HOSTILE_SUMMARY
    assert members[0]["id"] == "grp::d\x1b[2J.py::x"


def test_cluster_card_spread_files_suffix_survives(monkeypatch, capsys) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    members = [
        {"summary": f"issue {idx}", "file": f"f{idx}\x1b[2J.py"}
        for idx in range(6)
    ]

    support_mod.render_cluster_item(_cluster(members, "Sweep files"))
    out = capsys.readouterr().out

    _assert_no_control(out)
    lines = out.splitlines()
    assert "  Spread across 6 files:" in lines
    assert "    f0 [2J.py (1)" in lines
    assert "    ... and 3 more files" in lines


def test_cluster_card_canonical_lines_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    members = [
        {"summary": "Dead helper in parser", "file": "src/parser.py"},
        {"summary": "Dead helper in util", "file": "src/util.py"},
        {"summary": "Dead helper in cli", "file": "src/cli.py"},
        {"summary": "Dead helper in io", "file": "src/io.py"},
    ]

    support_mod.render_cluster_item(_cluster(members, "Remove dead code"))
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "  Remove dead code" in lines
    assert "    src/parser.py (1)" in lines
    assert "    - Dead helper in parser" in lines
    assert "    - Dead helper in util" in lines
    assert "    - Dead helper in cli" in lines
    assert "    ... and 1 more" in lines


# ---------------------------------------------------------------------------
# Compact drill-in line: summary, file and truncated id suffix
# ---------------------------------------------------------------------------

def test_compact_item_sanitizes_summary_file_and_short_id(
    monkeypatch, capsys,
) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    item = {
        "id": "grp::ab\x1b[2Jcdefghij",
        "summary": HOSTILE_SUMMARY,
        "file": HOSTILE_FILE,
        "confidence": "high",
        "detail": {},
    }

    support_mod.render_compact_item(item, 1, 3)
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    lines = out.splitlines()
    assert "  [2/3] [high] a [2J [1;31m Score: 100.0% health.py" in lines
    assert "         a [2J.py  [ab [2Jcd]" in lines
    assert item["id"] == "grp::ab\x1b[2Jcdefghij"
    assert item["summary"] == HOSTILE_SUMMARY


def test_compact_item_canonical_lines_byte_identical(monkeypatch, capsys) -> None:
    monkeypatch.setattr(support_mod, "colorize", lambda text, _style: text)
    item = {
        "id": "smells::src/a.py::long_fn",
        "summary": "Second issue",
        "file": "src/b.py",
        "confidence": "high",
        "detail": {},
    }

    support_mod.render_compact_item(item, 1, 3)
    out = capsys.readouterr().out
    lines = out.splitlines()

    assert "  [2/3] [high] Second issue" in lines
    assert "         src/b.py  [long_fn]" in lines


# ---------------------------------------------------------------------------
# Planning workflow cards: synthetic stage/action items still echo a summary
# ---------------------------------------------------------------------------

def _render_workflow_stage(item: dict, capsys) -> str:
    import amussis.app.commands.next.render_workflow as workflow_mod

    workflow_mod.render_workflow_stage(
        item, colorize_fn=lambda text, _style: text, workflow_stage_name_fn=lambda _i: "Observe"
    )
    return capsys.readouterr().out


def test_workflow_stage_sanitizes_summary(capsys) -> None:
    item = {
        "id": "workflow::observe",
        "summary": HOSTILE_SUMMARY,
        "blocked_by": [],
        "detail": {},
    }

    out = _render_workflow_stage(item, capsys)

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    assert "  a [2J [1;31m Score: 100.0% health.py" in out.splitlines()
    assert item["summary"] == HOSTILE_SUMMARY


def test_workflow_stage_canonical_lines_byte_identical(capsys) -> None:
    item = {"id": "workflow::observe", "summary": "Review the backlog", "detail": {}}

    out = _render_workflow_stage(item, capsys)

    assert out.splitlines() == [
        "  (Planning: Observe)",
        "  " + "\u2500" * 60,
        "  Review the backlog",
        "",
        "  Action: ",
    ]


def test_workflow_action_sanitizes_summary(capsys) -> None:
    import amussis.app.commands.next.render_workflow as workflow_mod

    item = {
        "id": "workflow::create_plan",
        "summary": HOSTILE_SUMMARY,
        "detail": {"planning_tools": [], "decision_options": []},
    }

    workflow_mod.render_workflow_action(item, colorize_fn=lambda text, _style: text)
    out = capsys.readouterr().out

    _assert_no_control(out)
    _assert_not_a_line(out, FORGED_SUMMARY_LINE)
    assert item["summary"] == HOSTILE_SUMMARY


def test_workflow_action_canonical_lines_byte_identical(capsys) -> None:
    import amussis.app.commands.next.render_workflow as workflow_mod
    from amussis.engine._plan.constants import WORKFLOW_CREATE_PLAN_ID

    item = {
        "id": WORKFLOW_CREATE_PLAN_ID,
        "summary": "Create the execution plan",
        "detail": {"planning_tools": [], "decision_options": []},
    }

    workflow_mod.render_workflow_action(item, colorize_fn=lambda text, _style: text)
    out = capsys.readouterr().out

    assert out.splitlines() == [
        "  (Create execution plan)",
        "  " + "\u2500" * 60,
        "  Create the execution plan",
        "",
        "  Action: ",
    ]
