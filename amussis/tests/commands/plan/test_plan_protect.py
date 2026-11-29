"""``plan protect`` / ``plan unprotect``: the writer for the protection record.

``epic_triage_meta.protected_review_issue_ids`` is the user-intent record the
fail-closed triage gate guards. These tests pin the two properties that make it
safe to let a command write it at all:

* the writer never produces a record the reader calls corrupt, and
* the record the writer persists is the record ``require_protected_review_issue_ids``
  reads back.
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
from dataclasses import dataclass

import pytest

from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan import protect as protect_mod
from amussis.app.commands.plan.cmd import _PLAN_ACTION_HANDLERS
from amussis.app.commands.plan.protect import (
    cmd_plan_protect,
    cmd_plan_unprotect,
)
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.cli import create_parser
from amussis.engine._plan.triage.protection import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
    protection_state,
)
from amussis.engine.plan_state import empty_plan, load_plan, save_plan
from amussis.engine.plan_triage import require_protected_review_issue_ids

@dataclass(frozen=True)
class _Project:
    """One seeded state+plan pair plus the ids the tests act on."""

    state_file: object
    plan_file: object
    state: dict
    review: str
    concern: str
    objective: str

def _seeded_state() -> tuple[dict, str, str, str]:
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    review = state_mod.make_issue(
        "review",
        "src/example.py",
        "sample-issue",
        tier=1,
        confidence="high",
        summary="sample review finding",
    )
    concern = state_mod.make_issue(
        "concerns",
        "src/other.py",
        "duplicate-logic",
        tier=1,
        confidence="medium",
        summary="sample review concern",
    )
    objective = state_mod.make_issue(
        "unused",
        "src/example.py",
        "unused-import",
        tier=2,
        confidence="high",
        summary="sample mechanical finding",
    )
    for issue in (review, concern, objective):
        state["work_items"][issue["id"]] = issue
    return state, review["id"], concern["id"], objective["id"]

def _seed_project(tmp_path) -> _Project:
    state, review, concern, objective = _seeded_state()
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    state_mod.save_state(state, state_file)
    plan = empty_plan()
    plan["queue_order"] = [review, concern, objective]
    save_plan(plan, plan_file)
    return _Project(state_file, plan_file, state, review, concern, objective)

def _run(command, project: _Project, patterns: list[str]) -> None:
    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(project.state),
        state_path=project.state_file,
    )
    command(argparse.Namespace(runtime=runtime, patterns=patterns))

def _persisted_plan(project: _Project) -> dict:
    """Read plan.json as written, bypassing the loader's repair pass."""
    return json.loads(project.plan_file.read_text(encoding="utf-8"))

def _persisted_record(project: _Project) -> object:
    meta = _persisted_plan(project).get("epic_triage_meta")
    assert isinstance(meta, dict)
    return meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY)

# ---------------------------------------------------------------------------
# AC1/AC3: protect writes the record the strict reader reads back.
# ---------------------------------------------------------------------------

def test_protect_holds_id_and_strict_reader_agrees(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)

    _run(cmd_plan_protect, project, [project.review])

    out = capsys.readouterr().out
    assert "Protected 1 review item(s)" in out
    assert project.review in out

    plan = load_plan(project.plan_file)
    assert require_protected_review_issue_ids(plan) == {project.review}
    assert protection_state(plan).corrupt is False
    assert _persisted_record(project) == [project.review]
    # Protection is an exclusion from triage, not a disposition.
    state = state_mod.load_state(project.state_file)
    assert state["work_items"][project.review]["status"] == "open"

def test_protect_accepts_both_review_prefixes(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)

    _run(cmd_plan_protect, project, [project.review, project.concern])

    assert "Protected 2 review item(s)" in capsys.readouterr().out
    assert _persisted_record(project) == sorted([project.review, project.concern])
    assert protection_state(load_plan(project.plan_file)).corrupt is False

# ---------------------------------------------------------------------------
# AC1: automation-owned artifacts for the newly held ids are stripped.
# ---------------------------------------------------------------------------

def test_protect_strips_automated_artifacts_in_the_same_write(tmp_path) -> None:
    project = _seed_project(tmp_path)
    state = copy.deepcopy(project.state)
    state["work_items"][project.review]["status"] = "triaged_out"
    state_mod.save_state(state, project.state_file)
    plan = empty_plan()
    plan["queue_order"] = [project.review, project.objective]
    plan["epic_triage_meta"] = {
        "issue_dispositions": {
            project.review: {"decision_source": "observe_auto", "decision": "cluster"}
        },
        "active_triage_issue_ids": [project.review],
    }
    save_plan(plan, project.plan_file)

    _run(cmd_plan_protect, project, [project.review])

    stored = load_plan(project.plan_file)
    assert project.review not in stored["queue_order"]
    assert project.objective in stored["queue_order"]
    assert project.review not in stored["epic_triage_meta"]["issue_dispositions"]
    assert project.review not in stored["epic_triage_meta"]["active_triage_issue_ids"]
    # The automated disposition is undone rather than retained: the item is
    # excluded from triage, so it must be open again, not triaged_out.
    reloaded = state_mod.load_state(project.state_file)
    assert reloaded["work_items"][project.review]["status"] == "open"

