"""Symlink-traversal containment gate for the ``.amussis`` state tree.

The walk machinery behind ``amussis.cli._refuse_untrusted_state_dir``:
``_refuse_state_entry`` raises the refusal, ``_resolve_state_link`` applies
the strict-second-pass resolution rule,
:func:`refuse_untrusted_state_top_level` judges the directory and its
direct entries, and :func:`refuse_nested_state_entries` streams every
directory below ``.amussis`` so a repository-shipped link at any depth --
including a predictable run stamp -- is judged before a writer follows it.
"""

from __future__ import annotations

import os
from pathlib import Path

from amussis.base.discovery.paths import get_project_root, is_within
from amussis.base.exception_sets import UntrustedStateDirectoryError
from amussis.state_io import resolve_state_path


def _refuse_state_entry(
    *,
    root: Path,
    link: Path,
    target: Path | None,
    reason: str,
    via: Path | None = None,
    remedy: str | None = None,
) -> None:
    """Raise the refusal for a state path that cannot be trusted.

    ``via`` names the most recently followed in-project directory link when
    the offending entry was reached through one, so the operator sees the
    repository-shipped link that led the walk to the escape. It is printed
    only when supplied and always before ``project:``.

    ``remedy`` replaces the default closing instruction, which names a
    symlink and is wrong for a tree refused because it is too large.
    """
    via_line = f"  via:     {via}\n" if via is not None else ""
    raise UntrustedStateDirectoryError(
        f"This project's .amussis state directory is refused: {reason}.\n"
        f"  link:    {link}\n"
        f"  target:  {target if target is not None else '(unresolvable)'}\n"
        f"{via_line}"
        f"  project: {root}\n"
        "State, plan, config, history and review packets are written under it.\n"
        "A repository can ship it, so it is refused before anything is written.\n"
        f"{remedy or 'Remove the offending symlink and rerun.'}"
    )


def _resolve_state_link(link: Path, *, root: Path) -> Path:
    """Resolve a state-path link, refusing one that cannot be resolved.

    The resolution is the same strict-second-pass rule as
    :func:`amussis.state_io.resolve_state_path`: a missing
    path keeps its resolved spelling because a state file (and even its
    ``.amussis`` parent) may be created by the first scan, but a symlink loop
    -- including the partially resolved path Python 3.13+ returns for one in
    non-strict mode -- an unreadable ancestor, or any other unresolvable
    spelling is refused instead of arriving as a usable path or a traceback.
    """
    resolved = resolve_state_path(link)
    if resolved is None:
        _refuse_state_entry(
            root=root,
            link=link,
            target=None,
            reason="it is a symlink loop or cannot be resolved",
        )
        raise AssertionError("state-refusal helper returned instead of raising")
    return resolved


_STATE_WALK_MAX_DEPTH = 32
_STATE_WALK_MAX_DIRS = 4096
_STATE_WALK_MAX_ENTRIES = 100_000


_STATE_WALK_BUDGET_REMEDY = (
    "Reduce the state tree's depth, directory count, or entry count, then rerun."
)


_PLUGIN_DIR_NAME = "plugins"


def _is_nofollow_lock_sidecar(name: str) -> bool:
    """Whether *name* is a lock the ``O_NOFOLLOW`` helper refuses itself."""
    return name == "plan.lock" or name.endswith(".json.lock")


def _resolve_walk_start(root: Path, state_dir: Path) -> Path | None:
    if state_dir.is_symlink():
        resolved = _resolve_state_link(state_dir, root=root)
        if not resolved.is_dir() or not is_within(resolved, root):
            return None
        return resolved
    if not state_dir.is_dir():
        return None
    return state_dir


def _refuse_budget(
    root: Path, directory: Path, via: Path | None, what: str, limit: int
) -> None:
    _refuse_state_entry(
        root=root,
        link=directory,
        target=None,
        via=via,
        reason=f"it exceeds the state verification {what} budget of {limit}",
        remedy=_STATE_WALK_BUDGET_REMEDY,
    )


