"""Tests for next-command terminal render helpers using realistic data and capsys."""

from __future__ import annotations

import amussis.app.commands.next.render as render_mod
import amussis.app.commands.next.render_support as support_mod
from amussis.engine.plan_triage import (
    triage_manual_stage_command,
    triage_stage_prompt_command,
)


def _issue_item(
    *,
    id: str = "smells::src/util.py::long_fn",
    summary: str = "Function exceeds 50 lines",
    detector: str = "smells",
    confidence: str = "high",
    file: str = "src/util.py",
    detail: dict | None = None,
    primary_command: str = "",
    **extra,
) -> dict:
    base = {
        "id": id,
        "summary": summary,
        "detector": detector,
        "confidence": confidence,
        "file": file,
        "detail": detail or {},
        "primary_command": primary_command,
    }
    base.update(extra)
    return base


def _cluster_item(
    *,
    id: str = "auto/dead-code",
    summary: str = "Remove dead code across 5 files",
    member_count: int = 5,
    action_type: str = "auto_fix",
    members: list[dict] | None = None,
    primary_command: str = "amussis autofix dead_code --dry-run",
    **extra,
) -> dict:
    base = {
        "id": id,
        "kind": "cluster",
        "summary": summary,
        "member_count": member_count,
        "action_type": action_type,
        "members": members or [],
        "primary_command": primary_command,
    }
    base.update(extra)
    return base


def _workflow_stage_item(
    *,
    id: str = "triage::observe",
    summary: str = "Observe patterns in review work items",
    stage_name: str = "observe",
    is_blocked: bool = False,
    blocked_by: list[str] | None = None,
    primary_command: str = "amussis plan triage --stage-prompt observe",
    detail: dict | None = None,
    **extra,
) -> dict:
    base = {
        "id": id,
        "kind": "workflow_stage",
        "summary": summary,
        "stage_name": stage_name,
        "is_blocked": is_blocked,
        "blocked_by": blocked_by or [],
        "primary_command": primary_command,
        "detail": detail or {},
    }
    base.update(extra)
    return base


def _workflow_action_item(
    *,
    id: str = "workflow::create-plan",
    summary: str = "Create a living plan",
    primary_command: str = "amussis plan create",
    **extra,
) -> dict:
    base = {
        "id": id,
        "kind": "workflow_action",
        "summary": summary,
        "primary_command": primary_command,
    }
    base.update(extra)
    return base


def _subjective_item(
    *,
    id: str = "review::readability",
    summary: str = "Re-review readability dimension",
    kind: str = "subjective_dimension",
    confidence: str = "low",
    primary_command: str = "amussis review --prepare",
    detail: dict | None = None,
    **extra,
) -> dict:
    base = {
        "id": id,
        "kind": kind,
        "summary": summary,
        "confidence": confidence,
        "primary_command": primary_command,
        "detail": detail or {"dimension_name": "readability", "strict_score": 72.0},
    }
    base.update(extra)
    return base


def _strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences for easier assertions."""
    import re
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _normalized_lines(text: str) -> list[str]:
    return [line.strip() for line in _strip_ansi(text).splitlines() if line.strip()]


def _commands_in_output(text: str) -> list[str]:
    commands: list[str] = []
    for line in _normalized_lines(text):
        idx = line.find("amussis ")
        if idx >= 0:
            commands.append(line[idx:])
    return commands


def test_item_label_single_item_no_queue_pos() -> None:
    item: dict = {"summary": "x"}
    assert render_mod._item_label(item, 0, 1) == "  Next item"


def test_item_label_single_item_with_queue_pos() -> None:
    item: dict = {"summary": "x", "queue_position": 3}
    label = render_mod._item_label(item, 0, 1)
    assert "#3" in label
    assert "Next item" in label


def test_item_label_single_backlog_item_names_the_backlog() -> None:
    """``amussis backlog`` renders through the queue view but is not the queue."""
    item: dict = {"summary": "x", "queue_position": 1}

    label = render_mod._item_label(item, 0, 1, "backlog")

    assert "Backlog item" in label
    assert "Next item" not in label
    assert "in backlog" in label
    assert "in queue" not in label


def test_item_label_multiple_items_with_queue_pos() -> None:
    item: dict = {"summary": "x", "queue_position": 5}
    label = render_mod._item_label(item, 2, 4)
    assert "#5" in label


def test_item_label_multiple_items_no_queue_pos() -> None:
    item: dict = {"summary": "x"}
    label = render_mod._item_label(item, 1, 3)
    assert "[2/3]" in label


def test_render_single_issue_item_basic(monkeypatch, capsys) -> None:
    """A single issue item prints confidence, separator, summary, file, and ID."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(
        summary="Function `parse` is 80 lines long",
        file="src/parser.py",
        detail={"lines": [10, 45], "suggestion": "Split into smaller helpers."},
    )

    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Next item" in out
    assert "(high confidence)" in out
    assert "Function `parse` is 80 lines long" in out
    assert "File: src/parser.py" in out
    assert "Lines: 10, 45" in out
    assert "Suggestion: Split into smaller helpers." in out