# ---------------------------------------------------------------------------
# AC4: both commands are idempotent no-ops that exit 0 and say so.
# ---------------------------------------------------------------------------

def test_protect_of_already_held_id_is_a_noop(
    tmp_path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _seed_project(tmp_path)
    _run(cmd_plan_protect, project, [project.review])
    capsys.readouterr()

    writes: list[str] = []

    def _spy(fn, **kwargs):
        writes.append("write")
        return real_transaction(fn, **kwargs)

    real_transaction = protect_mod.plan_state_transaction
    monkeypatch.setattr(protect_mod, "plan_state_transaction", _spy)

    _run(cmd_plan_protect, project, [project.review])

    out = capsys.readouterr().out
    assert "Already protected" in out
    assert "(no change)" in out
    # A no-op must not open the write door: saving bumps the plan's `updated`
    # stamp and rewrites the state file for nothing.
    assert writes == []
    assert _persisted_record(project) == [project.review]

def test_unprotect_of_unheld_id_is_a_noop(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)

    _run(cmd_plan_unprotect, project, [project.review])

    out = capsys.readouterr().out
    assert "Not protected" in out
    assert "(no change)" in out
    # Nothing was held, so no record is written at all.
    assert PROTECTED_REVIEW_ISSUE_IDS_KEY not in _persisted_plan(project)[
        "epic_triage_meta"
    ]

# ---------------------------------------------------------------------------
# AC2: unprotect keeps the empty list and clears a stale marker.
# ---------------------------------------------------------------------------

def test_unprotect_of_last_id_leaves_empty_list_and_clears_marker(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: [project.review]}
    plan[EPIC_TRIAGE_META_CORRUPT_KEY] = "list"
    save_plan(plan, project.plan_file)

    _run(cmd_plan_unprotect, project, [project.review])

    assert "Unprotected 1 review item(s)" in capsys.readouterr().out
    persisted = _persisted_plan(project)
    # The empty list stays present: it is an explicit "protect nothing".
    assert persisted["epic_triage_meta"][PROTECTED_REVIEW_ISSUE_IDS_KEY] == []
    assert EPIC_TRIAGE_META_CORRUPT_KEY not in persisted
    assert protection_state(load_plan(project.plan_file)).corrupt is False

def test_unprotect_writer_drops_the_marker_itself() -> None:
    """The in-band marker drop is the writer's, not only the loader's."""
    state, review, _concern, _objective = _seeded_state()
    plan = {
        "epic_triage_meta": {PROTECTED_REVIEW_ISSUE_IDS_KEY: [review]},
        EPIC_TRIAGE_META_CORRUPT_KEY: "list",
    }

    protect_mod._apply_unprotect(state, plan, [review])

    assert plan["epic_triage_meta"][PROTECTED_REVIEW_ISSUE_IDS_KEY] == []
    assert EPIC_TRIAGE_META_CORRUPT_KEY not in plan

def test_unprotect_reaches_a_held_id_the_issue_no_longer_backs() -> None:
    """A resolved item leaves state but stays held; a glob must still release it."""
    state, review, _concern, _objective = _seeded_state()
    stale = "review::src/gone.py::stale"
    plan = empty_plan()
    plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: [review, stale]}

    protect_mod._apply_unprotect(state, plan, ["review::*"])

    assert plan["epic_triage_meta"][PROTECTED_REVIEW_ISSUE_IDS_KEY] == []

# ---------------------------------------------------------------------------
# Non-review patterns are ignored with a clear message (the choice made here).
# ---------------------------------------------------------------------------

def test_non_review_patterns_are_ignored_with_a_message(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)

    _run(cmd_plan_protect, project, [project.objective])

    out = capsys.readouterr().out
    assert "Ignored 1 non-review item(s)" in out
    assert "only review:: and concerns:: ids can be protected" in out
    assert project.objective in out
    assert "Nothing was protected." in out
    assert PROTECTED_REVIEW_ISSUE_IDS_KEY not in _persisted_plan(project)[
        "epic_triage_meta"
    ]

