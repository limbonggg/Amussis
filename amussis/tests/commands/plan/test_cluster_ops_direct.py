"""Direct tests for plan cluster operation helper modules."""

from __future__ import annotations

import argparse
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.cluster.dispatch as cluster_dispatch_mod
import amussis.app.commands.plan.cluster.ops_display as cluster_display_mod
import amussis.app.commands.plan.cluster.ops_manage as cluster_manage_mod
import amussis.app.commands.plan.cluster.ops_reorder as cluster_reorder_mod
import amussis.app.commands.plan.cluster.steps as cluster_steps_mod
import amussis.app.commands.plan.cluster.update as cluster_update_mod
import amussis.app.commands.plan.cluster.update_flow as cluster_update_flow_mod
import amussis.app.commands.plan.override.plan_verbs as override_misc_mod
from amussis.base.exception_sets import CommandError, EXIT_USAGE, UsageError


def test_cluster_steps_print_step_variants(capsys) -> None:
    cluster_steps_mod.print_step(
        1,
        {"title": "Structured", "detail": "line one\nline two", "issue_refs": ["x", "y"]},
        colorize_fn=lambda text, _tone: text,
    )
    cluster_steps_mod.print_step(
        2,
        {"title": "Done step", "done": True},
        colorize_fn=lambda text, _tone: text,
    )
    out = capsys.readouterr().out
    assert "1. [ ] Structured" in out
    assert "line one" in out
    assert "Refs: x, y" in out
    assert "2. [x] Done step" in out


def test_build_request_rejects_update_title_without_update_step() -> None:
    args = argparse.Namespace(
        cluster_name="alpha",
        description=None,
        steps=None,
        steps_file=None,
        add_step=None,
        update_title="rename step",
        detail=None,
        update_step=None,
        remove_step=None,
        done_step=None,
        undone_step=None,
        priority=None,
        effort=None,
        depends_on=None,
        issue_refs=None,
    )

    with pytest.raises(CommandError, match="--update-title requires --update-step"):
        cluster_update_flow_mod.build_request(args)


def test_build_request_rejects_orphan_step_metadata_flags() -> None:
    args = argparse.Namespace(
        cluster_name="alpha",
        description=None,
        steps=None,
        steps_file=None,
        add_step=None,
        update_title=None,
        detail="extra detail",
        update_step=None,
        remove_step=None,
        done_step=None,
        undone_step=None,
        priority=None,
        effort="small",
        depends_on=None,
        issue_refs=["review::a::b"],
    )

    with pytest.raises(
        CommandError,
        match="--detail, --effort, and --issue-refs require --add-step or --update-step",
    ):
        cluster_update_flow_mod.build_request(args)


def test_cluster_display_helpers_and_renderers(monkeypatch, capsys) -> None:
    plan = {
        "active_cluster": "alpha",
        "queue_order": ["i1", "i2"],
        "clusters": {
            "alpha": {
                "description": "Primary",
                "action": "amussis plan resolve alpha",
                "priority": 1,
                "issue_ids": ["i1"],
                "action_steps": [{"title": "Do work", "issue_refs": ["i1"]}],
            },
            "beta": {"issue_ids": ["i2"], "description": "Secondary", "priority": 2, "auto": True},
        },
    }

    monkeypatch.setattr(cluster_display_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        cluster_display_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(
            state={
                "issues": {
                    "i1": {
                        "file": "src/a.py",
                        "detail": {"lines": [3, 7]},
                        "summary": "Issue summary",
                    }
                }
            }
        ),
    )

    cluster_display_mod._cmd_cluster_show(argparse.Namespace(cluster_name="alpha"))
    out_show = capsys.readouterr().out
    assert "Cluster: alpha" in out_show
    assert "Members (1): i1" in out_show

    cluster_display_mod._cmd_cluster_list(
        argparse.Namespace(verbose=True, missing_steps=False)
    )
    out_list = capsys.readouterr().out
    assert "2 clusters" in out_list
    assert "alpha" in out_list
    assert "beta" in out_list

    sorted_clusters, pos_map = cluster_display_mod._sorted_clusters_by_queue_pos(
        plan["clusters"],
        plan["queue_order"],
    )
    assert [name for name, _ in sorted_clusters] == ["alpha", "beta"]
    assert pos_map["alpha"] == 0