def test_render_single_issue_detail_string(monkeypatch, capsys) -> None:
    """When detail is a plain string, it should be treated as a suggestion."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(detail="Just a string suggestion")
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Suggestion: Just a string suggestion" in out


def test_render_single_issue_with_plan_description(monkeypatch, capsys) -> None:
    """Plan description is shown when present."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(plan_description="Merge into shared helper")
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Merge into shared helper" in out


def test_render_single_issue_with_plan_cluster_and_steps(monkeypatch, capsys) -> None:
    """Plan cluster info and action steps shown for single-item render."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(
        plan_cluster={
            "name": "import-cleanup",
            "description": "Clean up imports",
            "total_items": 8,
            "action_steps": ["Remove unused imports", "Sort remaining"],
        },
    )
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Cluster: import-cleanup" in out
    assert "Clean up imports" in out
    assert "8 items" in out
    assert "1. Remove unused imports" in out
    assert "2. Sort remaining" in out


def test_render_single_issue_with_category_and_importers(monkeypatch, capsys) -> None:
    """Category and importers are shown when present in detail."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(detail={"category": "complexity", "importers": 3})
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Category: complexity" in out
    assert "Active importers: 3" in out


def test_render_auto_fix_type_label(monkeypatch, capsys) -> None:
    """An auto-fixable item shows the Type: Auto-fixable label."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(
        primary_command='amussis plan resolve "unused_import::a" --note "done" --confirm',
        detector="unused_import",
        action_type="auto_fix",
    )
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Type: Auto-fixable" in out


def test_render_auto_fix_batch_hint(monkeypatch, capsys) -> None:
    """When there are multiple similar auto-fixable issues, a batch hint is shown."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(
        primary_command="amussis autofix unused-imports --dry-run",
        detector="unused",
    )
    issues_scoped = {
        "unused::a.py::x": {"detector": "unused", "status": "open"},
        "unused::b.py::y": {"detector": "unused", "status": "open"},
        "unused::c.py::z": {"detector": "unused", "status": "open"},
    }
    render_mod.render_terminal_items(
        [item], {}, issues_scoped, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Auto-fixable: 3 similar issues" in out


def test_render_review_type_label(monkeypatch, capsys) -> None:
    """A review item shows the design review type label."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(detector="review", summary="Review naming")
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Design review" in out


def test_render_cluster_item_output(monkeypatch, capsys) -> None:
    """Cluster items print type label, member count, summary, sample, and commands."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    members = [
        {"id": "dead::a.py::f1", "file": "src/a.py"},
        {"id": "dead::b.py::f2", "file": "src/b.py"},
    ]
    item = _cluster_item(members=members, member_count=2)
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    commands = set(_commands_in_output(out))
    expected = support_mod.cluster_action_commands(item["id"])
    assert "Auto-fixable batch" in out
    assert "2 issues" in out
    assert "Remove dead code" in out
    assert "src/a.py" in out
    for command in expected.values():
        assert command in commands


def test_render_cluster_dependency_order_is_informational(monkeypatch, capsys) -> None:
    """Recorded dependency order does not advise blocking or a new schedule."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    item = _cluster_item(dependency_order=2)
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out

    assert "Dependency order: 2 (informational; queue order unchanged)" in out
    assert "complete before other clusters" not in out


def test_render_cluster_dependency_order_rejects_bool_and_float(monkeypatch, capsys) -> None:
    """A bool/float dependency_order is not an int order and must not render."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    for malformed in (True, 1.5):
        item = _cluster_item(dependency_order=malformed)
        render_mod.render_terminal_items(
            [item], {}, {}, group="item", explain=False,
        )
        out = capsys.readouterr().out
        assert "Dependency order:" not in out