def test_mixed_patterns_protect_only_the_review_ids(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = _seed_project(tmp_path)

    _run(cmd_plan_protect, project, [project.review, project.objective])

    out = capsys.readouterr().out
    assert "Ignored 1 non-review item(s)" in out
    assert "Protected 1 review item(s)" in out
    assert _persisted_record(project) == [project.review]

# ---------------------------------------------------------------------------
# The command is the repair path: a corrupt record is rewritten, not refused.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "corruption",
    ["non-object-meta", "non-list-record", "non-string-entry"],
)
def test_protect_repairs_a_corrupt_record(
    tmp_path, capsys: pytest.CaptureFixture[str], corruption: str
) -> None:
    """A user cannot be told to hand-edit plan.json by the command that fixes it."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    if corruption == "non-object-meta":
        # The loader replaces a non-object meta and records the marker; the
        # saved file keeps the shape a hand-edited plan.json could hold.
        plan["epic_triage_meta"] = ["not", "an", "object"]
        plan[EPIC_TRIAGE_META_CORRUPT_KEY] = "list"
    elif corruption == "non-list-record":
        plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: "corrupt"}
    else:
        plan["epic_triage_meta"] = {
            PROTECTED_REVIEW_ISSUE_IDS_KEY: [project.review, 5]
        }
    save_plan(plan, project.plan_file)
    assert protection_state(load_plan(project.plan_file)).corrupt is True

    _run(cmd_plan_protect, project, [project.review])

    out = capsys.readouterr().out
    assert "Re-established the protection record" in out
    stored = load_plan(project.plan_file)
    assert protection_state(stored).corrupt is False
    assert require_protected_review_issue_ids(stored) == {project.review}
    persisted = _persisted_plan(project)
    assert persisted["epic_triage_meta"][PROTECTED_REVIEW_ISSUE_IDS_KEY] == [
        project.review
    ]
    assert EPIC_TRIAGE_META_CORRUPT_KEY not in persisted

def test_a_duplicated_entry_is_normalized_not_reported_as_dropped(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only unrepresentable entries are a loss; a repeat is not."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    plan["epic_triage_meta"] = {
        PROTECTED_REVIEW_ISSUE_IDS_KEY: [project.review, project.review]
    }
    save_plan(plan, project.plan_file)

    _run(cmd_plan_protect, project, [project.review])

    out = capsys.readouterr().out
    assert "Dropped" not in out
    assert "Already protected" in out
    assert _persisted_record(project) == [project.review]

def test_protect_salvages_readable_entries_from_a_mixed_list(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The reader rejects a mixed list whole; the writer keeps its readable half."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review, project.concern]
    plan["epic_triage_meta"] = {
        PROTECTED_REVIEW_ISSUE_IDS_KEY: [project.review, 5]
    }
    save_plan(plan, project.plan_file)

    _run(cmd_plan_protect, project, [project.concern])

    out = capsys.readouterr().out
    assert "Dropped 1 unreadable entry" in out
    assert _persisted_record(project) == sorted([project.review, project.concern])
    assert protection_state(load_plan(project.plan_file)).corrupt is False

def test_unprotect_of_a_corrupt_record_writes_an_empty_list(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``[]`` is the legitimate "protect nothing" declaration that heals the record."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: 5}
    plan[EPIC_TRIAGE_META_CORRUPT_KEY] = "list"
    save_plan(plan, project.plan_file)

    _run(cmd_plan_unprotect, project, ["review::*"])

    out = capsys.readouterr().out
    assert "Re-established the protection record" in out
    persisted = _persisted_plan(project)
    assert persisted["epic_triage_meta"][PROTECTED_REVIEW_ISSUE_IDS_KEY] == []
    assert EPIC_TRIAGE_META_CORRUPT_KEY not in persisted
    assert protection_state(load_plan(project.plan_file)).corrupt is False

def test_protect_repairs_even_when_nothing_review_shaped_is_named(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any invocation is a chance to heal the record; a repair loses nothing."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: [project.review, 5]}
    save_plan(plan, project.plan_file)

    _run(cmd_plan_protect, project, [project.objective])

    out = capsys.readouterr().out
    assert "Re-established the protection record" in out
    assert "Ignored 1 non-review item(s)" in out
    assert "Nothing was protected." in out
    # The readable hold survived: a failed pattern must not unprotect anything.
    assert _persisted_record(project) == [project.review]
    assert protection_state(load_plan(project.plan_file)).corrupt is False

# ---------------------------------------------------------------------------
# A pattern resolving to nothing refuses (exit 2), but still heals a record.
# ---------------------------------------------------------------------------

def test_pattern_matching_nothing_is_a_usage_refusal(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Like `plan unskip`: a typo must not read exactly like a hold."""
    project = _seed_project(tmp_path)

    for command in (cmd_plan_protect, cmd_plan_unprotect):
        with pytest.raises(UsageError, match="No matching issues found") as excinfo:
            _run(command, project, ["nomatch::*"])
        assert excinfo.value.exit_code == EXIT_USAGE

    captured = capsys.readouterr()
    assert captured.out == ""
    # No refusal wrote a record.
    assert _persisted_record(project) is None

