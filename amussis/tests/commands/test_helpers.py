"""Tests for command helper modules: rendering, state, subjective."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    ScanRequiredError,
    TargetOutsideProjectError,
    UsageError,
)
from amussis.app.commands.helpers.rendering import (
    print_agent_plan,
    print_ranked_actions,
    print_replacement_groups,
)
from amussis.app.commands.helpers.state import (
    refuse_empty_target_args,
    require_issue_inventory,
    state_path,
)
from amussis.engine._state.recovery import (
    has_saved_plan_without_scan,
    recover_state_from_saved_plan,
)
from amussis.app.commands.helpers.subjective import print_subjective_followup

# ── rendering.py: print_agent_plan ────────────────────────────────────


def test_print_agent_plan_empty_steps(capsys):
    """Empty step list prints nothing."""
    print_agent_plan([])
    assert capsys.readouterr().out == ""


def test_print_agent_plan_numbered_steps(capsys):
    """Steps are printed numbered starting from 1."""
    print_agent_plan(["do alpha", "do beta"])
    out = capsys.readouterr().out
    assert "1. do alpha" in out
    assert "2. do beta" in out


def test_print_agent_plan_includes_header(capsys):
    """The header is printed before steps."""
    print_agent_plan(["step one"], header="  MY HEADER:")
    out = capsys.readouterr().out
    assert "MY HEADER:" in out


def test_print_agent_plan_next_command(capsys):
    """When next_command is supplied it appears in the output."""
    print_agent_plan(["step"], next_command="amussis next")
    out = capsys.readouterr().out
    assert "amussis next" in out


def test_print_agent_plan_no_next_command(capsys):
    """When next_command is omitted, 'Next command' line is absent."""
    print_agent_plan(["step"])
    out = capsys.readouterr().out
    assert "Next command" not in out


def test_print_agent_plan_living_plan_describes_plan_not_queue(capsys):
    """The living-plan block must not label the plan's ordering list "Queue:".

    ``status`` prints the live queue headline and this block on one screen, so
    a second "Queue:" line with a different number reads as a contradiction.
    The plan block states the plan's own size instead.
    """
    plan = {
        "queue_order": [f"issue-{i}" for i in range(25)],
        "skipped": {},
        "clusters": {
            f"c{k}": {"issue_ids": [f"issue-{k * 5 + j}" for j in range(5)]}
            for k in range(5)
        },
    }
    print_agent_plan([], plan=plan)
    out = capsys.readouterr().out
    assert "Queue:" not in out
    assert "Living plan active: 25 items ordered" in out


def test_print_agent_plan_living_plan_counts_skipped_in_order(capsys):
    """Ordered-but-skipped entries are reported as such, never as "planned"."""
    plan = {
        "queue_order": ["a", "b", "c"],
        "skipped": {"b": {"kind": "temporary"}, "c": {"kind": "permanent"}},
        "clusters": {},
    }
    print_agent_plan([], plan=plan)
    out = capsys.readouterr().out
    assert "Living plan active: 3 items ordered (1 planned · 2 skipped)" in out


def test_print_agent_plan_living_plan_singular(capsys):
    plan = {"queue_order": ["only"], "skipped": {}, "clusters": {}}
    print_agent_plan([], plan=plan)
    out = capsys.readouterr().out
    assert "Living plan active: 1 item ordered" in out


# ── rendering.py: print_replacement_groups ────────────────────────────


def test_print_replacement_groups_empty(capsys):
    """Empty groups dict prints nothing."""
    print_replacement_groups({}, title="Replacements")
    assert capsys.readouterr().out == ""


def test_print_replacement_groups_shows_title(capsys):
    """Non-empty groups prints the title."""
    groups = {"/a/b.py": [("old_name", "new_name")]}
    print_replacement_groups(groups, title="Renames:", rel_fn=lambda p: p)
    out = capsys.readouterr().out
    assert "Renames:" in out


def test_print_replacement_groups_shows_arrow(capsys):
    """Replacements show old → new."""
    groups = {"/a/b.py": [("foo", "bar")]}
    print_replacement_groups(groups, title="Changes:", rel_fn=lambda p: p)
    out = capsys.readouterr().out
    # The arrow character
    assert "foo" in out
    assert "bar" in out
    assert "\u2192" in out  # →


def test_print_replacement_groups_sorted_by_filepath(capsys):
    """Files appear in sorted order."""
    groups = {
        "/z/z.py": [("a", "b")],
        "/a/a.py": [("c", "d")],
    }
    print_replacement_groups(groups, title="T:", rel_fn=lambda p: p)
    out = capsys.readouterr().out
    pos_a = out.index("/a/a.py")
    pos_z = out.index("/z/z.py")
    assert pos_a < pos_z


# ── rendering.py: print_ranked_actions ────────────────────────────────


def test_print_ranked_actions_empty(capsys):
    """Empty actions list returns False."""
    assert print_ranked_actions([]) is False
    assert capsys.readouterr().out == ""


def test_print_ranked_actions_zero_count_excluded(capsys):
    """Actions with count=0 are excluded."""
    actions = [{"detector": "smells", "count": 0, "impact": 5.0}]
    assert print_ranked_actions(actions) is False


def test_print_ranked_actions_returns_true(capsys):
    """Non-empty actions return True and print output."""
    actions = [{"detector": "smells", "count": 3, "impact": 5.0, "command": "fix"}]
    assert print_ranked_actions(actions) is True
    out = capsys.readouterr().out
    assert "smells" in out
    assert "3 open" in out


def test_print_ranked_actions_sorted_by_impact(capsys):
    """Higher impact actions appear first."""
    actions = [
        {"detector": "low", "count": 1, "impact": 1.0, "priority": 1},
        {"detector": "high", "count": 1, "impact": 10.0, "priority": 2},
    ]
    print_ranked_actions(actions, limit=10)
    out = capsys.readouterr().out
    pos_high = out.index("high")
    pos_low = out.index("low")
    assert pos_high < pos_low


def test_print_ranked_actions_respects_limit(capsys):
    """Only 'limit' actions are shown."""
    actions = [
        {"detector": f"d{i}", "count": 1, "impact": float(10 - i)}
        for i in range(5)
    ]
    print_ranked_actions(actions, limit=2)
    out = capsys.readouterr().out
    assert "d0" in out
    assert "d1" in out
    assert "d2" not in out


def test_print_ranked_actions_tiebreak_by_count(capsys):
    """Same impact uses count as secondary sort (descending)."""
    actions = [
        {"detector": "few", "count": 1, "impact": 5.0, "priority": 1},
        {"detector": "many", "count": 10, "impact": 5.0, "priority": 2},
    ]
    print_ranked_actions(actions, limit=10)
    out = capsys.readouterr().out
    assert out.index("many") < out.index("few")


# ── state.py: state_path ─────────────────────────────────────────────


def test_state_path_from_explicit_state_arg():
    """Explicit --state argument is used directly.

    Two conjuncts, never one: the name has to be one this tool writes
    (``state.json`` or ``state-<lang>.json``) AND the path has to sit in a
    ``.amussis`` directory, because ``--state`` is a write door -- the file
    is repaired on load, moved aside when it does not parse, and overwritten
    in place by the next save.  A state-shaped name anywhere else is refused by
    :func:`test_state_path_refuses_a_state_shaped_name_outside_a_state_dir`,
    and a non-state name at all by
    :func:`test_state_path_refuses_a_non_state_file_outside_the_project`.
    """
    args = SimpleNamespace(state="/custom/.amussis/state.json", lang=None)
    result = state_path(args)
    assert result is not None
    # Compare as paths: the CLI accepts either separator spelling, and the
    # resolved Path renders with the platform's native separator.
    assert Path(result) == Path("/custom/.amussis/state.json")


def test_state_path_refuses_a_state_shaped_name_outside_a_state_dir(
    tmp_path, monkeypatch
):
    """A state-shaped name that is not in a ``.amussis`` directory is refused.

    This is the hole the name-only gate left.  ``--state /tmp/state.json`` (or
    ``~/state.json``) named a user file that happens to be spelled like ours,
    and the file was then loaded, repaired, and TRUNCATED IN PLACE by the next
    save -- the same loss the quarantine-rename ownership gate exists to
    prevent, reached one step earlier and without even a rename.  Addressing
    and ownership now ask the two same conjuncts, so the refusal is a usage
    error (exit ``2``) and the bytes stand.
    """
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.get_project_root", lambda: project
    )
    victim = tmp_path / "state.json"
    victim.write_text("[1, 2, 3]\n", encoding="utf-8")

    args = SimpleNamespace(state=str(victim), lang=None, command="status")
    with pytest.raises(TargetOutsideProjectError) as excinfo:
        state_path(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert excinfo.value.code == "usage"
    assert "--state" in excinfo.value.message
    assert victim.read_text(encoding="utf-8") == "[1, 2, 3]\n"
    assert {entry.name for entry in tmp_path.iterdir()} == {"project", "state.json"}


def test_state_path_refuses_a_non_state_file_outside_the_project(
    tmp_path, monkeypatch
):
    """A ``--state`` that names a user file is refused before it is opened.

    The old contract handed back any path, so ``status --state ~/notes.txt``
    renamed the notes out of existence on a parse failure.  Refusal is a usage
    error (exit ``2``), and the file is left exactly as it was -- no read, no
    rename, no sibling written beside it.  The state-shaped case is
    :func:`test_state_path_refuses_a_state_shaped_name_outside_a_state_dir`:
    the name is one conjunct, never the whole licence.
    """
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.get_project_root", lambda: project
    )
    victim = tmp_path / "notes.txt"
    victim.write_text("my important notes\n", encoding="utf-8")

    args = SimpleNamespace(state=str(victim), lang=None, command="status")
    with pytest.raises(TargetOutsideProjectError) as excinfo:
        state_path(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert excinfo.value.code == "usage"
    assert victim.read_text(encoding="utf-8") == "my important notes\n"
    assert {entry.name for entry in tmp_path.iterdir()} == {"project", "notes.txt"}


def test_state_path_accepts_another_projects_state_file_outside_the_root(
    tmp_path, monkeypatch
):
    """Another tree's own state file is a legal ``--state`` outside this root.

    ``cli.py`` re-anchors the project to a state file's ``.amussis`` parent,
    so cross-project work addresses another tree's own state -- and sitting in
    a ``.amussis`` directory is exactly what makes the file addressable as
    one this tool writes.  The containment rule is "not a file this tool
    wrote", not "not inside this directory" -- narrowing it to the root would
    break that workflow, which is what the four ``show`` channel tests
    exercise.
    """
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other" / ".amussis"
    other.mkdir(parents=True)
    state_file = other / "state-python.json"
    state_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.get_project_root", lambda: project
    )

    args = SimpleNamespace(state=str(state_file), lang=None, command="status")
    assert state_path(args) == state_file


def test_state_path_from_lang_arg():
    """--lang argument produces .amussis/state-{lang}.json."""
    args = SimpleNamespace(state=None, lang="python")
    result = state_path(args)
    assert result is not None
    assert result.name == "state-python.json"
    assert ".amussis" in str(result)


def test_state_path_no_args_with_auto_detect(monkeypatch):
    """When neither --state nor --lang is set, auto_detect_lang_name is called."""
    args = SimpleNamespace(state=None, lang=None)
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.auto_detect_lang_name",
        lambda _: "typescript",
    )
    # Disable the sole-state-file fallback so the test exercises auto-detect.
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state._sole_existing_lang_state_file",
        lambda: None,
    )
    result = state_path(args)
    assert result is not None
    assert "state-typescript.json" in str(result)


def test_state_path_returns_none_when_nothing_detected(monkeypatch):
    """When auto-detection fails and no fallback state file exists, returns None."""
    args = SimpleNamespace(state=None, lang=None)
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.auto_detect_lang_name",
        lambda _: None,
    )
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state._sole_existing_lang_state_file",
        lambda: None,
    )
    result = state_path(args)
    assert result is None


def test_empty_path_is_refused():
    """``Path("")`` is ``Path(".")``; an empty --path must not mean "the root"."""
    with pytest.raises(UsageError) as excinfo:
        refuse_empty_target_args(SimpleNamespace(path="", state=None))
    assert excinfo.value.exit_code == 2
    assert "--path" in excinfo.value.message


def test_empty_state_is_refused():
    with pytest.raises(UsageError) as excinfo:
        refuse_empty_target_args(SimpleNamespace(path=".", state=""))
    assert excinfo.value.exit_code == 2
    assert "--state" in excinfo.value.message


def test_empty_target_args_accepts_real_values():
    refuse_empty_target_args(SimpleNamespace(path=".", state=None))
    refuse_empty_target_args(SimpleNamespace(path=None, state="s.json"))


def test_state_path_ignores_empty_state_string(monkeypatch):
    """``--state ""`` must not be treated as the explicit path ``Path("")``."""
    monkeypatch.setattr(
        "amussis.app.commands.helpers.state.auto_detect_lang_name",
        lambda _: "python",
    )
    result = state_path(SimpleNamespace(state="", lang=None))
    assert result is not None
    assert result.name == "state-python.json"


# ── state.py: require_issue_inventory ─────────────────────────────────


def test_require_issue_inventory_with_last_scan():
    """A completed scan passes the gate and returns nothing to check."""
    assert require_issue_inventory({"last_scan": "2026-01-01"}) is None


def test_require_issue_inventory_without_last_scan(capsys):
    """No scan refuses the command: exit 3, remedy on stderr, stdout clean.

    It used to print the remedy to stdout and return ``False``, so the process
    exited 0 and ``--format json`` emitted prose with a success code.
    """
    with pytest.raises(ScanRequiredError) as excinfo:
        require_issue_inventory({})
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "No scans yet" in excinfo.value.message
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_require_issue_inventory_none_last_scan():
    """A falsy last_scan is still no scan."""
    with pytest.raises(ScanRequiredError):
        require_issue_inventory({"last_scan": None})


def test_require_issue_inventory_with_plan_reconstructed_inventory():
    """Plan-reconstructed state should satisfy inventory-backed command gating."""
    assert require_issue_inventory(
        {
            "last_scan": None,
            "scan_metadata": {
                "source": "plan_reconstruction",
                "reconstructed_issue_count": 1,
            },
        }
    ) is None


def test_has_saved_plan_without_scan_detects_live_plan():
    """Saved queue/triage metadata should unblock recovery mode."""
    plan = {
        "queue_order": ["review::a.py::1234"],
        "clusters": {},
        "epic_triage_meta": {},
    }
    assert has_saved_plan_without_scan({"issues": {}, "last_scan": None}, plan) is True


def test_recover_state_from_saved_plan_rehydrates_queue_and_step_refs():
    """Recovery should synthesize placeholder review issues from saved plan metadata."""
    state = {"issues": {}, "last_scan": None}
    plan = {
        "queue_order": ["review::a.py::1234"],
        "clusters": {
            "cluster-a": {
                "issue_ids": [],
                "action_steps": [
                    {"title": "Fix", "issue_refs": ["concerns::b.ts::5678"]},
                ],
            }
        },
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "x"}}},
    }

    recovered = recover_state_from_saved_plan(state, plan)

    assert recovered is not state
    assert set(recovered["issues"]) == {
        "review::a.py::1234",
        "concerns::b.ts::5678",
    }
    assert (
        recovered["issues"]["review::a.py::1234"]["summary"]
        == "Recovered review item for a.py: 1234"
    )
    assert recovered["issues"]["concerns::b.ts::5678"]["detector"] == "concerns"


# ── subjective.py: print_subjective_followup ──────────────────────────


def _make_followup(**overrides) -> SimpleNamespace:
    payload = {
        "low_assessed": False,
        "threshold_label": "60",
        "rendered": "dim1, dim2",
        "command": "amussis review",
        "integrity_lines": [],
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


def test_subjective_followup_nothing_to_show(capsys):
    """When nothing is low and no integrity lines, returns False."""
    followup = _make_followup()
    assert print_subjective_followup(followup) is False
    assert capsys.readouterr().out == ""


def test_subjective_followup_low_assessed(capsys):
    """When low_assessed is truthy, prints quality warning and command."""
    followup = _make_followup(low_assessed=True, rendered="naming, complexity")
    assert print_subjective_followup(followup) is True
    out = capsys.readouterr().out
    assert "Subjective quality" in out
    assert "naming, complexity" in out
    assert "amussis review" in out


def test_subjective_followup_integrity_lines(capsys):
    """Integrity lines are printed when present."""
    followup = _make_followup(
        integrity_lines=[("yellow", "Check naming conventions")]
    )
    assert print_subjective_followup(followup) is True
    out = capsys.readouterr().out
    assert "Check naming conventions" in out


def test_subjective_followup_both(capsys):
    """Low assessed + integrity lines both appear."""
    followup = _make_followup(
        low_assessed=True,
        integrity_lines=[("dim", "integrity note")],
    )
    assert print_subjective_followup(followup) is True
    out = capsys.readouterr().out
    assert "Subjective quality" in out
    assert "integrity note" in out


def test_subjective_followup_leading_newline(capsys):
    """leading_newline=True adds a newline prefix to first line."""
    followup = _make_followup(low_assessed=True)
    print_subjective_followup(followup, leading_newline=True)
    out = capsys.readouterr().out
    assert out.startswith("\n") or "\n  Subjective" in out


def test_subjective_followup_threshold_label(capsys):
    """Threshold label is embedded in the quality warning."""
    followup = _make_followup(low_assessed=True, threshold_label="75")
    print_subjective_followup(followup)
    out = capsys.readouterr().out
    assert "<75%" in out
