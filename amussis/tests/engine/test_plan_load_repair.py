"""Plan-load shape repairs are reported, preserved, and non-degrading.

Regression coverage for the silent plan wipe: a corrupt top-level container
used to be replaced by ``[]``/``{}`` and the load returned ``degraded=False``
with no warning and no forensic copy. The state layer's contract — warn,
preserve a pre-repair copy, keep loading — now applies to the plan too.

A plan that fails ``validate_plan`` outright is still discarded, but the
protection record it carries is user intent the gate must keep honouring:
losing it turns a corrupt plan into "protect nothing".
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import CommandError, ForwardIncompatibleWriteRefused
from amussis.engine._plan.sync.auto_prune import prune_stale_clusters
from amussis.engine._plan.triage.protection import protection_state
import amussis.engine._plan.persistence as persistence_mod
from amussis.engine.plan_state import (
    PLAN_VERSION,
    empty_plan,
    load_plan,
    mutate_plan,
    resolve_plan_load_status,
    save_plan,
)


def _write(path, doc) -> None:
    path.write_text(json.dumps(doc))


def test_corrupt_container_is_repaired_reported_and_preserved(tmp_path, capsys) -> None:
    path = tmp_path / "plan.json"
    _write(path, {"version": 8, "queue_order": "not-a-list"})

    status = resolve_plan_load_status(path)

    assert not status.degraded
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    assert json.loads(path.read_text())["queue_order"] == "not-a-list"
    copies = list(tmp_path.glob("plan.json.corrupted*"))
    assert len(copies) == 1
    assert json.loads(copies[0].read_text())["queue_order"] == "not-a-list"
    assert "repaired" in capsys.readouterr().err.lower()


def _repair_notice_lines(err: str, tmp_path) -> str:
    """Only the repair-notice lines, with the preservation path stripped.

    pytest's capture can interleave ``--- Logging error ---`` tracebacks
    (handler emitting on a closed capture stream in CI); those frames carry
    the test function's own name, which embeds the field names under test.
    Scoping to the notice line keeps the anti-leak assertion honest: it
    judges exactly what the product emitted, never capture noise.
    """
    return "\n".join(
        line.replace(str(tmp_path), "")
        for line in err.splitlines()
        if "Plan file repaired" in line
    )


def test_corrupt_epic_triage_meta_leaves_a_durable_marker(tmp_path, capsys) -> None:
    path = tmp_path / "plan.json"
    _write(path, {"version": 8, "epic_triage_meta": [1, 2]})

    plan = load_plan(path)

    assert plan["epic_triage_meta"] == {}
    assert plan["epic_triage_meta_corrupt"] == "list"
    # The preservation path embeds this test's own name (and with it the
    # field name), so a bare ``in err`` assertion is vacuous. Strip the
    # path first: the counts-only notice must remain, the document-
    # controlled key name must not.
    err = capsys.readouterr().err
    assert "Plan file repaired" in err and "1 replaced" in err
    assert "epic_triage_meta" not in _repair_notice_lines(err, tmp_path)


def test_non_object_log_entries_are_filtered_and_reported(tmp_path, capsys) -> None:
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "execution_log": [{"action": "resolve"}, 5, "junk"],
            "commit_log": [{"sha": "abc"}, None],
        },
    )

    plan = load_plan(path)

    assert plan["execution_log"] == [{"action": "resolve"}]
    assert plan["commit_log"] == [{"sha": "abc"}]
    assert "repaired" in capsys.readouterr().err.lower()


def test_non_object_cluster_values_are_dropped_and_reported(tmp_path, capsys) -> None:
    """A non-dict ``clusters`` value is dropped at the load choke point."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": [],
            "clusters": {
                "bad": "not-a-dict",
                "good": {"auto": False, "issue_ids": ["i1"]},
            },
        },
    )

    plan = load_plan(path)

    assert "bad" not in plan["clusters"]
    assert plan["clusters"]["good"]["issue_ids"] == ["i1"]
    assert all(isinstance(cluster, dict) for cluster in plan["clusters"].values())
    assert json.loads(path.read_text())["clusters"]["bad"] == "not-a-dict"
    copies = list(tmp_path.glob("plan.json.corrupted*"))
    assert len(copies) == 1
    assert json.loads(copies[0].read_text())["clusters"]["bad"] == "not-a-dict"
    assert "repaired" in capsys.readouterr().err.lower()