def test_cluster_manage_create_export_import_merge(monkeypatch, tmp_path, capsys) -> None:
    plan = {"clusters": {}, "queue_order": []}

    def _create(plan_data, name, description, action=None):
        cluster = {
            "issue_ids": [],
            "description": description,
            "action": action,
        }
        plan_data.setdefault("clusters", {})[name] = cluster
        return cluster

    monkeypatch.setattr(cluster_manage_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(cluster_manage_mod, "create_cluster", _create)
    monkeypatch.setattr(cluster_manage_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(cluster_manage_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(cluster_manage_mod, "parse_steps_file", lambda _text: [{"title": "step"}])
    monkeypatch.setattr(
        cluster_manage_mod,
        "_import_yaml_module",
        lambda: SimpleNamespace(
            dump=lambda data, **_kwargs: (
                "clusters:\n"
                f"- name: {data['clusters'][0]['name']}\n"
            ),
            safe_load=lambda _text: {
                "clusters": [
                    {
                        "name": "new-cluster",
                        "description": "imported",
                        "steps": [{"title": "first"}],
                    }
                ]
            },
        ),
    )

    steps_file = tmp_path / "steps.txt"
    steps_file.write_text("1. step\n", encoding="utf-8")

    cluster_manage_mod._cmd_cluster_create(
        argparse.Namespace(
            cluster_name="alpha",
            description="desc",
            action="do",
            priority=3,
            steps_file=str(steps_file),
        )
    )
    out_create = capsys.readouterr().out
    assert "Created cluster: alpha" in out_create
    assert plan["clusters"]["alpha"]["priority"] == 3
    assert plan["clusters"]["alpha"]["action_steps"] == [{"title": "step"}]

    plan["clusters"]["alpha"]["action_steps"] = [{"title": "A"}]
    cluster_manage_mod._cmd_cluster_export(
        argparse.Namespace(cluster_name="alpha", export_format="yaml")
    )
    out_export = capsys.readouterr().out
    assert "clusters:" in out_export
    assert "name: alpha" in out_export

    import_file = tmp_path / "clusters.yaml"
    import_file.write_text(
        "clusters:\n"
        "  - name: new-cluster\n"
        "    description: imported\n"
        "    steps:\n"
        "      - title: first\n",
        encoding="utf-8",
    )
    cluster_manage_mod._cmd_cluster_import(
        argparse.Namespace(file=str(import_file), dry_run=True)
    )
    out_import = capsys.readouterr().out
    assert "[CREATE] new-cluster" in out_import

    monkeypatch.setattr(
        cluster_manage_mod,
        "merge_clusters",
        lambda _plan, _source, _target: (2, ["i1", "i2"]),
    )
    cluster_manage_mod._cmd_cluster_merge(
        argparse.Namespace(source="alpha", target="beta")
    )
    out_merge = capsys.readouterr().out
    assert "Merged cluster 'alpha' into 'beta'" in out_merge


def test_cluster_manage_yaml_dependency_hint(monkeypatch, tmp_path, capsys):
    """A missing PyYAML is a refusal (exit 2), not prose on stdout.

    The hint used to be printed to stdout and the command exited 0, so
    ``plan cluster export x --format yaml > x.yaml`` wrote the error text into
    the YAML file and reported success.
    """
    plan = {
        "clusters": {
            "alpha": {
                "action_steps": [{"title": "A"}],
            }
        }
    }
    monkeypatch.setattr(cluster_manage_mod, "load_plan", lambda: plan)
    monkeypatch.setitem(sys.modules, "yaml", None)

    with pytest.raises(UsageError) as excinfo:
        cluster_manage_mod._cmd_cluster_export(
            argparse.Namespace(cluster_name="alpha", export_format="yaml")
        )
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "requires PyYAML" in excinfo.value.message
    assert "amussis[plan-yaml]" in excinfo.value.message
    assert capsys.readouterr().out == ""

    import_file = tmp_path / "clusters.yaml"
    import_file.write_text("clusters: []\n", encoding="utf-8")
    with pytest.raises(UsageError) as excinfo:
        cluster_manage_mod._cmd_cluster_import(
            argparse.Namespace(file=str(import_file), dry_run=True)
        )
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "requires PyYAML" in excinfo.value.message
    assert "amussis[plan-yaml]" in excinfo.value.message
    assert capsys.readouterr().out == ""


def test_cluster_reorder_item_position_and_whole_cluster_paths(monkeypatch, capsys) -> None:
    no_move = cluster_reorder_mod._resolve_item_position(
        "top",
        None,
        ["i1"],
        ["i1", "i2"],
        {"i1", "i2"},
        "alpha",
        state={},
        plan={},
    )
    assert no_move is None
    assert "Already at the top" in capsys.readouterr().out

    with pytest.raises(UsageError, match="Invalid offset"):
        cluster_reorder_mod._resolve_item_position(
            "up",
            "oops",
            ["i1"],
            ["i1", "i2"],
            {"i1", "i2"},
            "alpha",
            state={},
            plan={},
        )

    valid_offset = cluster_reorder_mod._resolve_item_position(
        "down",
        "3",
        ["i1"],
        ["i1", "i2"],
        {"i1", "i2"},
        "alpha",
        state={},
        plan={},
    )
    assert valid_offset == ("after", "i2", None)

    at_bottom = cluster_reorder_mod._resolve_item_position(
        "down",
        "1",
        ["i2"],
        ["i1", "i2"],
        {"i1", "i2"},
        "alpha",
        state={},
        plan={},
    )
    assert at_bottom is None
    assert "Already at the bottom" in capsys.readouterr().out

    interleaved = cluster_reorder_mod._resolve_item_position(
        "up",
        "1",
        ["i2"],
        ["i1", "i2"],
        {"i1", "i2"},
        "alpha",
        state={},
        plan={},
    )
    assert interleaved == ("before", "i1", None)

    block = cluster_reorder_mod._resolve_item_position(
        "down",
        "1",
        ["X", "Y"],
        ["X", "Y", "B"],
        {"X", "Y", "B"},
        "alpha",
        state={},
        plan={},
    )
    assert block == ("after", "B", None)

    with pytest.raises(UsageError, match=r"must be >= 1"):
        cluster_reorder_mod._resolve_item_position(
            "up",
            "-1",
            ["i1"],
            ["i1", "i2"],
            {"i1", "i2"},
            "alpha",
            state={},
            plan={},
        )

    all_matched = cluster_reorder_mod._resolve_item_position(
        "up",
        "1",
        ["i1", "i2"],
        ["i1", "i2"],
        {"i1", "i2"},
        "alpha",
        state={},
        plan={},
    )
    assert all_matched is None
    assert "Already at the cluster boundary." in capsys.readouterr().out

    plan = {
        "queue_order": ["i1", "i2"],
        "clusters": {
            "alpha": {"issue_ids": ["i1"]},
            "beta": {"issue_ids": ["i2"]},
        },
    }
    monkeypatch.setattr(cluster_reorder_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(cluster_reorder_mod, "resolve_target", lambda _p, t, _pos: t)
    monkeypatch.setattr(cluster_reorder_mod, "move_items", lambda _p, items, *_a, **_k: len(items))
    monkeypatch.setattr(cluster_reorder_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(cluster_reorder_mod, "save_plan", lambda *_a, **_k: None)

    cluster_reorder_mod._cmd_cluster_reorder(
        argparse.Namespace(
            cluster_names="alpha,beta",
            cluster_name="",
            position="top",
            target=None,
            item_pattern=None,
        )
    )
    out_whole = capsys.readouterr().out
    assert "Moved cluster(s) alpha, beta" in out_whole

    with pytest.raises(UsageError, match="requires exactly one cluster name"):
        cluster_reorder_mod._cmd_cluster_reorder(
            argparse.Namespace(
                cluster_names="alpha,beta",
                cluster_name="",
                position="top",
                target=None,
                item_pattern="i1",
            )
        )
    assert capsys.readouterr().out == ""


def test_cluster_dispatch_suggest_close_matches_supports_hash_and_slug(monkeypatch, capsys) -> None:
    monkeypatch.setattr(cluster_dispatch_mod, "colorize", lambda text, _tone, **_kw: text)
    state = {
        "issues": {
            "review::src/a.py::timing_attack::f41b3eb7": {},
            "review::src/b.py::naming_issue::c1d2e3f4": {},
        }
    }
    plan = {
        "queue_order": ["review::src/c.py::other_issue::11111111"],
        "clusters": {"alpha": {"issue_ids": ["review::src/d.py::sluggy::22222222"]}},
    }

    cluster_dispatch_mod._suggest_close_matches(
        state,
        plan,
        ["f41b3eb7", "review::src/a.py::timing_attack"],
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "match by hash suffix alone: f41b3eb7" in captured.err
    assert "review::src/a.py::timing_attack::f41b3eb7" in captured.err


def test_cluster_update_direct_paths(capsys) -> None:
    plan = {
        "clusters": {
            "alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]},
            "beta": {"issue_ids": []},
        }
    }
    saved: list[dict] = []

    args = argparse.Namespace(
        cluster_name="alpha",
        description="updated",
        steps=None,
        steps_file=None,
        add_step="two",
        detail="detail",
        update_step=None,
        remove_step=None,
        done_step=1,
        undone_step=None,
        priority=1,
        effort="small",
        depends_on=["beta"],
        issue_refs=["i1"],
    )
    services = cluster_update_flow_mod.ClusterUpdateServices(
        load_plan_fn=lambda: plan,
        save_plan_fn=lambda payload: saved.append(payload),
        append_log_entry_fn=lambda *_a, **_k: None,
        parse_steps_file_fn=lambda _text: [],
        normalize_step_fn=lambda step: {"title": str(step)},
        step_summary_fn=lambda step: str(step),
        utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
        colorize_fn=lambda text, _tone: text,
    )
    cluster_update_mod.cmd_cluster_update(
        args,
        services=services,
        plan_lock_fn=lambda: nullcontext(),
    )
    out = capsys.readouterr().out
    assert "Updated cluster: alpha" in out
    cluster = plan["clusters"]["alpha"]
    assert cluster["description"] == "updated"
    assert cluster["priority"] == 1
    assert cluster["depends_on_clusters"] == ["beta"]
    assert cluster["action_steps"][0]["done"] is True
    assert cluster["action_steps"][1]["title"] == "two"
    assert cluster["action_steps"][1]["issue_refs"] == ["i1"]
    assert saved

    no_update_args = argparse.Namespace(
        cluster_name="alpha",
        description=None,
        steps=None,
        steps_file=None,
        add_step=None,
        detail=None,
        update_step=None,
        remove_step=None,
        done_step=None,
        undone_step=None,
        priority=None,
        effort=None,
        depends_on=None,
        issue_refs=None,
    )
    cluster_update_mod.cmd_cluster_update(
        no_update_args,
        services=cluster_update_flow_mod.ClusterUpdateServices(
            load_plan_fn=lambda: plan,
            save_plan_fn=lambda _payload: None,
            append_log_entry_fn=lambda *_a, **_k: None,
            parse_steps_file_fn=lambda _text: [],
            normalize_step_fn=lambda step: {"title": str(step)},
            step_summary_fn=lambda step: str(step),
            utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
            colorize_fn=lambda text, _tone: text,
        ),
        plan_lock_fn=lambda: nullcontext(),
    )
    out2 = capsys.readouterr().out
    assert "Nothing to update" in out2


def test_cluster_update_depends_on_appends_across_calls(capsys) -> None:
    """Repeated --depends-on calls accumulate edges instead of replacing (#675)."""
    plan = {
        "clusters": {
            "mine": {
                "issue_ids": [],
                "action_steps": [],
                "depends_on_clusters": ["cluster-a"],
            },
            "cluster-a": {"issue_ids": []},
            "cluster-b": {"issue_ids": []},
        }
    }
    saved: list[dict] = []

    def _services():
        return cluster_update_flow_mod.ClusterUpdateServices(
            load_plan_fn=lambda: plan,
            save_plan_fn=lambda payload: saved.append(payload),
            append_log_entry_fn=lambda *_a, **_k: None,
            parse_steps_file_fn=lambda _text: [],
            normalize_step_fn=lambda step: {"title": str(step)},
            step_summary_fn=lambda step: str(step),
            utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
            colorize_fn=lambda text, _tone: text,
        )

    args = argparse.Namespace(cluster_name="mine", depends_on=["cluster-b"])
    cluster_update_mod.cmd_cluster_update(
        args,
        services=_services(),
        plan_lock_fn=lambda: nullcontext(),
    )
    assert plan["clusters"]["mine"]["depends_on_clusters"] == ["cluster-a", "cluster-b"]

    cluster_update_mod.cmd_cluster_update(
        args,
        services=_services(),
        plan_lock_fn=lambda: nullcontext(),
    )
    assert plan["clusters"]["mine"]["depends_on_clusters"] == ["cluster-a", "cluster-b"]


def test_cluster_update_clears_dependencies(capsys) -> None:
    plan = {
        "clusters": {
            "alpha": {
                "issue_ids": [],
                "action_steps": [],
                "depends_on_clusters": ["beta"],
            },
            "beta": {"issue_ids": []},
        }
    }
    saved: list[dict] = []
    args = argparse.Namespace(cluster_name="alpha", clear_depends_on=True)
    services = cluster_update_flow_mod.ClusterUpdateServices(
        load_plan_fn=lambda: plan,
        save_plan_fn=lambda payload: saved.append(payload),
        append_log_entry_fn=lambda *_a, **_k: None,
        parse_steps_file_fn=lambda _text: [],
        normalize_step_fn=lambda step: {"title": str(step)},
        step_summary_fn=lambda step: str(step),
        utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
        colorize_fn=lambda text, _tone: text,
    )

    cluster_update_mod.cmd_cluster_update(
        args,
        services=services,
        plan_lock_fn=lambda: nullcontext(),
    )

    assert plan["clusters"]["alpha"]["depends_on_clusters"] == []
    assert saved == [plan]
    assert "Dependencies cleared." in capsys.readouterr().out


def test_cluster_update_steps_file_parse_failure_raises_command_error(tmp_path) -> None:
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": []}}}
    steps_file = tmp_path / "steps.md"
    steps_file.write_text("1. bad step", encoding="utf-8")

    args = argparse.Namespace(
        cluster_name="alpha",
        description=None,
        steps=None,
        steps_file=str(steps_file),
        add_step=None,
        detail=None,
        update_step=None,
        remove_step=None,
        done_step=None,
        undone_step=None,
        priority=None,
        effort=None,
        depends_on=None,
        issue_refs=None,
    )
    services = cluster_update_flow_mod.ClusterUpdateServices(
        load_plan_fn=lambda: plan,
        save_plan_fn=lambda _payload: None,
        append_log_entry_fn=lambda *_a, **_k: None,
        parse_steps_file_fn=lambda _text: (_ for _ in ()).throw(ValueError("invalid format")),
        normalize_step_fn=lambda step: {"title": str(step)},
        step_summary_fn=lambda step: str(step),
        utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
        colorize_fn=lambda text, _tone: text,
    )

    with pytest.raises(CommandError, match="failed to load steps file"):
        cluster_update_mod.cmd_cluster_update(
            args,
            services=services,
            plan_lock_fn=lambda: nullcontext(),
        )


def _update_args(**overrides) -> argparse.Namespace:
    base = {
        "cluster_name": "alpha",
        "description": None,
        "steps": None,
        "steps_file": None,
        "add_step": None,
        "update_title": None,
        "detail": None,
        "update_step": None,
        "remove_step": None,
        "done_step": None,
        "undone_step": None,
        "priority": None,
        "effort": None,
        "depends_on": None,
        "clear_depends_on": False,
        "issue_refs": None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _update_services(plan: dict) -> cluster_update_flow_mod.ClusterUpdateServices:
    return cluster_update_flow_mod.ClusterUpdateServices(
        load_plan_fn=lambda: plan,
        save_plan_fn=lambda _payload: None,
        append_log_entry_fn=lambda *_a, **_k: None,
        parse_steps_file_fn=lambda _text: [],
        normalize_step_fn=lambda step: {"title": str(step)},
        step_summary_fn=lambda step: str(step),
        utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
        colorize_fn=lambda text, _tone: text,
    )


def test_missing_named_cluster_raises_usage_error(monkeypatch, capsys) -> None:
    """A user-named cluster that does not exist is a usage refusal: UsageError
    (exit 2 via the cli funnel) with the message on stderr, not a printed note
    on stdout followed by exit 0."""
    plan = {"clusters": {"alpha": {"issue_ids": []}}}
    monkeypatch.setattr(cluster_display_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(cluster_manage_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(cluster_reorder_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda: plan)

    refusal_calls = [
        lambda: cluster_display_mod._cmd_cluster_show(
            argparse.Namespace(cluster_name="ghost")
        ),
        lambda: cluster_manage_mod._cmd_cluster_export(
            argparse.Namespace(cluster_name="ghost", export_format="text")
        ),
        lambda: cluster_manage_mod._delete_cluster_locked(
            argparse.Namespace(cluster_name="ghost")
        ),
        lambda: cluster_manage_mod._merge_clusters_locked(
            argparse.Namespace(source="ghost", target="alpha")
        ),
        lambda: cluster_reorder_mod._reorder_clusters_locked(
            argparse.Namespace(
                cluster_names="ghost",
                cluster_name="",
                position="top",
                target=None,
                item_pattern=None,
            )
        ),
        lambda: override_misc_mod._focus_locked(
            argparse.Namespace(clear=False, cluster_name="ghost")
        ),
        lambda: cluster_update_flow_mod.run_cluster_update_locked(
            cluster_update_flow_mod.build_request(
                _update_args(cluster_name="ghost", description="d")
            ),
            services=_update_services(plan),
        ),
    ]
    for call in refusal_calls:
        with pytest.raises(UsageError, match="does not exist") as excinfo:
            call()
        assert excinfo.value.exit_code == EXIT_USAGE
        assert capsys.readouterr().out == ""


def test_cluster_update_input_errors_raise_usage_error(capsys) -> None:
    """depends-on a missing cluster, a missing steps file, and an out-of-range
    step are all usage refusals, not silent exit-0s."""
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]}}}

    with pytest.raises(UsageError, match="Unknown cluster") as excinfo:
        cluster_update_mod.cmd_cluster_update(
            _update_args(depends_on=["ghost"]),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert excinfo.value.exit_code == EXIT_USAGE

    with pytest.raises(UsageError, match="Steps file not found") as excinfo:
        cluster_update_mod.cmd_cluster_update(
            _update_args(steps_file="/nonexistent/steps.txt"),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert excinfo.value.exit_code == EXIT_USAGE

    with pytest.raises(UsageError, match="out of range") as excinfo:
        cluster_update_mod.cmd_cluster_update(
            _update_args(update_step=9, update_title="x"),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert excinfo.value.exit_code == EXIT_USAGE

    assert capsys.readouterr().out == ""
    assert plan["clusters"]["alpha"]["action_steps"] == [{"title": "one"}]


def test_cluster_update_validates_before_mutating(capsys) -> None:
    """A multi-flag refusal must leave stdout empty: nothing may report
    "Priority set" and then bail on the steps file."""
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": []}}}

    with pytest.raises(UsageError, match="Steps file not found") as excinfo:
        cluster_update_mod.cmd_cluster_update(
            _update_args(priority=2, steps_file="/nonexistent/x.txt"),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert excinfo.value.exit_code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert "priority" not in plan["clusters"]["alpha"]


def test_cluster_update_step_indices_checked_against_mutation_chain(capsys) -> None:
    """Indices apply at their point in the add→remove→done chain: --add-step
    grows the list first, --remove-step shrinks it before done/undone."""
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]}}}

    with pytest.raises(UsageError, match=r"out of range \(1-2\)"):
        cluster_update_mod.cmd_cluster_update(
            _update_args(add_step="x", remove_step=3),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    with pytest.raises(UsageError, match=r"out of range \(1-0\)"):
        cluster_update_mod.cmd_cluster_update(
            _update_args(remove_step=1, done_step=1),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert capsys.readouterr().out == ""
    assert plan["clusters"]["alpha"]["action_steps"] == [{"title": "one"}]


def test_cluster_update_unparseable_steps_file_raises(tmp_path, capsys) -> None:
    """parse_steps_file never raises: a non-empty file yielding no steps
    would otherwise wipe action_steps and exit 0."""
    steps = tmp_path / "steps.txt"
    steps.write_text("this is not a steps file\n### ###\n")
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]}}}

    with pytest.raises(UsageError, match="No steps parsed"):
        cluster_update_mod.cmd_cluster_update(
            _update_args(steps_file=str(steps)),
            services=_update_services(plan),
            plan_lock_fn=lambda: nullcontext(),
        )
    assert capsys.readouterr().out == ""
    assert plan["clusters"]["alpha"]["action_steps"] == [{"title": "one"}]


def test_cluster_reorder_before_after_requires_valid_target(monkeypatch, capsys) -> None:
    """'before'/'after' with a missing or unresolvable target must refuse —
    the engine's index fallback would silently move the block to top/bottom."""
    plan = {
        "queue_order": ["i1", "i2"],
        "clusters": {"alpha": {"issue_ids": ["i1"]}, "beta": {"issue_ids": ["i2"]}},
    }
    monkeypatch.setattr(cluster_reorder_mod, "load_plan", lambda: plan)

    with pytest.raises(UsageError, match="requires a target") as excinfo:
        cluster_reorder_mod._reorder_clusters_locked(
            argparse.Namespace(
                cluster_names="alpha",
                cluster_name="",
                position="before",
                target=None,
                item_pattern=None,
            )
        )
    assert excinfo.value.exit_code == EXIT_USAGE

    with pytest.raises(UsageError, match="not in the queue") as excinfo:
        cluster_reorder_mod._reorder_clusters_locked(
            argparse.Namespace(
                cluster_names="alpha",
                cluster_name="",
                position="before",
                target="ghost-id",
                item_pattern=None,
            )
        )
    assert excinfo.value.exit_code == EXIT_USAGE
    with pytest.raises(UsageError, match="among the items being moved"):
        cluster_reorder_mod._resolve_item_position(
            "before",
            "i1",
            ["i1"],
            ["i1", "i2"],
            {"i1", "i2"},
            "alpha",
            state={"work_items": {"i1": {}, "i2": {}}},
            plan=plan,
        )

    assert capsys.readouterr().out == ""
    assert plan["queue_order"] == ["i1", "i2"]


def test_member_offset_moves_down_one_member() -> None:
    result = cluster_reorder_mod._resolve_member_offset(
        "down", "1", ["alpha", "x", "y"], {"alpha"}
    )
    assert result == ("after", "x", None)


def test_member_offset_without_resolved_offset_raises_command_error(monkeypatch) -> None:
    """The production assert is an explicit invariant raise in the taxonomy."""
    monkeypatch.setattr(
        cluster_reorder_mod,
        "_resolve_offset_position",
        lambda *args: ("up", None, None),
    )
    with pytest.raises(CommandError, match="internal error"):
        cluster_reorder_mod._resolve_member_offset("up", "1", ["alpha"], set())


def _capturing_update_services(plan: dict, logs: list) -> cluster_update_flow_mod.ClusterUpdateServices:
    return cluster_update_flow_mod.ClusterUpdateServices(
        load_plan_fn=lambda: plan,
        save_plan_fn=lambda _payload: None,
        append_log_entry_fn=lambda _plan, action, **kwargs: logs.append((action, kwargs)),
        parse_steps_file_fn=lambda _text: [],
        normalize_step_fn=lambda step: {"title": str(step)},
        step_summary_fn=lambda step: str(step),
        utc_now_fn=lambda: "2026-03-09T00:00:00+00:00",
        colorize_fn=lambda text, _tone: text,
    )


def test_cluster_update_log_records_ops_for_add_step_and_step_done(capsys) -> None:
    """Forensics-F2: the log detail must name the actual mutations, not just
    the (usually null) description."""
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]}}}
    logs: list = []
    args = _update_args(add_step="two", detail="detail-two", effort="small", done_step=1)

    cluster_update_mod.cmd_cluster_update(
        args,
        services=_capturing_update_services(plan, logs),
        plan_lock_fn=lambda: nullcontext(),
    )

    assert len(logs) == 1
    action, kwargs = logs[0]
    assert action == "cluster_update"
    detail = kwargs["detail"]
    assert detail["description"] is None
    assert detail["changed"] is True
    assert detail["actions"] == ["add_step", "step_done"]
    assert detail["step_numbers"] == [2, 1]
    assert detail["step_count"] == 2
    assert detail["effort"] == "small"
    assert detail["content_hash"]
    ops = detail["ops"]
    assert [op["kind"] for op in ops] == ["add_step", "step_done"]
    assert ops[0]["step"] == 2 and ops[0]["changed"] is True and ops[0]["hash"]
    assert ops[1]["step"] == 1 and ops[1]["changed"] is True
    assert ops[1]["before_hash"] != ops[1]["after_hash"]
    capsys.readouterr()