def _check_walk_budgets(
    *,
    root: Path,
    directory: Path,
    depth: int,
    via: Path | None,
    scanned_paths: set[Path],
) -> None:
    if depth > _STATE_WALK_MAX_DEPTH:
        _refuse_budget(root, directory, via, "depth", _STATE_WALK_MAX_DEPTH)
    if directory not in scanned_paths and len(scanned_paths) >= _STATE_WALK_MAX_DIRS:
        _refuse_budget(root, directory, via, "directory", _STATE_WALK_MAX_DIRS)


def _check_entry_budget(
    *,
    root: Path,
    directory: Path,
    via: Path | None,
    inspected: int,
) -> None:
    if inspected > _STATE_WALK_MAX_ENTRIES:
        _refuse_budget(root, directory, via, "entry", _STATE_WALK_MAX_ENTRIES)


def _is_child_plugin_scope(
    directory: Path,
    start: Path,
    item_name: str,
    plugin_root: Path,
) -> bool:
    return (
        directory == start
        and item_name.lower() == _PLUGIN_DIR_NAME
        and plugin_root.is_dir()
    )


def _escaping_symlink_is_ignored(name: str, plugin_scope: bool) -> bool:
    if plugin_scope:
        return name.endswith(".py")
    return _is_nofollow_lock_sidecar(name)


def _plugin_scope_prunes(name: str, plugin_scope: bool, plugin_only: bool) -> bool:
    return plugin_scope and plugin_only and name.lower() != "__pycache__"


def _schedule_symlink_entry(
    item: os.DirEntry[str],
    *,
    root: Path,
    depth: int,
    via: Path | None,
    plugin_scope: bool,
    plugin_only: bool,
    child_plugin_only: bool,
    plugin_root: Path,
    pending: list[tuple[Path, int, Path | None, bool]],
) -> None:
    entry = Path(item.path)
    target = _resolve_state_link(entry, root=root)
    if not is_within(target, root):
        if _escaping_symlink_is_ignored(entry.name, plugin_scope):
            return
        _refuse_state_entry(
            root=root,
            link=entry,
            target=target,
            via=via,
            reason="an entry leads outside the project",
        )
    if not target.is_dir():
        return
    if child_plugin_only and target == plugin_root:
        pending.append((plugin_root, depth + 1, entry, True))
        return
    if _plugin_scope_prunes(item.name, plugin_scope, plugin_only):
        return
    pending.append((target, depth + 1, entry, False))


def _schedule_directory_entry(
    item: os.DirEntry[str],
    *,
    depth: int,
    via: Path | None,
    plugin_scope: bool,
    plugin_only: bool,
    child_plugin_only: bool,
    plugin_root: Path,
    pending: list[tuple[Path, int, Path | None, bool]],
) -> None:
    if _plugin_scope_prunes(item.name, plugin_scope, plugin_only):
        return
    entry = Path(item.path)
    if child_plugin_only and entry.resolve() == plugin_root:
        pending.append((plugin_root, depth + 1, via, True))
        return
    pending.append((entry, depth + 1, via, False))


def _process_scanned_item(
    item: os.DirEntry[str],
    *,
    root: Path,
    directory: Path,
    start: Path,
    plugin_root: Path,
    depth: int,
    via: Path | None,
    plugin_scope: bool,
    plugin_only: bool,
    pending: list[tuple[Path, int, Path | None, bool]],
) -> None:
    child_plugin_only = _is_child_plugin_scope(
        directory, start, item.name, plugin_root
    )
    if item.is_symlink():
        _schedule_symlink_entry(
            item,
            root=root,
            depth=depth,
            via=via,
            plugin_scope=plugin_scope,
            plugin_only=plugin_only,
            child_plugin_only=child_plugin_only,
            plugin_root=plugin_root,
            pending=pending,
        )
        return
    if item.is_dir(follow_symlinks=False):
        _schedule_directory_entry(
            item,
            depth=depth,
            via=via,
            plugin_scope=plugin_scope,
            plugin_only=plugin_only,
            child_plugin_only=child_plugin_only,
            plugin_root=plugin_root,
            pending=pending,
        )