def test_non_object_superseded_values_are_dropped_and_reported(tmp_path, capsys) -> None:
    """A non-dict ``superseded`` value is dropped at the load choke point."""
    from datetime import UTC, datetime

    from amussis.engine._plan.sync.reconcile import _prune_old_superseded
    from amussis.engine.planning.render_sections import plan_superseded_section

    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": [],
            "superseded": {
                "bad": "junk",
                "good": {
                    "original_summary": "gone",
                    "superseded_at": datetime.now(UTC).isoformat(),
                },
            },
        },
    )

    plan = load_plan(path)

    assert "bad" not in plan["superseded"]
    assert plan["superseded"]["good"]["original_summary"] == "gone"
    assert all(isinstance(entry, dict) for entry in plan["superseded"].values())
    assert any("good" in line for line in plan_superseded_section(plan))
    assert _prune_old_superseded(plan, datetime.now(UTC)) == []
    assert json.loads(path.read_text())["superseded"]["bad"] == "junk"
    copies = list(tmp_path.glob("plan.json.corrupted*"))
    assert len(copies) == 1
    assert json.loads(copies[0].read_text())["superseded"]["bad"] == "junk"
    assert "repaired" in capsys.readouterr().err.lower()


def test_cluster_readers_survive_a_non_object_value(tmp_path, monkeypatch) -> None:
    """Every cluster reader named in the report is safe after load."""
    from amussis.app.commands.plan.cluster import ops_display
    from amussis.engine._plan.triage.stages import helpers as stage_helpers
    from amussis.app.commands.plan.triage.validation import (
        completion_stages,
        stage_policy,
    )
    from amussis.engine._plan.triage.validation import enrich_checks
    from amussis.base.exception_sets import PlanGateBlockedError, UsageError
    from amussis.engine._plan.operations.cluster import semantics as cluster_semantics

    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": [],
            "clusters": {
                "bad": "not-a-dict",
                "good": {"auto": False, "issue_ids": ["i1"]},
            },
        },
    )
    plan = load_plan(path)

    assert stage_helpers.unclustered_review_issues(plan) == []
    from amussis.engine._plan.triage.validation.completion_decisions import manual_cluster_names

    assert manual_cluster_names(plan) == ["good"]
    assert [
        name for name, _ in enrich_checks._manual_clusters_with_issues(plan)
    ] == ["good"]
    assert (
        cluster_semantics.infer_cluster_execution_policy(plan["clusters"]["good"])
        == "planned_only"
    )
    sorted_clusters, _ = ops_display._sorted_clusters_by_queue_pos(
        plan["clusters"], plan["queue_order"]
    )
    assert [name for name, _ in sorted_clusters] == ["good"]

    monkeypatch.setattr(ops_display, "load_plan", lambda: plan)
    with pytest.raises(UsageError):
        ops_display._load_cluster_or_raise("bad")

    monkeypatch.setattr(stage_policy, "observe_dimension_breakdown", lambda _t: ({}, []))
    with pytest.raises(PlanGateBlockedError) as excinfo:
        stage_policy.auto_confirm_reflect_for_organize(
            args=SimpleNamespace(),
            plan=plan,
            stages={"reflect": {"report": ""}},
            attestation=None,
            deps=stage_policy.ReflectAutoConfirmDeps(
                triage_input=SimpleNamespace(review_issues={}, resolved_issues={}),
                detect_recurring_patterns_fn=lambda _r, _res: {},
            ),
        )
    assert excinfo.value.exit_code == 3
    assert "Cannot organize: reflect stage not confirmed." in str(excinfo.value)


def test_clean_plan_load_emits_no_repair_warning(tmp_path, capsys) -> None:
    path = tmp_path / "plan.json"
    _write(path, {"version": 8, "queue_order": ["a"]})
    plan = load_plan(path)

    assert plan["queue_order"] == ["a"]
    assert "epic_triage_meta_corrupt" not in plan
    assert "repaired" not in capsys.readouterr().err.lower()