def test_render_optional_cluster_shows_skip(monkeypatch, capsys) -> None:
    """Optional clusters show a Skip command."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    item = _cluster_item(cluster_optional=True)
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    commands = _commands_in_output(out)
    expected = support_mod.cluster_action_commands(item["id"])
    assert "optional" in out
    assert expected["skip"] in commands


def test_render_workflow_stage_unblocked(monkeypatch, capsys) -> None:
    """An unblocked workflow stage shows the stage name and action."""
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _workflow_stage_item(
        detail={
            "stage_prompt": "amussis plan triage --stage-prompt observe",
            "manual_fallback": 'amussis plan triage --stage observe --report "analysis of themes and root causes..."',
        },
    )
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    commands = _commands_in_output(out)
    stage_prompt = item["detail"]["stage_prompt"]
    manual_fallback = item["detail"]["manual_fallback"]
    assert "Planning: observe" in out
    assert item["primary_command"] in commands
    assert stage_prompt in commands
    assert manual_fallback in commands
    assert "[blocked]" not in out


def test_render_workflow_stage_blocked(monkeypatch, capsys) -> None:
    """A blocked workflow stage shows blocked-by info and next step hint."""
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _workflow_stage_item(
        id="triage::organize",
        stage_name="organize",
        is_blocked=True,
        blocked_by=["triage::observe"],
    )
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    commands = _commands_in_output(out)
    dep_name = "observe"
    expected_next = triage_stage_prompt_command(dep_name)
    expected_manual = triage_manual_stage_command(dep_name)
    assert "[blocked]" in out
    assert "Blocked by: observe" in out
    assert expected_next in commands
    assert expected_manual in commands


def test_render_workflow_stage_with_review_issues(monkeypatch, capsys) -> None:
    """A workflow stage with total_review_issues shows the count."""
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _workflow_stage_item(detail={"total_review_issues": 12})
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "12 review work items" in out


def test_render_workflow_action(monkeypatch, capsys) -> None:
    """Workflow action items print a simple card with summary and command."""
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _workflow_action_item()
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    commands = _commands_in_output(out)
    assert "Create execution plan" in out
    assert "Create a living plan" in out
    assert item["primary_command"] in commands


def test_render_subjective_dimension(monkeypatch, capsys) -> None:
    """Subjective dimension items show dimension name, score, and re-review note."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _subjective_item()
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Dimension: readability" in out
    assert "Score: 72.0%" in out
    assert "re-review scores what it finds" in out


def test_render_subjective_dimension_explain_mode(monkeypatch, capsys) -> None:
    """In explain mode, subjective items show policy explanation."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _subjective_item(explain={"policy": "subjective items are deprioritized"})
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=True,
    )
    out = capsys.readouterr().out
    assert "subjective items are deprioritized" in out


def test_render_explain_mode_shows_ranking_info(monkeypatch, capsys) -> None:
    """Explain mode shows confidence, count, and ID in the explain line."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(
        id="smells::src/a.py::fn",
        confidence="high",
        detail={"count": 5},
    )
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=True,
    )
    out = capsys.readouterr().out
    assert "explain:" in out
    assert "confidence=high" in out
    assert "count=5" in out
    assert "id=smells::src/a.py::fn" in out


def test_render_grouped_output(monkeypatch, capsys) -> None:
    """Group mode delegates to render_grouped and prints grouped output."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(
        support_mod, "group_queue_items",
        lambda items, group: {"smells": items},
    )

    items = [
        _issue_item(id="smells::a", summary="Issue A", confidence="high"),
        _issue_item(id="smells::b", summary="Issue B", confidence="low"),
    ]
    render_mod.render_terminal_items(
        items, {}, {}, group="detector", explain=False,
    )
    out = capsys.readouterr().out
    assert "smells (2)" in out
    assert "Issue A" in out
    assert "Issue B" in out


def test_cluster_drill_in_first_full_rest_compact(monkeypatch, capsys) -> None:
    """With a resolved cluster focus, first item is full, rest compact."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [
        _issue_item(id="smells::a.py::f1", summary="First issue", file="src/a.py"),
        _issue_item(id="smells::b.py::f2", summary="Second issue", file="src/b.py"),
        _issue_item(id="smells::c.py::f3", summary="Third issue", file="src/c.py"),
    ]
    plan = {
        "active_cluster": "import-cleanup",
        "clusters": {"import-cleanup": {"issue_ids": ["smells::a.py::f1", "smells::b.py::f2", "smells::c.py::f3"]}},
    }

    render_mod.render_terminal_items(
        items, {}, {}, group="item", explain=False, plan=plan,
        cluster_filter="import-cleanup",
    )
    out = capsys.readouterr().out

    assert "Cluster: import-cleanup" in out
    assert "(high confidence)" in out
    assert "File: src/a.py" in out
    assert "[2/3]" in out
    assert "[3/3]" in out
    assert "Second issue" in out
    assert "Third issue" in out


