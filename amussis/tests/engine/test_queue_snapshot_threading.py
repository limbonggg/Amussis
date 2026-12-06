"""One queue snapshot per invocation: the canonical snapshot is threaded.

Before the threading fix, ``generate_plan_md`` built six identical
``QueueSnapshot`` partitions sets per render and ``next`` built three. These
tests pin the single-build contract: exactly one partition build per
invocation, the same object reaching every consumer, and byte-identical
output whether consumers share the snapshot or rebuild it.
"""

from __future__ import annotations

import argparse

import pytest

from amussis.app.commands.helpers.queue_progress import plan_aware_queue_breakdown
from amussis.app.commands.next.queue_flow import QueueRenderDeps, build_and_render_queue
from amussis.base.config import ConfigView
from amussis.engine._work_queue import context as context_mod
from amussis.engine._work_queue import selection as selection_mod
from amussis.engine._work_queue import snapshot as snapshot_mod
from amussis.engine.planning import generate_plan_md
from amussis.engine._work_queue.plan_policy import build_execution_queue


def _issue(
    issue_id: str,
    *,
    file: str = "src/a.py",
    tier: int = 1,
    detector: str = "unused",
    status: str = "open",
) -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "tier": tier,
        "confidence": "high",
        "summary": f"summary for {issue_id}",
        "status": status,
        "detail": {},
    }


def _state() -> dict:
    issues = {}
    for index in range(12):
        issue_id = f"unused::src/mod_{index}.py::x"
        issues[issue_id] = _issue(
            issue_id,
            file=f"src/mod_{index}.py",
            tier=1 + (index % 3),
        )
    return {
        "issues": issues,
        "stats": {"open": 12, "fixed": 1, "wontfix": 0, "auto_resolved": 0},
        "dimension_scores": {
            "Naming quality": {
                "score": 84.0,
                "strict": 84.0,
                "checks": 10,
                "failing": 2,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            }
        },
        "subjective_assessments": {
            "naming_quality": {"score": 84.0, "needs_review_refresh": True},
        },
        "subjective_integrity": {"target_score": 85.0},
        "scan_count": 3,
    }


def _plan() -> dict:
    return {
        "queue_order": [
            "unused::src/mod_0.py::x",
            "unused::src/mod_1.py::x",
        ],
        "skipped": {"unused::src/mod_2.py::x": {"kind": "temporary"}},
        "clusters": {
            "shared": {
                "name": "shared",
                "auto": False,
                "issue_ids": ["unused::src/mod_3.py::x", "unused::src/mod_4.py::x"],
            },
        },
        "plan_start_scores": {"strict": 80.0},
        "refresh_state": {"lifecycle_phase": "execute"},
        "active_cluster": None,
    }


@pytest.fixture
def partition_build_count(monkeypatch):
    """Count every canonical snapshot partition build in the process."""
    count = 0
    original = snapshot_mod._build_item_partitions

    def wrapper(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(snapshot_mod, "_build_item_partitions", wrapper)

    def read() -> int:
        return count

    return read


@pytest.fixture
def selection_rebuild_count(monkeypatch):
    """Count fresh snapshot builds inside queue selection."""
    count = 0
    original = selection_mod.build_queue_snapshot

    def wrapper(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(selection_mod, "build_queue_snapshot", wrapper)

    def read() -> int:
        return count

    return read


def _next_args(**overrides) -> argparse.Namespace:
    base = {
        "count": 1,
        "scope": None,
        "status": "open",
        "group": "item",
        "explain": False,
        "cluster": None,
        "include_skipped": False,
        "output": None,
        "format": "terminal",
    }
    base.update(overrides)
    return argparse.Namespace(**base)


class TestSingleSnapshotPerInvocation:
    def test_generate_plan_md_builds_one_snapshot(
        self, partition_build_count, selection_rebuild_count
    ):
        state, plan = _state(), _plan()

        md = generate_plan_md(state, plan)

        assert partition_build_count() == 1
        assert selection_rebuild_count() == 0
        assert "Amussis Plan" in md

    def test_generate_plan_md_without_plan_builds_one_snapshot(
        self, partition_build_count
    ):
        state = _state()
        empty_plan = {"queue_order": [], "skipped": {}, "clusters": {}}

        generate_plan_md(state, empty_plan)

        assert partition_build_count() == 1

    def test_next_invocation_builds_one_snapshot(
        self, partition_build_count, capsys
    ):
        state, plan = _state(), _plan()
        deps = QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda *_a, **_k: None,
        )

        build_and_render_queue(_next_args(), state, ConfigView.from_mapping({}), deps=deps)
        capsys.readouterr()

        assert partition_build_count() == 1

    def test_next_explain_invocation_builds_one_snapshot(
        self, partition_build_count, capsys
    ):
        state, plan = _state(), _plan()
        deps = QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda *_a, **_k: None,
        )

        build_and_render_queue(
            _next_args(explain=True), state, ConfigView.from_mapping({}), deps=deps
        )
        capsys.readouterr()

        assert partition_build_count() == 1

    def test_breakdown_builds_one_snapshot_without_context(
        self, partition_build_count
    ):
        state, plan = _state(), _plan()

        plan_aware_queue_breakdown(state, plan)

        assert partition_build_count() == 1

    def test_breakdown_reuses_threaded_context(
        self, partition_build_count, monkeypatch
    ):
        state, plan = _state(), _plan()
        ctx = context_mod.queue_context(state, plan=plan)
        builds_after_context = partition_build_count()

        plan_aware_queue_breakdown(state, plan, context=ctx)

        assert partition_build_count() == builds_after_context


