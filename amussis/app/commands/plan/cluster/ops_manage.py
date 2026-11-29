"""Cluster create/delete/import/export/merge handlers."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import (
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    create_cluster,
    delete_cluster,
    format_steps,
    merge_clusters,
    normalize_step,
    parse_steps_file,
)
from amussis.state_io import utc_now
from amussis.base.coercions import coerce_mapping, coerce_sequence


def _import_yaml_module() -> Any:
    """Load the optional YAML dependency for cluster import/export commands.

    A missing capability is a refusal, not a note: the old version printed the
    install hint on stdout and returned, so the command exited 0 and the prose
    landed in the file the caller was redirecting into.
    """
    try:
        import yaml  # noqa: PLC0415
    except ImportError as exc:
        raise UsageError(
            "YAML import/export requires PyYAML. "
            'Install with: pip install "amussis[plan-yaml] @ '
            'git+https://github.com/limbonggg/Amussis.git"'
        ) from exc
    return yaml


def _load_steps_from_file(steps_file: str) -> list[dict]:
    path = Path(steps_file)
    if not path.is_file():
        raise UsageError(f"Steps file not found: {steps_file}")
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"failed to read steps file {steps_file}: {exc}") from exc
    parsed = parse_steps_file(text)
    if not parsed and text.strip():
        # parse_steps_file never raises; a non-empty file yielding nothing
        # would otherwise wipe the cluster's steps and exit 0.
        raise UsageError(f"No steps parsed from {steps_file}")
    return parsed


def _load_cluster_import_entries(file_path: str, *, yaml_module) -> list[dict]:
    path = Path(file_path)
    if not path.is_file():
        raise UsageError(f"File not found: {file_path}")
    # Fake yaml modules in tests may lack YAMLError; OSError is a safe
    # duplicate in the tuple then.
    yaml_error = getattr(yaml_module, "YAMLError", OSError)
    try:
        data = yaml_module.safe_load(path.read_text())
    except (OSError, UnicodeDecodeError, yaml_error) as exc:
        raise UsageError(f"failed to load clusters file {file_path}: {exc}") from exc
    if not isinstance(data, dict) or "clusters" not in data:
        raise UsageError("Invalid YAML: expected top-level 'clusters' key.")
    entries = data["clusters"]
    if not isinstance(entries, list):
        raise UsageError("Invalid YAML: 'clusters' must be a list.")
    return entries


def _imported_cluster_steps(entry: dict) -> list[dict]:
    imported_steps: list[dict] = []
    for step in coerce_sequence(entry.get("steps")):
        if isinstance(step, str):
            imported_steps.append({"title": step})
            continue
        if not isinstance(step, dict):
            continue
        imported: dict = {"title": step.get("title", "")}
        if "detail" in step:
            imported["detail"] = step["detail"]
        if "refs" in step:
            imported["issue_refs"] = step["refs"]
        elif "issue_refs" in step:
            imported["issue_refs"] = step["issue_refs"]
        imported_steps.append(imported)
    return imported_steps


def _set_cluster_import_fields(cluster: dict, entry: dict) -> None:
    if "description" in entry:
        cluster["description"] = entry["description"]
    if "priority" in entry:
        cluster["priority"] = entry["priority"]
    if "steps" in entry:
        cluster["action_steps"] = _imported_cluster_steps(entry)
    cluster["user_modified"] = True
    cluster["updated_at"] = utc_now()


def _print_cluster_import_preview(entries: list[dict], clusters: dict) -> None:
    for entry in entries:
        if not isinstance(entry, dict) or "name" not in entry:
            print(colorize(f"  Skipping entry without 'name': {entry!r}", "yellow"))
            continue
        action = "CREATE" if entry.get("name") not in clusters else "UPDATE"
        step_count = len(coerce_sequence(entry.get("steps")))
        print(colorize(f"  [{action}] {entry['name']}: {step_count} step(s)", "cyan"))
    print(colorize("  (dry run — no changes saved)", "dim"))


def _import_cluster_entry(plan: dict, clusters: dict, entry: dict) -> tuple[bool, dict] | None:
    if not isinstance(entry, dict) or "name" not in entry:
        print(colorize(f"  Skipping entry without 'name': {entry!r}", "yellow"))
        return None
    name = entry["name"]
    is_new = name not in clusters
    if is_new:
        try:
            cluster = create_cluster(plan, name, entry.get("description"))
        except ValueError as ex:
            print(colorize(f"  {ex}", "red"))
            return None
    else:
        cluster = clusters[name]
    _set_cluster_import_fields(cluster, entry)
    return is_new, cluster


def _cmd_cluster_create(args: argparse.Namespace) -> None:
    # Cluster metadata is written from a document loaded inside the body, so the
    # read and the write are one critical section against the scan's post-scan
    # reconcile, which rewrites the same file.
    with plan_lock():
        _create_cluster_locked(args)

def _create_cluster_locked(args: argparse.Namespace) -> None:
    name: str = getattr(args, "cluster_name", "")
    description: str | None = getattr(args, "description", None)
    action: str | None = getattr(args, "action", None)
    priority: int | None = getattr(args, "priority", None)
    steps_file: str | None = getattr(args, "steps_file", None)

    plan = load_plan()
    try:
        cluster = create_cluster(plan, name, description, action=action)
    except ValueError as ex:
        raise UsageError(str(ex)) from ex

    if priority is not None:
        cluster["priority"] = priority
    if steps_file is not None:
        steps = _load_steps_from_file(steps_file)
        cluster["action_steps"] = steps
        print(colorize(f"  Loaded {len(steps)} step(s) from {steps_file}", "dim"))

    append_log_entry(
        plan,
        "cluster_create",
        cluster_name=name,
        actor="user",
        detail={"description": description, "action": action},
    )
    save_plan(plan)
    print(colorize(f"  Created cluster: {name}", "green"))


def _cmd_cluster_delete(args: argparse.Namespace) -> None:
    with plan_lock():
        _delete_cluster_locked(args)

def _delete_cluster_locked(args: argparse.Namespace) -> None:
    cluster_name: str = getattr(args, "cluster_name", "")
    plan = load_plan()
    try:
        orphaned = delete_cluster(plan, cluster_name)
    except ValueError as ex:
        raise UsageError(str(ex)) from ex
    append_log_entry(
        plan,
        "cluster_delete",
        issue_ids=orphaned,
        cluster_name=cluster_name,
        actor="user",
    )
    save_plan(plan)
    print(colorize(f"  Deleted cluster {cluster_name} ({len(orphaned)} items orphaned).", "green"))


def _cmd_cluster_export(args: argparse.Namespace) -> None:
    """Export cluster steps to stdout in text or YAML format."""
    cluster_name: str = getattr(args, "cluster_name", "")
    export_format: str = getattr(args, "export_format", "text")

    plan = load_plan()
    cluster = coerce_mapping(plan.get("clusters")).get(cluster_name)
    if cluster is None:
        raise UsageError(f"Cluster {cluster_name!r} does not exist.")

    steps = cluster.get("action_steps") or []
    if not steps:
        # An empty export is a refusal, not a note: under ``--output`` the
        # prose used to land in the artifact and the command exited 0.
        raise UsageError(f"Cluster {cluster_name!r} has no steps to export.")

    if export_format == "yaml":
        yaml = _import_yaml_module()

        payload: dict[str, object] = {
            "name": cluster_name,
            "description": cluster.get("description") or "",
            "steps": [normalize_step(step) for step in steps],
        }
        if "priority" in cluster:
            payload["priority"] = cluster["priority"]
        print(yaml.dump({"clusters": [payload]}, default_flow_style=False, sort_keys=False))
    else:
        print(format_steps(steps))


def _cmd_cluster_import(args: argparse.Namespace) -> None:
    """Bulk create/update clusters from a YAML file."""
    # One lock for the whole import: every entry is merged into a document that
    # must not be replaced by a concurrent writer's version between load and save.
    with plan_lock():
        _import_clusters_locked(args)

def _import_clusters_locked(args: argparse.Namespace) -> None:
    file_path: str = getattr(args, "file", "")
    dry_run: bool = getattr(args, "dry_run", False)

    yaml = _import_yaml_module()

    entries = _load_cluster_import_entries(file_path, yaml_module=yaml)

    plan = load_plan()
    clusters = coerce_mapping(plan.get("clusters"))

    if dry_run:
        _print_cluster_import_preview(entries, clusters)
        return

    created = 0
    updated = 0
    for entry in entries:
        imported = _import_cluster_entry(plan, clusters, entry)
        if imported is None:
            continue
        is_new, _cluster = imported
        if is_new:
            created += 1
        else:
            updated += 1

    save_plan(plan)
    print(colorize(f"  Import complete: {created} created, {updated} updated.", "green"))


def _cmd_cluster_merge(args: argparse.Namespace) -> None:
    """Merge source cluster into target cluster."""
    with plan_lock():
        _merge_clusters_locked(args)

def _merge_clusters_locked(args: argparse.Namespace) -> None:
    source: str = getattr(args, "source", "")
    target: str = getattr(args, "target", "")

    plan = load_plan()
    try:
        added, source_ids = merge_clusters(plan, source, target)
    except ValueError as ex:
        raise UsageError(str(ex)) from ex

    append_log_entry(
        plan,
        "cluster_merge",
        issue_ids=source_ids,
        cluster_name=target,
        actor="user",
        detail={"source": source, "added": added},
    )
    save_plan(plan)
    print(
        colorize(
            f"  Merged cluster {source!r} into {target!r}: "
            f"{added} issue(s) added, {len(source_ids)} total moved. Source deleted.",
            "green",
        )
    )


__all__ = [
    "_cmd_cluster_create",
    "_cmd_cluster_delete",
    "_cmd_cluster_export",
    "_cmd_cluster_import",
    "_cmd_cluster_merge",
]