def test_stale_active_cluster_does_not_render_a_drill_header(monkeypatch, capsys) -> None:
    """A persisted ``active_cluster`` the plan no longer carries is not a focus.

    The drill header claimed ``Cluster: ghost (N of 0 remaining)`` for a
    cluster that does not exist — the same fabricated-claim class as the
    ``--cluster <typo>`` refusal at the command seam.
    """
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [_issue_item(id="smells::a.py::f1", summary="First issue", file="src/a.py")]
    plan = {
        "active_cluster": "ghost",
        "clusters": {"real": {"issue_ids": ["smells::a.py::f1"]}},
    }

    render_mod.render_terminal_items(
        items, {}, {}, group="item", explain=False, plan=plan,
    )
    out = capsys.readouterr().out
    assert "Cluster: ghost" not in out
    assert "0 remaining" not in out


def test_render_plan_note_shown(monkeypatch, capsys) -> None:
    """A plan_note on an item is printed."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(plan_note="Handle edge case first")
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Note: Handle edge case first" in out


def test_no_focus_resolved_does_not_read_plan_active_cluster(monkeypatch, capsys) -> None:
    """A ``--scope`` selection resolves to *no* cluster focus.

    The renderer used to fall back to the plan's persisted ``active_cluster``
    whenever ``cluster_filter`` was unset, so a scope that excluded the
    cluster rendered a fabricated drill header ("2 of 1 remaining") and a
    compact ``[2/2]`` one-liner for a non-member.
    """
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [
        _issue_item(id="smells::src/b.py::one", summary="First scoped", file="src/b.py"),
        _issue_item(id="smells::src/b.py::two", summary="Second scoped", file="src/b.py"),
    ]
    plan = {
        "active_cluster": "a",
        "clusters": {"a": {"issue_ids": ["smells::src/a.py::x"]}},
    }

    render_mod.render_terminal_items(
        items, {}, {}, group="item", explain=False, plan=plan, cluster_filter=None,
    )
    out = capsys.readouterr().out
    assert "Cluster: a" not in out
    assert "2 of 1 remaining" not in out
    assert "[2/2] [medium]" not in out


def test_explicit_cluster_focus_overrides_plan_active_cluster(monkeypatch, capsys) -> None:
    """``--cluster b`` must drill ``b`` even when the plan's focus is ``a``."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [
        _issue_item(id="smells::src/b.py::one", summary="First in b", file="src/b.py"),
        _issue_item(id="smells::src/b.py::two", summary="Second in b", file="src/b.py"),
    ]
    plan = {
        "active_cluster": "a",
        "clusters": {
            "a": {"issue_ids": ["smells::src/a.py::x"]},
            "b": {"issue_ids": ["smells::src/b.py::one", "smells::src/b.py::two"]},
        },
    }

    render_mod.render_terminal_items(
        items, {}, {}, group="item", explain=False, plan=plan, cluster_filter="b",
    )
    out = capsys.readouterr().out
    assert "Cluster: b" in out
    assert "Cluster: a" not in out
    assert "[2/2]" in out


def test_drill_header_denominator_counts_plan_items_in_view(monkeypatch, capsys) -> None:
    """Plan-level items share the drill view and must count in its denominator.

    ``filter_cluster_focus`` deliberately keeps ``workflow_stage`` and other
    plan-level items in a cluster drill even though they are not members.
    The header used ``len(issue_ids)`` as the denominator, so one member plus
    one workflow item rendered the impossible "2 of 1 remaining" — the same
    fabricated-count class as the ``--scope`` fallback, with the focus itself
    entirely correct.
    """
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [
        _issue_item(id="smells::src/a.py::one", summary="Member issue", file="src/a.py"),
        _workflow_stage_item(id="triage::observe"),
    ]
    plan = {
        "active_cluster": "a",
        "clusters": {"a": {"issue_ids": ["smells::src/a.py::one"]}},
    }

    render_mod.render_terminal_items(
        items, {}, {}, group="item", explain=False, plan=plan,
        cluster_filter="a", drill_total=2,
    )
    out = capsys.readouterr().out
    assert "2 of 1 remaining" not in out
    assert "2 of 2 remaining" in out


