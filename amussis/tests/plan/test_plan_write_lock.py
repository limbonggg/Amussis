"""Plan commands must not lose a concurrent writer's update.

Every production ``save_plan`` under ``app/commands/plan`` that persists a
document loaded earlier has to hold ``plan_lock`` across the read-modify-write.
Without it, two writers interleave as load(A), load(B), save(A), save(B) and
A's whole update disappears — the failure the post-scan reconcile causes in
practice, because it rewrites the same ``plan.json`` after a scan.
"""

from __future__ import annotations

import argparse
import contextvars
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.cluster import ops_manage
from amussis.app.commands.plan.triage.services import default_triage_services
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.app.commands.plan.triage.stages import (
    enrich as enrich_mod,
    observe as observe_mod,
    organize as organize_mod,
    reflect as reflect_mod,
    sense_check as sense_check_mod,
)
from amussis.engine.plan_ops import create_cluster
from amussis.engine.plan_state import (
    empty_plan,
    get_plan_file,
    load_plan,
    plan_lock,
    save_plan,
)


def _cluster_args(name: str) -> argparse.Namespace:
    return argparse.Namespace(
        cluster_name=name,
        description=f"{name} description",
        action=None,
        priority=None,
        steps_file=None,
    )


def test_concurrent_cluster_create_is_not_lost(set_project_root) -> None:
    """A write that lands while a cluster command runs must survive it.

    The other writer holds ``plan_lock`` and has already mutated its in-memory
    copy before the command starts, so it is exactly the interleaving
    load(command) / save(other) / save(command) that drops data when the
    command does not lock.
    """
    plan_path = set_project_root / ".amussis" / "plan.json"
    save_plan(empty_plan(), plan_path)

    other_loaded = threading.Event()
    release_other = threading.Event()
    failures: list[BaseException] = []

    def assert_isolated() -> None:
        assert str(get_plan_file()).startswith(str(set_project_root)), get_plan_file()

    def other_writer() -> None:
        try:
            assert_isolated()
            with plan_lock():
                plan = load_plan()
                create_cluster(plan, "concurrent-b", "from the other writer")
                other_loaded.set()
                release_other.wait(10)
                save_plan(plan)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            failures.append(exc)

    def run_command() -> None:
        try:
            assert_isolated()
            ops_manage._cmd_cluster_create(_cluster_args("fix-naming"))
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            failures.append(exc)

    writer = threading.Thread(
        target=contextvars.copy_context().run, args=(other_writer,), name="other-writer"
    )
    writer.start()
    assert other_loaded.wait(10), "the concurrent writer never took the lock"

    command = threading.Thread(
        target=contextvars.copy_context().run, args=(run_command,), name="cluster-create"
    )
    command.start()
    command.join(1.0)
    release_other.set()
    writer.join(10)
    command.join(10)

    assert not failures, failures
    assert not writer.is_alive() and not command.is_alive()

    final = load_plan()
    assert set(final["clusters"]) == {"fix-naming", "concurrent-b"}, (
        "a concurrent writer's cluster was lost: "
        f"{sorted(final['clusters'])}"
    )