def test_user_modified_cluster_with_corrupt_issue_ids_is_preserved(
    tmp_path, caplog
) -> None:
    """End-to-end: load marks the corrupt membership, prune preserves it."""
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "clusters": {
                "mine": {
                    "auto": True,
                    "cluster_key": "stale-key",
                    "user_modified": True,
                    "issue_ids": "corrupt-not-a-list",
                }
            },
        },
    )

    plan = load_plan(path)
    cluster = plan["clusters"]["mine"]
    assert cluster["issue_ids"] == []
    assert cluster["issue_ids_corrupt"] == "str"

    with caplog.at_level("WARNING"):
        changes = prune_stale_clusters(
            plan, issues={}, clusters=plan["clusters"],
            active_auto_keys=set(), now="now",
        )

    assert changes == 0
    assert "mine" in plan["clusters"]
    assert "issue_ids" in caplog.text and "corrupt" in caplog.text


def test_genuinely_empty_user_modified_cluster_is_still_pruned(tmp_path) -> None:
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "clusters": {
                "mine": {
                    "auto": True,
                    "cluster_key": "stale-key",
                    "user_modified": True,
                    "issue_ids": [],
                }
            },
        },
    )

    plan = load_plan(path)

    changes = prune_stale_clusters(
        plan, issues={}, clusters=plan["clusters"],
        active_auto_keys=set(), now="now",
    )

    assert changes == 1
    assert "mine" not in plan["clusters"]

def _failing_payload(*, protected_ids: object = None) -> dict:
    """A payload rejected by ``validate_plan``: one id queued and skipped."""
    payload: dict = {
        "version": 8,
        "queue_order": ["review::a.py::x"],
        "skipped": {"review::a.py::x": {"kind": "temporary"}},
    }
    if protected_ids is not None:
        payload["epic_triage_meta"] = {
            "protected_review_issue_ids": protected_ids
        }
    return payload

def test_validation_failure_salvages_the_protected_ids(tmp_path, capsys) -> None:
    """A discarded plan still hands its protection record to the replacement."""
    path = tmp_path / "plan.json"
    _write(
        path,
        _failing_payload(
            protected_ids=[
                "review::a.py::x",
                " concerns::b.py::y ",
                "review::a.py::x",
            ]
        ),
    )

    status = resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.recovery == "fresh_start"
    state = protection_state(status.plan)
    assert state.ids == frozenset({"review::a.py::x", "concerns::b.py::y"})
    assert state.corrupt is False
    assert "protection preserved" in capsys.readouterr().err.lower()

def test_salvage_does_not_resurrect_anything_else(tmp_path) -> None:
    """A plan that failed validation must not half-load."""
    path = tmp_path / "plan.json"
    payload = _failing_payload(protected_ids=["review::a.py::x"])
    payload["epic_triage_meta"]["issue_snapshot_hash"] = "stale-hash"
    payload["overrides"] = {"review::a.py::x": {"reason": "user"}}
    payload["clusters"] = {"mine": {"issue_ids": ["review::a.py::x"]}}
    _write(path, payload)

    plan = load_plan(path)

    assert plan["queue_order"] == []
    assert plan["skipped"] == {}
    assert plan["overrides"] == {}
    assert plan["clusters"] == {}
    assert plan["epic_triage_meta"] == {
        "protected_review_issue_ids": ["review::a.py::x"]
    }


def test_a_pathologically_nested_plan_degrades_instead_of_crashing(
    tmp_path, capsys
) -> None:
    """An unreadable plan is a degraded load, never a traceback.

    ``json.loads`` raises ``RecursionError`` on deep nesting, and
    ``RecursionError`` subclasses ``RuntimeError`` — not ``ValueError`` — so it
    was not in ``PLAN_LOAD_EXCEPTIONS``. A truncated plan degraded cleanly
    while a deeply nested one killed every command with a raw traceback: the
    same class of unreadable file, two different outcomes for the user.
    """
    path = tmp_path / "plan.json"
    path.write_text("[" * 200_000 + "]" * 200_000)

    status = resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.recovery == "fresh_start"
    assert status.error_kind == "RecursionError"
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    assert "degraded" in capsys.readouterr().err.lower()