def _scan_walk_directory(
    directory: Path,
    *,
    root: Path,
    start: Path,
    plugin_root: Path,
    depth: int,
    via: Path | None,
    plugin_only: bool,
    pending: list[tuple[Path, int, Path | None, bool]],
    inspected: int,
) -> int:
    plugin_scope = directory == plugin_root and directory != start
    try:
        with os.scandir(directory) as scanned:
            for item in scanned:
                inspected += 1
                _check_entry_budget(
                    root=root,
                    directory=directory,
                    via=via,
                    inspected=inspected,
                )
                _process_scanned_item(
                    item,
                    root=root,
                    directory=directory,
                    start=start,
                    plugin_root=plugin_root,
                    depth=depth,
                    via=via,
                    plugin_scope=plugin_scope,
                    plugin_only=plugin_only,
                    pending=pending,
                )
    except OSError:
        _refuse_state_entry(
            root=root,
            link=directory,
            target=None,
            via=via,
            reason="it cannot be read",
        )
    return inspected


def _validate_top_level_state_dir(root: Path, state_dir: Path) -> bool:
    if state_dir.is_symlink():
        resolved = _resolve_state_link(state_dir, root=root)
        if not resolved.is_dir():
            _refuse_state_entry(
                root=root,
                link=state_dir,
                target=resolved,
                reason="it does not point at an existing directory",
            )
        if not is_within(resolved, root):
            _refuse_state_entry(
                root=root,
                link=state_dir,
                target=resolved,
                reason="it leads outside the project",
            )
        return True
    if not state_dir.exists():
        return False
    if not state_dir.is_dir():
        _refuse_state_entry(
            root=root,
            link=state_dir,
            target=None,
            reason="it is a file, not a directory",
        )
    return True


def _validate_top_level_entry(entry: Path, *, root: Path) -> None:
    resolved = _resolve_state_link(entry, root=root)
    if not is_within(resolved, root):
        _refuse_state_entry(
            root=root,
            link=entry,
            target=resolved,
            reason="an entry leads outside the project",
        )