def test_cluster_update_log_marks_identical_update_unchanged(capsys) -> None:
    """Re-setting the same detail is logged as unchanged churn, and repeats
    produce identical content hashes (Forensics-F2 anti-shallow evidence)."""
    plan = {
        "clusters": {
            "alpha": {
                "issue_ids": [],
                "action_steps": [{"title": "one", "detail": "keep-me"}],
            }
        }
    }
    logs: list = []
    args = _update_args(update_step=1, detail="keep-me")

    for _ in range(2):
        cluster_update_mod.cmd_cluster_update(
            args,
            services=_capturing_update_services(plan, logs),
            plan_lock_fn=lambda: nullcontext(),
        )

    assert len(logs) == 2
    first, second = logs[0][1]["detail"], logs[1][1]["detail"]
    assert first["changed"] is False
    assert first["ops"] == [
        {
            "kind": "update_step",
            "step": 1,
            "changed": False,
            "before_hash": first["ops"][0]["before_hash"],
            "after_hash": first["ops"][0]["after_hash"],
        }
    ]
    assert first["ops"][0]["before_hash"] == first["ops"][0]["after_hash"]
    assert first["content_hash"] == second["content_hash"]
    assert second["changed"] is False
    capsys.readouterr()


def test_cluster_update_log_distinguishes_step_done_only(capsys) -> None:
    plan = {"clusters": {"alpha": {"issue_ids": [], "action_steps": [{"title": "one"}]}}}
    logs: list = []

    cluster_update_mod.cmd_cluster_update(
        _update_args(done_step=1),
        services=_capturing_update_services(plan, logs),
        plan_lock_fn=lambda: nullcontext(),
    )

    detail = logs[0][1]["detail"]
    assert detail["actions"] == ["step_done"]
    assert detail["changed"] is True
    assert "add_step" not in detail["actions"]
    capsys.readouterr()