@pytest.mark.parametrize(
    "meta",
    [
        {"protected_review_issue_ids": "review::a.py::x"},
        {"protected_review_issue_ids": ["review::a.py::x", 7]},
        {"protected_review_issue_ids": ["review::a.py::x", "   "]},
        ["not", "an", "object"],
    ],
)
def test_unusable_protection_record_in_a_failing_payload_keeps_the_gate_closed(
    tmp_path, meta
) -> None:
    """An unreadable record must survive the discard, not become "protect nothing".

    Pinned to the contract, not to the old behaviour: this test used to assert
    ``state.corrupt is False`` and no marker, i.e. it pinned the exact defect —
    a degraded fresh start with an unreadable record OPENED the protection gate
    whenever the payload also failed validation for another reason (here, the
    queue/skipped overlap), letting automated triage touch items the user had
    excluded. The record is carried verbatim so the classifier still reads it
    as corrupt and every enforcement site keeps refusing.
    """
    path = tmp_path / "plan.json"
    payload = _failing_payload()
    payload["epic_triage_meta"] = meta
    _write(path, payload)

    plan = load_plan(path)

    state = protection_state(plan)
    assert state.ids == frozenset()
    assert state.corrupt is True
    if isinstance(meta, dict):
        assert plan["epic_triage_meta"] == meta
    else:
        assert plan["epic_triage_meta_corrupt"] == type(meta).__name__

    from amussis.base.exception_sets import PlanGateBlockedError
    from amussis.engine._plan.triage.plan_state_access import (
        require_readable_protection,
    )

    with pytest.raises(PlanGateBlockedError):
        require_readable_protection(plan)

def test_backup_recovery_uses_the_backups_own_protection_record(tmp_path) -> None:
    """The backup is one write stale, so its record is authoritative for it."""
    primary = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    _write(primary, _failing_payload(protected_ids=["review::primary.py::p"]))
    _write(
        backup,
        {
            "version": 8,
            "queue_order": [],
            "epic_triage_meta": {
                "protected_review_issue_ids": ["review::backup.py::b"]
            },
        },
    )

    status = resolve_plan_load_status(primary)

    assert status.recovery == "backup"
    assert protection_state(status.plan).ids == frozenset({"review::backup.py::b"})

def test_fresh_start_after_both_files_fail_salvages_from_the_backup(tmp_path) -> None:
    """When both files fail, the .bak payload's record wins over the primary's."""
    primary = tmp_path / "plan.json"
    backup = tmp_path / "plan.json.bak"
    _write(primary, _failing_payload(protected_ids=["review::primary.py::p"]))
    _write(backup, _failing_payload(protected_ids=["review::backup.py::b"]))

    status = resolve_plan_load_status(primary)

    assert status.recovery == "fresh_start"
    state = protection_state(status.plan)
    assert state.ids == frozenset({"review::backup.py::b"})
    assert state.corrupt is False

def test_salvage_is_logged_not_silent(tmp_path, caplog) -> None:
    path = tmp_path / "plan.json"
    _write(path, _failing_payload(protected_ids=["review::a.py::x"]))

    with caplog.at_level(logging.WARNING):
        status = resolve_plan_load_status(path)

    assert status.recovery == "fresh_start"
    assert "salvaged" in caplog.text.lower()
    assert "protected review id" in caplog.text.lower()
    assert "plan.json" in caplog.text

def test_a_failing_salvage_still_yields_a_usable_plan(
    tmp_path, monkeypatch, caplog
) -> None:
    """The degradation path must survive its own salvage breaking.

    ``resolve_plan_load_status`` runs this from inside an ``except`` clause, so
    anything it raises escapes into ``load_plan`` and then into every command
    that touches a plan — a corrupt file would make the whole tool unusable.
    """
    path = tmp_path / "plan.json"
    _write(path, _failing_payload(protected_ids=["review::a.py::x"]))

    def _boom(payload: object) -> list[str]:
        raise RuntimeError("salvage exploded")

    monkeypatch.setattr(persistence_mod.document, "_salvaged_protected_ids", _boom)

    with caplog.at_level(logging.WARNING):
        status = resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.recovery == "fresh_start"
    assert status.plan is not None
    assert protection_state(status.plan).ids == frozenset()
    assert "could not salvage" in caplog.text.lower()