def refuse_nested_state_entries(project_root: Path | None = None) -> None:
    """Walk every directory below ``.amussis`` and refuse an escaping link.

    Layer two of :func:`_refuse_untrusted_state_dir`. Layer one sees only the
    direct children, but the artifact roots are deeper: a review run creates
    ``subagents/runs/<stamp>/{prompts,results,logs}``, triage creates
    ``triage_runs/<stamp>/``, and external review creates
    ``external_review_sessions/<id>/``. ``mkdir(parents=True, exist_ok=True)``
    accepts a repository-shipped link at any of those components, so a link one
    level down (``.amussis/subagents/runs -> /elsewhere/runs``) was never
    inspected and the run wrote through it. The stamp is second resolution
    (``run_stamp``), so a repository can ship the whole run directory in
    advance; walking the existing tree is what catches it without having to
    predict the name.

    The walk streams each directory with ``os.scandir`` -- no entry list is
    materialised -- and descends real directories and followed in-project
    directories. The visited key is ``(resolved path, plugin-only branch)``,
    so a cycle terminates and a directory reached both as the direct
    ``start/plugins`` branch and in artifact scope is scanned in both; the
    separate set of unique scanned paths is what the directory budget counts,
    so the rescan does not spend it twice. An entry that is a symlink is
    resolved once and then either refused or, when it is an in-project
    directory, queued. The most recent followed in-project directory link
    travels with its descendants as ``via``, so an escape reached below
    ``.amussis/logs -> ..`` names ``.amussis/logs`` as the
    repository-shipped link that led the walk there.

    The direct ``start/plugins`` child is the plugin-only scope; every other
    arrival, including an alias to the same directory, is artifact scope and
    traverses normally. Inside the canonical plugin root -- except the start
    directory itself, which never receives the exemption -- the documented
    read-only layout applies: an escaping ``*.py`` link is the operator-pinned
    plugin file and is allowed; every other escaping entry is refused because
    the import system would create ``__pycache__`` through it. In a
    plugin-only scan, ordinary real and linked subdirectories are pruned
    (discovery reads their direct ``*.py`` entries only, and the tool writes
    nothing else there), except a ``__pycache__`` matched case-insensitively:
    Python writes predictable bytecode names there, so it is queued in
    artifact scope whether it is real or an in-project link. The root is
    identified by its canonical path and the direct child is queued by that
    path, so a case variant on a case-insensitive filesystem and an aliased
    spelling are judged consistently; the artifact-scope rescan is what stops
    an alias from hiding a write path behind plugin pruning.

    One class of names is left to its own door: the state and plan lock
    sidecars (``*.json.lock`` and ``plan.lock``).
    :func:`amussis.base.file_lock.exclusive_file_lock` opens those with
    ``O_NOFOLLOW`` and refuses a symlinked sidecar with the lock-specific error
    the CLI contract names, so the walk does not preempt that refusal. The
    progression log's ``*.jsonl.lock`` is deliberately **not** exempt:
    ``engine/_state/progression.py`` opens it with a plain ``os.open`` that
    follows a link, so a pre-shipped one is refused here (it is a direct child
    of the state dir today, but the writer accepts a nested path). Every other
    escaping file link (a pre-shipped run log, a packet, a nested state file)
    is judged here too.

    The reach is bounded per walk: depth (``_STATE_WALK_MAX_DEPTH``), unique
    scanned paths including the start (``_STATE_WALK_MAX_DIRS``) and
    inspected entries across the whole walk (``_STATE_WALK_MAX_ENTRIES``).
    The budgets are checked on pop, after the visited-set check, so a queued
    cycle still terminates without spending them; an over-budget tree fails
    closed with the blocked refusal naming the exceeded budget. A directory
    that cannot be read, and every nested refusal reached through a followed
    link, carries that link's path as ``via:``.

    Cost: one streaming ``scandir`` pass per visited scope and one
    ``resolve`` per link; a regular entry is classified from the directory
    entry's own type and costs no extra ``stat``. ``main`` calls this layer at
    most twice (before anchoring and, for a cross-tree ``--state``, on the tree
    that receives the writes); it is never called per file written and never
    reads file content.
    """
    root = (project_root or get_project_root()).resolve()
    start = _resolve_walk_start(root, root / ".amussis")
    if start is None:
        return
    plugin_root = _resolve_state_link(start / _PLUGIN_DIR_NAME, root=root)

    pending: list[tuple[Path, int, Path | None, bool]] = [(start, 0, None, False)]
    visited: set[tuple[Path, bool]] = set()
    scanned_paths: set[Path] = set()
    inspected = 0
    while pending:
        directory, depth, via, plugin_only = pending.pop()
        if (directory, plugin_only) in visited:
            continue
        _check_walk_budgets(
            root=root,
            directory=directory,
            depth=depth,
            via=via,
            scanned_paths=scanned_paths,
        )
        visited.add((directory, plugin_only))
        scanned_paths.add(directory)
        inspected = _scan_walk_directory(
            directory,
            root=root,
            start=start,
            plugin_root=plugin_root,
            depth=depth,
            via=via,
            plugin_only=plugin_only,
            pending=pending,
            inspected=inspected,
        )


def refuse_untrusted_state_top_level(project_root: Path | None = None) -> None:
    """Refuse a ``.amussis`` directory or direct entry that escapes.

    Layer one of :func:`_refuse_untrusted_state_dir`. It runs ahead of the
    ``--state`` gate, so the default artifact names (``state.json``,
    ``progression.jsonl``, ``review_packets``, ...) are judged as entries
    before a selected state path is judged as a spelling. The directory is
    streamed with ``os.scandir`` and every direct entry counts against
    ``_STATE_WALK_MAX_ENTRIES``; an over-budget directory is refused rather
    than listed. A refusal here names the shipped path directly, so no
    ``via:`` provenance is printed.
    """
    root = (project_root or get_project_root()).resolve()
    state_dir = root / ".amussis"
    if not _validate_top_level_state_dir(root, state_dir):
        return
    try:
        with os.scandir(state_dir) as scanned:
            inspected = 0
            for item in scanned:
                inspected += 1
                _check_entry_budget(
                    root=root,
                    directory=state_dir,
                    via=None,
                    inspected=inspected,
                )
                if not item.is_symlink():
                    continue
                _validate_top_level_entry(Path(item.path), root=root)
    except OSError:
        _refuse_state_entry(
            root=root,
            link=state_dir,
            target=None,
            reason="it cannot be read",
        )
        return