# --- behavioral hotspot explainability ------------------------------------


def test_render_hotspot_note_when_stamped(monkeypatch, capsys) -> None:
    """A >1.0 behavioral_hotspot stamp explains why the item ranks early."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(behavioral_hotspot=1.32)
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert (
        "Behavioral hotspot: frequently-changed file with several "
        "open findings (1.32x priority)" in out
    )


def test_render_no_hotspot_note_when_unstamped(monkeypatch, capsys) -> None:
    """No stamp (the common case) must render no hotspot line."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item()
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Behavioral hotspot" not in out


def test_render_no_hotspot_note_at_neutral_multiplier(monkeypatch, capsys) -> None:
    """A 1.0 stamp carries no boost, so no line may claim one."""
    monkeypatch.setattr(render_mod, "read_contained_code_snippet", lambda *a, **k: None)
    monkeypatch.setattr(render_mod, "colorize", lambda t, _s: t)

    item = _issue_item(behavioral_hotspot=1.0)
    render_mod.render_terminal_items(
        [item], {}, {}, group="item", explain=False,
    )
    out = capsys.readouterr().out
    assert "Behavioral hotspot" not in out


def test_serialize_item_carries_hotspot_only_when_boosted() -> None:
    """JSON output carries the stamp only when the boost actually applies."""
    from amussis.app.commands.next.output import serialize_item

    boosted = serialize_item(_issue_item(behavioral_hotspot=1.5))
    assert boosted["behavioral_hotspot"] == 1.5

    unboosted = serialize_item(_issue_item(behavioral_hotspot=1.0))
    assert "behavioral_hotspot" not in unboosted

    unstamped = serialize_item(_issue_item())
    assert "behavioral_hotspot" not in unstamped


def test_compact_drill_item_shows_hotspot_marker(monkeypatch, capsys) -> None:
    """Compact drill rows (idx>0) keep the boost visible inline."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    support_mod.render_compact_item(
        _issue_item(behavioral_hotspot=1.25), 1, 3
    )
    out = capsys.readouterr().out
    assert "[hotspot 1.25x]" in out

    support_mod.render_compact_item(_issue_item(), 1, 3)
    out = capsys.readouterr().out
    assert "[hotspot" not in out


def test_grouped_view_shows_hotspot_marker(monkeypatch, capsys) -> None:
    """Grouped terminal rows carry the marker; unstamped rows do not."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    items = [
        _issue_item(id="smells::a", behavioral_hotspot=1.4),
        _issue_item(id="smells::b"),
    ]
    support_mod.render_grouped(items, "detector")
    out = capsys.readouterr().out
    lines = [line for line in out.splitlines() if "Function exceeds" in line]
    assert len(lines) == 2
    assert "[hotspot 1.40x]" in lines[0]
    assert "[hotspot" not in lines[1]


def test_cluster_card_sample_shows_hotspot_marker(monkeypatch, capsys) -> None:
    """Cluster sample rows mark boosted members inline."""
    monkeypatch.setattr(support_mod, "colorize", lambda t, _s: t)

    member = _issue_item(
        summary="Hot member issue", behavioral_hotspot=1.3
    )
    support_mod.render_cluster_item(_cluster_item(members=[member]))
    out = capsys.readouterr().out
    assert "    - Hot member issue [hotspot 1.30x]" in out.splitlines()


def test_markdown_output_surfaces_hotspot_boost() -> None:
    """--format md rows suffix the boost; unstamped rows stay bare."""
    from amussis.app.commands.next.output import format_markdown_for_command

    boosted = format_markdown_for_command(
        [_issue_item(behavioral_hotspot=1.32)], command="next"
    )
    assert "(behavioral hotspot 1.32x priority)" in boosted

    plain = format_markdown_for_command([_issue_item()], command="next")
    assert "behavioral hotspot" not in plain

    neutral = format_markdown_for_command(
        [_issue_item(behavioral_hotspot=1.0)], command="next"
    )
    assert "behavioral hotspot" not in neutral