def test_non_string_id_entries_are_dropped_instead_of_crashing_the_load(
    tmp_path, capsys
) -> None:
    """F1: one object in an id list used to kill every state command.

    Two readers hash these lists and both run outside the exception tuple:
    ``migrate_deferred_to_skipped`` does ``if issue_id in skipped`` on
    ``deferred`` (``TypeError: unhashable type: 'dict'`` — the first failure for
    this payload), and ``validate_plan`` does ``set(queue_order) & skipped_ids``
    and ``startswith`` in the legacy migrators. ``TypeError`` is not in
    ``PLAN_LOAD_EXCEPTIONS``, so ``load_plan`` raised instead of degrading —
    and ``load_state`` calls it on every return path.
    """
    from amussis.engine._state.persistence import load_state
    from amussis.engine._state.schema import empty_state

    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": [{"id": "x"}, 5, ["a"], "keep"],
            "deferred": [{}],
            "promoted_ids": [1, "promote-me"],
            "uncommitted_issues": [{"id": "y"}],
        },
    )

    status = resolve_plan_load_status(path)

    assert status.plan is not None
    assert status.recovery is None
    assert status.plan["queue_order"] == ["keep"]
    assert status.plan["deferred"] == []
    assert status.plan["promoted_ids"] == ["promote-me"]
    assert status.plan["uncommitted_issues"] == []
    stderr = capsys.readouterr().err
    # Counts-only repair notice: the notice proves the repair ran and
    # dropped the junk, but never echoes document-controlled key names
    # into the log channel (anti-leak contract).
    assert "Plan file repaired" in stderr and "4 dropped" in stderr
    notice = _repair_notice_lines(stderr, tmp_path)
    assert "queue_order" not in notice and "deferred" not in notice

    state_path = tmp_path / "state-typescript.json"
    _write(state_path, empty_state())
    loaded = load_state(state_path)
    assert isinstance(loaded["work_items"], dict)

def test_non_string_triage_meta_ids_do_not_crash_the_triage_policy(
    tmp_path, capsys
) -> None:
    """The same hash crash, one level down: ``epic_triage_meta`` id lists.

    ``compute_new_issue_ids`` does ``set(meta.get("triaged_ids", []))`` raw, so
    the plan loaded clean and then ``status``/``next`` raised ``TypeError``. The
    bookkeeping lists are filtered; ``protected_review_issue_ids`` is not,
    because ``protection_state_from_meta`` must keep rejecting a mixed
    protection list whole (fail closed) rather than see a healthy empty set.
    """
    from amussis.engine._plan.policy.stale import compute_new_issue_ids
    from amussis.engine._plan.triage.protection import protection_state
    from amussis.engine._state.schema import empty_state

    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": [],
            "epic_triage_meta": {
                "triaged_ids": [{"id": "x"}, "review::a.py::1"],
                "active_triage_issue_ids": [5],
                "dismissed_ids": [{}],
                "undispositioned_issue_ids": [["a"]],
            },
        },
    )

    plan = load_plan(path)

    assert plan["epic_triage_meta"]["triaged_ids"] == ["review::a.py::1"]
    # Q7: the frozen scope is NOT repaired at load — corruption survives
    # so the validated readers fail closed (TriageScopeCorrupt) instead
    # of silently widening triage over the whole live set.
    assert plan["epic_triage_meta"]["active_triage_issue_ids"] == [5]
    from amussis.engine._plan.triage.snapshot import (
        TriageScopeCorrupt,
        coverage_open_ids,
    )

    with pytest.raises(TriageScopeCorrupt):
        coverage_open_ids(plan, empty_state())
    assert plan["epic_triage_meta"]["dismissed_ids"] == []
    assert plan["epic_triage_meta"]["undispositioned_issue_ids"] == []
    assert isinstance(compute_new_issue_ids(plan, empty_state()), set)
    stderr = capsys.readouterr().err
    assert "Plan file repaired" in stderr and "3 dropped" in stderr
    assert "triaged_ids" not in _repair_notice_lines(stderr, tmp_path)

    guarded = tmp_path / "plan.json"
    _write(
        guarded,
        {
            "version": 8,
            "queue_order": [],
            "epic_triage_meta": {"protected_review_issue_ids": [{}]},
        },
    )
    assert protection_state(load_plan(guarded)).corrupt is True