def test_zero_match_still_repairs_a_corrupt_record(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refusal happens only when no work would be done: a corrupt record is
    healed on any invocation and the report says both things."""
    project = _seed_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [project.review]
    plan["epic_triage_meta"] = {PROTECTED_REVIEW_ISSUE_IDS_KEY: 5}
    plan[EPIC_TRIAGE_META_CORRUPT_KEY] = "list"
    save_plan(plan, project.plan_file)

    _run(cmd_plan_protect, project, ["nomatch::*"])

    out = capsys.readouterr().out
    assert "Re-established the protection record" in out
    assert "No matching issues found" in out
    assert _persisted_record(project) == []
    assert protection_state(load_plan(project.plan_file)).corrupt is False

# ---------------------------------------------------------------------------
# AC3: no sequence of calls can leave a record the reader calls corrupt.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "seed_meta",
    [
        {PROTECTED_REVIEW_ISSUE_IDS_KEY: ["review::src/gone.py::stale"]},
        {PROTECTED_REVIEW_ISSUE_IDS_KEY: "corrupt"},
        {PROTECTED_REVIEW_ISSUE_IDS_KEY: ["review::src/gone.py::stale", 5]},
        {
            PROTECTED_REVIEW_ISSUE_IDS_KEY: [
                "review::src/gone.py::stale",
                "review::src/gone.py::stale",
            ]
        },
        {},
    ],
    ids=["healthy", "non-list-record", "mixed-list", "duplicated", "absent"],
)
def test_any_protect_unprotect_sequence_keeps_the_record_readable(
    seed_meta: dict,
) -> None:
    state, review, concern, objective = _seeded_state()

    operations = (
        (cmd_plan_protect, [review]),
        (cmd_plan_protect, [concern, objective]),
        (cmd_plan_protect, [review, concern, objective]),
        (cmd_plan_unprotect, [review]),
        (cmd_plan_unprotect, ["review::*"]),
        (cmd_plan_unprotect, [concern, objective]),
    )

    def _fresh_plan() -> dict:
        plan = empty_plan()
        plan["queue_order"] = [review, concern, objective]
        plan["epic_triage_meta"] = dict(seed_meta)
        return plan

    def _apply(plan: dict, command, patterns: list[str]) -> None:
        if command is cmd_plan_protect:
            protect_mod._apply_protect(state, plan, patterns)
        else:
            protect_mod._apply_unprotect(state, plan, patterns)

    for length in (1, 2, 3):
        for sequence in itertools.product(operations, repeat=length):
            plan = _fresh_plan()
            for command, patterns in sequence:
                _apply(plan, command, patterns)
                record = protection_state(plan)
                assert record.corrupt is False
                meta = plan["epic_triage_meta"]
                if PROTECTED_REVIEW_ISSUE_IDS_KEY not in meta:
                    # An absent record and an empty one are the same claim.
                    assert record.ids == frozenset()
                    continue
                stored = meta[PROTECTED_REVIEW_ISSUE_IDS_KEY]
                assert isinstance(stored, list)
                assert all(
                    isinstance(issue_id, str) and issue_id.strip()
                    for issue_id in stored
                )
                assert stored == sorted(set(stored)), (
                    "the writer must deduplicate and keep a stable order"
                )
                # Writer and reader agree about what is held.
                assert set(stored) == set(record.ids)

# ---------------------------------------------------------------------------
# AC6: parser and dispatch wiring.
# ---------------------------------------------------------------------------

def test_parser_and_dispatcher_register_both_subcommands() -> None:
    parser = create_parser()

    protect_args = parser.parse_args(["plan", "protect", "review::*"])
    assert protect_args.plan_action == "protect"
    assert protect_args.patterns == ["review::*"]

    unprotect_args = parser.parse_args(
        ["plan", "unprotect", "review::a", "concerns::b"]
    )
    assert unprotect_args.plan_action == "unprotect"
    assert unprotect_args.patterns == ["review::a", "concerns::b"]

    assert _PLAN_ACTION_HANDLERS["protect"] is cmd_plan_protect
    assert _PLAN_ACTION_HANDLERS["unprotect"] is cmd_plan_unprotect