class _RecordingLock:
    """Context manager that records every entry into and release of the plan lock."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    def __enter__(self) -> None:
        self._events.append("enter")

    def __exit__(self, *_exc_info: object) -> bool:
        self._events.append("exit")
        return False


def _recording_services(plan: dict, events: list[str]):
    return replace(
        default_triage_services(),
        command_runtime=lambda _args: SimpleNamespace(state={}),
        load_plan=lambda: plan,
        save_plan=lambda _plan: None,
        append_log_entry=lambda *_args, **_kwargs: None,
        plan_lock=lambda: _RecordingLock(events),
    )


def _run_observe(args, services):
    observe_mod.cmd_stage_observe(
        args, services=services, has_triage_in_queue_fn=lambda _plan: True
    )


_STAGE_ENTRIES = [
    ("observe", _run_observe),
    ("reflect", lambda args, services: reflect_mod.cmd_stage_reflect(args, services=services)),
    ("organize", lambda args, services: organize_mod.cmd_stage_organize(args, services=services)),
    ("enrich", lambda args, services: enrich_mod.cmd_stage_enrich(args, services=services)),
    (
        "sense-check",
        lambda args, services: sense_check_mod.cmd_stage_sense_check(args, services=services),
    ),
]


@pytest.mark.parametrize(("stage", "run"), _STAGE_ENTRIES, ids=[name for name, _ in _STAGE_ENTRIES])
def test_stage_entry_point_holds_the_plan_lock_once(stage, run) -> None:
    """Each stage command wraps its load-mutate-save in exactly one lock.

    Exactly one matters as much as at least one: ``flock`` is not reentrant, so
    a second acquisition from inside the first would block until the 30 s
    timeout instead of completing.

    The shortest path through every entry point now ends in a RAISED gate
    refusal rather than a printed line and a return: an empty queue refuses
    reflect/organize/enrich/sense-check ("No planning stages in the queue —
    nothing to X."), and observe refuses on the strategize predecessor gate.
    Both refusals are raised *inside* the entry point's ``plan_lock_scope``
    (``stages/observe.py:_observe_stage_locked``, ``stages/reflect.py:318``,
    ``stages/organize.py:201``, ``stages/enrich.py:228``,
    ``stages/sense_check.py:170``), so the invariant is the same and stricter:
    one enter, one release — a refusal that escaped the locked region holding
    the lock would show up here as a missing ``exit``.
    """
    plan = empty_plan()
    events: list[str] = []
    services = _recording_services(plan, events)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        run(argparse.Namespace(report=None, attestation=None), services)

    assert excinfo.value.exit_code == 3, f"{stage} refused on the wrong channel"
    assert events == ["enter", "exit"], (
        f"{stage} took the plan lock {events.count('enter')} time(s) and released it "
        f"{events.count('exit')} time(s): {events}"
    )


@pytest.mark.parametrize(
    ("refuses", "expected"),
    [
        (False, [("lock", 1), ("record", 1), ("pr_body", 0)]),
        (True, [("lock", 1), ("record", 1)]),
    ],
    ids=["recorded", "nothing-to-record"],
)
def test_commit_log_record_locks_its_read_modify_write(monkeypatch, refuses, expected) -> None:
    """``record`` loads, mutates and saves the plan, so it must hold the lock.

    The PR body push shells out to ``gh``, so it runs only when the
    operator asked for it (``--update-pr``), after the lock is released,
    and only after a record was actually written: the record handler
    raises on every refusal, so the dispatcher keys the push off control
    flow reaching past the lock, never off a return value.
    """
    from amussis.app.commands.plan.commit_log import dispatch as commit_log_mod

    depth = 0
    seen: list[tuple[str, int]] = []

    class _DepthLock:
        def __enter__(self) -> None:
            nonlocal depth
            depth += 1
            seen.append(("lock", depth))

        def __exit__(self, *_exc_info: object) -> bool:
            nonlocal depth
            depth -= 1
            return False

    def record(_args, _plan) -> None:
        seen.append(("record", depth))
        if refuses:
            raise RuntimeError("nothing to record")

    def pr_body(_plan) -> None:
        seen.append(("pr_body", depth))

    monkeypatch.setattr(commit_log_mod, "plan_lock", _DepthLock)
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "load_plan", empty_plan)
    monkeypatch.setattr(commit_log_mod, "_cmd_commit_log_record", record)
    monkeypatch.setattr(commit_log_mod, "_maybe_update_pr_body", pr_body)

    if refuses:
        with pytest.raises(RuntimeError, match="nothing to record"):
            commit_log_mod.cmd_commit_log_dispatch(
                argparse.Namespace(commit_log_action="record")
            )
    else:
        commit_log_mod.cmd_commit_log_dispatch(
            argparse.Namespace(commit_log_action="record", update_pr=True)
        )

    assert seen == expected
    assert depth == 0, "the dispatcher left the plan lock held"