def test_one_junk_skip_value_costs_one_entry_not_the_whole_plan(
    tmp_path, capsys
) -> None:
    """F2: ``skipped`` was the only value map with no entry repair.

    ``validate_plan`` rejects a non-object skip value, and a rejected plan is
    discarded wholesale, so ``skipped: {"b": "junk"}`` used to cost the queue
    and the clusters. Now it costs exactly one entry — the same as the
    identical corruption in ``clusters``/``superseded``.
    """
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "queue_order": ["a"],
            "clusters": {"c": {"issue_ids": ["a"]}},
            "skipped": {"b": "junk"},
        },
    )

    status = resolve_plan_load_status(path)

    assert not status.degraded
    assert status.recovery is None
    assert status.plan is not None
    assert status.plan["queue_order"] == ["a"]
    assert status.plan["clusters"]["c"]["issue_ids"] == ["a"]
    assert status.plan["skipped"] == {}
    err = capsys.readouterr().err
    assert "Plan file repaired" in err and "1 dropped" in err
    # Anti-leak: document-controlled key names never reach the log channel.
    assert "skipped" not in _repair_notice_lines(err, tmp_path)

def test_non_object_action_steps_are_dropped_and_reported(tmp_path, capsys) -> None:
    """F7: a number in ``action_steps`` crashed every step renderer.

    ``print_step`` (``plan cluster show``) and the next/dashboard views call
    ``step.get(...)`` on each entry, so the entry is dropped at the load choke
    point. Legacy *text* steps are kept: the v7→v8 ladder converts them to
    ``{"title": ...}`` after this normalizer runs.
    """
    path = tmp_path / "plan.json"
    _write(
        path,
        {
            "version": 8,
            "clusters": {
                "c": {
                    "name": "c",
                    "issue_ids": [],
                    "action_steps": [5, None, True, {"title": "kept"}, "legacy text"],
                }
            },
        },
    )

    plan = load_plan(path)

    steps = plan["clusters"]["c"]["action_steps"]
    assert steps == [{"title": "kept"}, {"title": "legacy text"}]
    assert all(step.get("title") for step in steps)
    # Same vacuity guard as the triage-meta pin: the preservation path
    # (which embeds this test's name) is stripped inside the notice lines
    # before asserting on them.
    err = capsys.readouterr().err
    assert "Plan file repaired" in err and "1 dropped" in err
    assert "action_steps" not in _repair_notice_lines(err, tmp_path)

def test_unreadable_version_field_does_not_kill_the_load(tmp_path, capsys) -> None:
    """F8: the version is compared *before* normalisation.

    ``version = data.get("version", 1)`` then ``version > PLAN_VERSION`` raised
    ``TypeError`` for a numeric string or ``null``, and ``TypeError`` is not in
    ``PLAN_LOAD_EXCEPTIONS``: neither the ``.bak`` fallback nor the degraded
    path could run, so a hand-edited version field made every plan command
    die with a raw traceback. A numeric string is read as the number it
    spells; anything else is reported and upgraded rather than assumed.
    """
    path = tmp_path / "plan.json"

    _write(path, {"version": "8", "queue_order": ["a"]})
    plan = load_plan(path)
    assert plan["version"] == 8
    assert "Warning" not in capsys.readouterr().err

    _write(path, {"version": "99", "queue_order": ["a"]})
    assert load_plan(path)["version"] == 8
    assert "99" in capsys.readouterr().err

    _write(path, {"version": None, "queue_order": ["a"]})
    plan = load_plan(path)
    assert plan["version"] == 8
    assert "not a number" in capsys.readouterr().err


def test_newer_plan_warns_at_load_and_refuses_to_save(tmp_path, capsys) -> None:
    """A newer plan must not be downgraded into a current-version file.

    ``upgrade_plan_to_v8`` stamped ``version = 8`` over whatever the file
    declared, so a v99 plan loaded with one warning and then — on the first
    write — was PERSISTED as a v8 document: the downgrade the load path warned
    about became permanent on disk, every later run treated the file as one
    this build fully understands, and the warning never fired again.  The
    state layer refused the same write (``_forward_incompatible``); the plan
    write door now does too.
    """
    path = tmp_path / "plan.json"
    _write(path, {"version": 99, "queue_order": ["a"], "future_field": {"kept": True}})

    plan = load_plan(path)

    assert plan["version"] == PLAN_VERSION
    assert "99" in capsys.readouterr().err
    assert json.loads(path.read_text())["version"] == 99

    with pytest.raises(ValueError, match="newer amussis version"):
        save_plan(plan, path)
    on_disk = json.loads(path.read_text())
    assert on_disk["version"] == 99
    assert on_disk["future_field"] == {"kept": True}