class TestSharedSnapshotIdentity:
    def test_every_consumer_sees_the_same_snapshot_object(self, monkeypatch):
        state, plan = _state(), _plan()
        built: list = []
        original_build = context_mod.build_queue_snapshot

        def recording_build(*args, **kwargs):
            snapshot = original_build(*args, **kwargs)
            built.append(snapshot)
            return snapshot

        monkeypatch.setattr(context_mod, "build_queue_snapshot", recording_build)

        seen: list = []
        original_for_visibility = selection_mod.items_for_visibility

        def recording_for_visibility(*, snapshot, visibility):
            seen.append(snapshot)
            return original_for_visibility(snapshot=snapshot, visibility=visibility)

        monkeypatch.setattr(
            selection_mod, "items_for_visibility", recording_for_visibility
        )

        generate_plan_md(state, plan)

        assert len(built) == 1
        assert seen, "plan render must consume snapshot partitions"
        assert all(snapshot is built[0] for snapshot in seen)


class TestRebuildEquivalence:
    def test_plan_markdown_identical_when_consumers_rebuild(self, monkeypatch):
        """Threading one snapshot renders byte-identical markdown.

        Forcing ``_context_snapshot_matches`` off reproduces the pre-threading
        behavior — every queue build re-derives its own partitions — so the
        two outputs must agree byte for byte.
        """
        state, plan = _state(), _plan()
        threaded = generate_plan_md(state, plan)

        monkeypatch.setattr(
            selection_mod, "_context_snapshot_matches", lambda *_a, **_k: False
        )
        rebuilt = generate_plan_md(state, plan)

        assert rebuilt == threaded

    def test_scoped_queue_rebuilds_instead_of_reusing_unscoped(self, monkeypatch):
        """A scoped view must not inherit an unscoped context snapshot."""
        state = _state()
        ctx = context_mod.queue_context(state, plan=None)
        from amussis.engine._work_queue.core import QueueBuildOptions

        scoped = build_execution_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                scope="src/mod_0.py",
                context=ctx,
            ),
        )
        reference = build_execution_queue(
            state,
            options=QueueBuildOptions(
                count=None,
                status="open",
                include_subjective=True,
                scope="src/mod_0.py",
                plan=None,
            ),
        )

        scoped_ids = [item["id"] for item in scoped["items"]]
        reference_ids = [item["id"] for item in reference["items"]]
        assert scoped_ids == reference_ids
        assert scoped_ids, "scope filter must keep matching items"
        assert all("mod_0" in item_id for item_id in scoped_ids)


class TestProvenanceGuard:
    def test_duck_typed_context_falls_back_to_rebuild(self, monkeypatch):
        """A context without provenance never supplies the selection snapshot."""
        from types import SimpleNamespace

        state, plan = _state(), _plan()
        real_ctx = context_mod.queue_context(state, plan=plan)
        stand_in = SimpleNamespace(
            plan=real_ctx.plan,
            target_strict=real_ctx.target_strict,
            snapshot=SimpleNamespace(execution_items=(), backlog_items=()),
        )
        from amussis.engine._work_queue.core import QueueBuildOptions

        rebuilt: list = []
        original_build = selection_mod.build_queue_snapshot

        def recording_build(*args, **kwargs):
            rebuilt.append(1)
            return original_build(*args, **kwargs)

        monkeypatch.setattr(selection_mod, "build_queue_snapshot", recording_build)

        build_execution_queue(
            state,
            options=QueueBuildOptions(count=None, status="open", context=stand_in),
        )

        assert rebuilt, "stand-in context must trigger the historical rebuild"