def test_serialize_cluster_member_carries_hotspot() -> None:
    """Cluster-member JSON carries the stamp only when boosted."""
    from amussis.app.commands.next.output import serialize_item

    cluster = {
        "id": "auto/dead-code",
        "kind": "cluster",
        "summary": "Remove dead code",
        "member_count": 2,
        "members": [
            _issue_item(id="m1", behavioral_hotspot=1.5),
            _issue_item(id="m2"),
        ],
    }
    serialized = serialize_item(cluster)
    members = serialized["members"]

    assert members[0]["behavioral_hotspot"] == 1.5
    assert "behavioral_hotspot" not in members[1]


def test_north_star_blocker_verb_agrees_with_count(capsys) -> None:
    """A single open blocker takes the singular verb; many take plural."""
    from amussis.app.commands.next import render_nudges as nudges_mod

    nudges_mod._render_north_star(
        strict_score=100.0, target_strict_score=100.0, blocking_open=1
    )
    singular = _strip_ansi(capsys.readouterr().out)
    assert singular.strip().endswith("1 open blocker remains")

    nudges_mod._render_north_star(
        strict_score=100.0, target_strict_score=100.0, blocking_open=3
    )
    plural = _strip_ansi(capsys.readouterr().out)
    assert plural.strip().endswith("3 open blockers remain")


def test_show_empty_queue_blocker_banner_matches_target_state(capsys) -> None:
    """The empty-queue blocker banner only claims an unmet target below target."""
    state = {
        "issues": {
            "security::src/a.py::token": {
                "id": "security::src/a.py::token",
                "status": "open",
                "detector": "security",
                "file": "src/a.py",
                "tier": 4,
                "confidence": "high",
                "summary": "Hard-coded credential",
                "detail": {},
            }
        }
    }
    support_mod.show_empty_queue(
        {"items": []}, 95.0, state=state, target_strict=90.0
    )
    met = _strip_ansi(capsys.readouterr().out)
    assert "meets target 90.0, but 1 open blocker remains" in met
    assert "before the target is met" not in met
    assert "Nothing to do!" not in met

    support_mod.show_empty_queue(
        {"items": []}, 80.0, state=state, target_strict=90.0
    )
    below = _strip_ansi(capsys.readouterr().out)
    assert "must be resolved before target 90.0 is met" in below
    assert "meets target" not in below
    assert "Nothing to do!" not in below

    support_mod.show_empty_queue(
        {"items": []}, None, state=state, target_strict=90.0
    )
    unknown = _strip_ansi(capsys.readouterr().out)
    assert "1 open blocker remains" in unknown
    assert "target" not in unknown
    assert "Nothing to do!" not in unknown

    support_mod.show_empty_queue({"items": []}, 95.0, state=state)
    no_target = _strip_ansi(capsys.readouterr().out)
    assert "1 open blocker remains" in no_target
    assert "target" not in no_target
    assert "Nothing to do!" not in no_target


def test_show_empty_queue_backlog_copy_does_not_claim_nothing_to_do(capsys) -> None:
    """An empty backlog names the backlog, not project-wide idleness."""
    support_mod.show_empty_queue({"items": []}, 91.0, command_name="backlog")
    backlog_out = _strip_ansi(capsys.readouterr().out)
    assert "No backlog items." in backlog_out
    assert "Strict score: 91/100" in backlog_out
    assert "Nothing to do!" not in backlog_out

    support_mod.show_empty_queue(
        {"items": []}, 91.0, scope="missing", command_name="backlog"
    )
    filtered_out = _strip_ansi(capsys.readouterr().out)
    assert "No items match scope 'missing'." in filtered_out
    assert "No backlog items." not in filtered_out

    support_mod.show_empty_queue(
        {"items": []},
        91.0,
        scope="missing",
        command_name="backlog",
        full_queue_total=2,
    )
    filtered_with_total = _strip_ansi(capsys.readouterr().out)
    assert "The full backlog still has 2 items" in filtered_with_total
    assert "amussis backlog" in filtered_with_total
    assert "amussis next" not in filtered_with_total

    support_mod.show_empty_queue({"items": []}, 91.0)
    next_out = _strip_ansi(capsys.readouterr().out)
    assert "Nothing to do!" in next_out
    assert "No backlog items." not in next_out