def test_save_plan_never_serializes_the_runtime_marker() -> None:
    """The forward-incompatible marker is runtime-only, stripped on a copy.

    ``mutate_plan`` mutates the loaded document in place and hands the SAME
    object back to ``save_plan``; stripping the marker on the caller's
    document would let one save silently un-mark a plan that came from the
    future (and the next save in the same process would write it as a
    current-version file).  It is removed only from the serialized bytes —
    and the bytes it is stripped from still round-trip as a valid plan
    document, so the marker's presence alone never corrupts a write.
    """
    plan = empty_plan()
    plan["queue_order"] = ["a"]
    plan["_forward_incompatible"] = 99

    serialized = persistence_mod._serialized_plan_bytes(plan)

    on_disk = json.loads(serialized)
    assert "_forward_incompatible" not in on_disk
    assert on_disk["version"] == PLAN_VERSION
    assert plan["_forward_incompatible"] == 99


def test_stale_marker_on_a_current_plan_is_refused_not_silently_stripped(tmp_path) -> None:
    """A current-version plan carrying a stale marker does not get written.

    The marker means "this document came from a file this build does not fully
    understand".  A caller that copies fields out of a future plan into a
    fresh one must not be able to launder the copy into a current-version
    file by passing it through ``save_plan`` — the strip exists so the marker
    never reaches DISK, not so it can be silently discarded from a document
    someone is trying to persist.  Deleting the key is the explicit way to
    say "this document no longer carries the verdict".
    """
    path = tmp_path / "plan.json"
    plan = empty_plan()
    plan["queue_order"] = ["a"]
    plan["_forward_incompatible"] = 12

    with pytest.raises(ValueError, match="file declared version 12"):
        save_plan(plan, path)
    assert not path.exists()
    assert plan["_forward_incompatible"] == 12

    del plan["_forward_incompatible"]
    save_plan(plan, path)
    assert json.loads(path.read_text())["version"] == PLAN_VERSION


def test_mutate_plan_refusal_is_a_command_error(tmp_path) -> None:
    """The plan write door refuses a future plan with the typed error."""
    path = tmp_path / "plan.json"
    _write(path, {"version": 99, "queue_order": ["a"], "future_field": {"kept": True}})
    before = path.read_bytes()

    with pytest.raises(ForwardIncompatibleWriteRefused) as excinfo:
        mutate_plan(lambda plan: plan.__setitem__("queue_order", ["a", "b"]), path)

    error = excinfo.value
    assert isinstance(error, CommandError)
    assert isinstance(error, ValueError)
    assert error.code == "forward-incompatible-write"
    assert error.exit_code == 3
    assert "99" in error.message
    assert path.read_bytes() == before


def test_reset_on_a_newer_plan_keeps_the_marker_and_refuses(tmp_path) -> None:
    """Reset must not drop the verdict that the plan came from the future."""
    from amussis.engine._plan.operations.lifecycle import reset_plan

    path = tmp_path / "plan.json"
    _write(path, {"version": 99, "queue_order": ["a"]})
    plan = load_plan(path)

    reset_plan(plan)

    assert plan["_forward_incompatible"] == 99
    with pytest.raises(ForwardIncompatibleWriteRefused):
        save_plan(plan, path)
    on_disk = json.loads(path.read_text())
    assert on_disk["version"] == 99
    assert on_disk["queue_order"] == ["a"]


def test_mutate_plan_on_a_newer_plan_fails_without_writing(tmp_path, capsys) -> None:
    """The only safe read-modify-write door refuses a future plan cleanly.

    A future-version plan is NOT a degraded load — it parses fine — so the
    quarantine branch does not fire and the mutator runs.  The refusal must
    come from the write, inside the lock, leaving the file byte-identical:
    the same shape as ``mutate_state`` on a forward-incompatible state.
    """
    path = tmp_path / "plan.json"
    _write(path, {"version": 99, "queue_order": ["a"]})

    def _mutate(plan):
        plan["queue_order"] = ["a", "b"]
        return "mutated"

    with pytest.raises(ValueError, match="newer amussis version"):
        mutate_plan(_mutate, path)

    on_disk = json.loads(path.read_text())
    assert on_disk["version"] == 99
    assert on_disk["queue_order"] == ["a"]
