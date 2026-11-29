"""CLI entry point: parse args, load shared context, dispatch command handlers."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from amussis.app.cli_support.lang_manifest import LANG_NAMES
from amussis.app.cli_support.parser import cli_version_string
from amussis.app.cli_support.parser import create_parser as _create_parser
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.state import (
    is_within,
    refuse_empty_target_args,
    state_path,
)
from amussis.app.commands.registry import CommandHandler, get_command_handlers
from amussis.base.config import load_config
from amussis.base.config.trust import set_runtime_trust_all
from amussis.base.discovery.paths import get_default_scan_path, get_project_root
from amussis.base.discovery.source import set_exclusions
from amussis.base.exception_sets import (
    EXIT_INTERRUPTED,
    CommandError,
    UntrustedStateDirectoryError,
)
from amussis.base.output.emit import emit_document, emit_error, emit_interrupted
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.logging_setup import configure_logging
from amussis.base.output.terminal import colorize
from amussis.base.registry import detector_names, on_detector_registered
from amussis.base.runtime_state import runtime_scope
from amussis.base.tooling import tool_hash_memo_scope
from amussis.engine._plan.persistence import plan_path_for_state
from amussis.engine._state.persistence import resolve_state_path, state_dir_anchor
from amussis.state_io import load_state

logger = logging.getLogger(__name__)



@lru_cache(maxsize=1)
def _get_detector_names_cached() -> tuple[str, ...]:
    """Compute detector names once until cache invalidation."""
    return tuple(detector_names())


def _get_detector_names() -> list[str]:
    """Return cached detector names, computing on first access."""
    return list(_get_detector_names_cached())


def _invalidate_detector_names_cache() -> None:
    """Invalidate detector-name cache when runtime registrations change."""
    _get_detector_names_cached.cache_clear()


on_detector_registered(_invalidate_detector_names_cache)


def create_parser() -> argparse.ArgumentParser:
    """Return the top-level argparse parser.

    Uses the static ``LANG_NAMES`` manifest rather than resolving plugins: the
    help text only needs the names, and resolving them costs ~190 ms of cold
    start (PLAN-B §3.2).  Dispatch still resolves real language configs.
    """
    return _create_parser(langs=list(LANG_NAMES), detector_names=_get_detector_names())


def _apply_persisted_exclusions(
    args: argparse.Namespace,
    config: Mapping[str, Any],
) -> None:
    """Merge CLI --exclude with persisted config.exclude and apply globally."""
    cli_exclusions = getattr(args, "exclude", None) or []
    persisted_raw = config.get("exclude", [])
    persisted = (
        [entry for entry in persisted_raw if isinstance(entry, str)]
        if isinstance(persisted_raw, list)
        else []
    )
    combined = list(cli_exclusions) + [e for e in persisted if e not in cli_exclusions]
    if not combined:
        return
    set_exclusions(combined)
    if cli_exclusions:
        print(
            colorize(f"  Excluding: {', '.join(combined)}", "dim"),
            file=sys.stderr,
        )
        return
    print(
        colorize(
            f"  Excluding (from config): {', '.join(combined)}", "dim"
        ),
        file=sys.stderr,
    )


def _project_root_from_state_path(state_path_value: str | Path | None) -> Path | None:
    """Infer project root from an explicit state path under ``.amussis``.

    The name+ancestor conjuncts are owned by :func:`state_dir_anchor`; this
    helper only adapts that shared addressing predicate to the CLI's optional
    value.
    """
    if state_path_value in (None, ""):
        return None
    return state_dir_anchor(state_path_value)


def _explicit_state_escapes_pre_anchor(
    *, root: Path, selected: Path, resolved: Path
) -> bool:
    """Whether a spelling inside the scanned tree resolves outside it.

    ``selected`` is lexically absolute but unresolved, so a symlink inside the
    scanned tree cannot move the containment question into the target tree.
    Dot segments are normalized without resolving symlinks: ``other/..`` must
    not hide a spelling that really enters the scanned tree.

    The anchor is the scanned *root*, not ``<root>/.amussis``: every
    component of a spelling that enters the root is repository-shippable, and
    an alias prefix (``scan-alias -> .``) enters the root through a component
    that is not ``.amussis``, so a ``.amussis``-only anchor let
    ``--state scan-alias/.amussis/rust/state.json`` re-anchor the run to the
    link target and write every state artifact there.  A spelling that stays
    outside the root (an absolute cross-tree ``--state
    /projB/.amussis/state.json``) is the supported re-anchor, never an
    escape.  The question is escape, not mere symlink presence: an in-project
    link is a legitimate operator layout and remains allowed.  The directory
    and entry checks in :func:`_refuse_untrusted_state_dir` remain the second
    layer for the tree that is finally written to.
    """
    lexical_selected = Path(os.path.normpath(str(selected)))
    return is_within(lexical_selected, root) and not is_within(resolved, root)


def _refuse_state_entry(
    *, root: Path, link: Path, target: Path | None, reason: str
) -> None:
    """Raise the refusal for a state path that cannot be trusted."""
    raise UntrustedStateDirectoryError(
        f"This project's .amussis state directory is refused: {reason}.\n"
        f"  link:    {link}\n"
        f"  target:  {target if target is not None else '(unresolvable)'}\n"
        f"  project: {root}\n"
        "State, plan, config, history and review packets are written under it.\n"
        "A repository can ship it, so it is refused before anything is written.\n"
        "Remove the offending symlink and rerun."
    )


def _resolve_state_link(link: Path, *, root: Path) -> Path:
    """Resolve a state-path link, refusing one that cannot be resolved.

    ``Path.resolve`` raises ``RuntimeError`` for a symlink loop on Python
    3.11/3.12 (3.13+ leaves it partially resolved), and the loop is
    repository-shippable, so it must come out as the same refusal as any other
    untrusted layout instead of a traceback.
    """
    try:
        return link.resolve()
    except (OSError, RuntimeError):
        _refuse_state_entry(
            root=root,
            link=link,
            target=None,
            reason="it is a symlink loop or cannot be resolved",
        )
        raise  # unreachable; keeps the return type honest for type checkers


def _refuse_untrusted_state_dir(project_root: Path | None = None) -> None:
    """Refuse ``.amussis`` state that could write outside the project.

    Every state artifact -- state, plan, config, progression, query, policy,
    review packets, subagent runs, external sessions and triage runs -- is
    written under ``<project>/.amussis``. A symlinked *directory* is
    followed by ``mkdir(parents=True, exist_ok=True)`` and by every writer that
    opens a path below it, and a symlinked *file* is followed by the writers
    that append or replace in place (the progression log, ``Path.write_bytes``,
    ``shutil.copy2``). Measured before the first version of this gate: one scan
    of a repository shipping ``.amussis -> /elsewhere`` created eight files
    there, and a second scan appended 16,397 bytes to an outside
    ``progression.jsonl`` reached through
    ``.amussis/progression.jsonl -> /elsewhere/progression.jsonl``.

    Two layers, both run in :func:`main` before the command handler:

    * :func:`_refuse_untrusted_state_top_level` judges the directory and its
      direct entries. It runs before the ``--state`` gate, so a link at the
      default artifact location is reported as the entry that is wrong.
    * :func:`_refuse_nested_state_entries` walks every directory below the
      state dir, because the artifact roots are not all direct children:
      ``subagents/runs`` (and a pre-shipped ``<run-stamp>`` below it),
      ``triage_runs/<stamp>`` and ``external_review_sessions/<id>`` are nested,
      and a second-resolution run stamp is predictable enough for a repository
      to ship the run directory before the run exists.

    A link is judged in the tree that shipped it and refused when it resolves
    outside the project; an in-project link remains the same as a real path.
    The walk follows in-project directory links (with a visited set, so a cycle
    terminates) because a writer follows them too: refusing only the links
    physically below ``.amussis`` would leave
    ``.amussis/subagents -> ../staging`` plus ``staging/runs -> /elsewhere``
    as an escape.

    One name is exempt inside a ``plugins`` directory: an individual ``*.py``
    link may leave the project. A plugin is read for its digest and executed
    only under an operator decision (the operator pins the file it approved),
    and nothing is written through it. Every other escaping entry -- including
    a ``plugins/__pycache__`` directory the import system would create through
    -- is refused. The ``plugins`` entry itself is not exempt: a directory-level
    link would make the whole plugin tree repository-chosen.

    Cost: one ``scandir`` pass per directory plus one ``resolve`` per link;
    regular entries are classified from the directory entry's own type, so
    they cost no extra ``stat``. It is one pass per gate invocation (at most
    two per CLI invocation: before anchoring and, for a cross-tree ``--state``,
    on the tree that receives the writes). It is not per file written; the walk
    never opens a file.
    """
    _refuse_untrusted_state_top_level(project_root)
    _refuse_nested_state_entries(project_root)


def _refuse_untrusted_state_top_level(project_root: Path | None = None) -> None:
    """Refuse a ``.amussis`` directory or direct entry that escapes.

    Layer one of :func:`_refuse_untrusted_state_dir`. It runs ahead of the
    ``--state`` gate, so the default artifact names (``state.json``,
    ``progression.jsonl``, ``review_packets``, ...) are judged as entries
    before a selected state path is judged as a spelling.
    """
    root = (project_root or get_project_root()).resolve()
    state_dir = root / ".amussis"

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
    elif state_dir.exists() and not state_dir.is_dir():
        # A regular file named ``.amussis`` (the shape a Windows checkout
        # with ``core.symlinks=false`` produces from a repo-shipped link) used
        # to reach ``mkdir`` and die with a bare ``FileExistsError`` traceback.
        _refuse_state_entry(
            root=root,
            link=state_dir,
            target=None,
            reason="it is a file, not a directory",
        )
    elif not state_dir.exists():
        return

    try:
        entries = list(state_dir.iterdir())
    except OSError:
        _refuse_state_entry(
            root=root,
            link=state_dir,
            target=None,
            reason="it cannot be read",
        )
        return  # unreachable
    for entry in entries:
        if not entry.is_symlink():
            continue
        resolved = _resolve_state_link(entry, root=root)
        if not is_within(resolved, root):
            _refuse_state_entry(
                root=root,
                link=entry,
                target=resolved,
                reason="an entry leads outside the project",
            )


#: Directory under ``.amussis`` whose direct entries are read-only plugin
#: files. An individual ``*.py`` link may leave the project (the operator pins
#: the file's digest); the directory entry itself is checked like any other.
_PLUGIN_DIR_NAME = "plugins"


#: Lock sidecars opened by :func:`amussis.base.file_lock.exclusive_file_lock`
#: with ``O_NOFOLLOW``: the state lock (``<state>.json.lock``) and the plan lock
#: (``plan.lock``). A link at one of those names is refused at that door with
#: the lock-specific error, so the walk leaves them alone. Every other
#: ``*.lock`` name is *not* exempt -- notably the progression log's
#: ``<log>.jsonl.lock``, which :mod:`amussis.engine._state.progression`
#: opens with a plain ``os.open`` that follows a link.
def _is_nofollow_lock_sidecar(name: str) -> bool:
    """Whether *name* is a lock the ``O_NOFOLLOW`` helper refuses itself."""
    return name == "plan.lock" or name.endswith(".json.lock")


def _refuse_nested_state_entries(project_root: Path | None = None) -> None:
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

    The walk descends real directories and followed in-project directories,
    with a visited set keyed on the path as spelled (every pushed path is
    already resolved), so a cycle terminates. An entry that is a symlink is
    resolved once and then either refused or, when it is an in-project
    directory, queued. Inside a ``plugins`` directory the documented read-only
    layout applies: an escaping ``*.py`` link is the operator-pinned plugin
    file and is allowed; every other escaping entry is refused because the
    import system would create ``__pycache__`` through it. Plugin directories
    are not descended: discovery reads their direct ``*.py`` entries only, and
    the tool writes nothing else there. The scope is kept when the plugin root
    is an in-project *link* to a store directory, so the same layout is judged
    the same way in both spellings.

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

    Cost: one ``scandir`` pass per directory in the state tree and one
    ``resolve`` per link; a regular entry is classified from the directory
    entry's own type and costs no extra ``stat``. ``main`` calls this layer at
    most twice (before anchoring and, for a cross-tree ``--state``, on the tree
    that receives the writes); it is never called per file written and never
    reads file content.
    """
    root = (project_root or get_project_root()).resolve()
    state_dir = root / ".amussis"
    if state_dir.is_symlink():
        resolved = _resolve_state_link(state_dir, root=root)
        if not resolved.is_dir() or not is_within(resolved, root):
            return  # layer one already refused this layout
        start = resolved
    elif not state_dir.is_dir():
        return  # absent, or a file layer one already refused
    else:
        start = state_dir

    pending: list[tuple[Path, int, bool]] = [(start, 0, False)]
    visited: set[Path] = set()
    while pending:
        directory, depth, plugin_scope = pending.pop()
        if directory in visited:
            continue
        visited.add(directory)
        try:
            # scandir answers "link?" and "directory?" from the directory
            # entry's type where the filesystem reports one, so a regular
            # artifact file costs no extra stat. The names are turned into
            # paths here because the iterator must be closed before the walk
            # visits what it found.
            with os.scandir(directory) as scanned:
                entries = [
                    (
                        Path(item.path),
                        item.is_symlink(),
                        item.is_dir(follow_symlinks=False),
                    )
                    for item in scanned
                ]
        except OSError:
            _refuse_state_entry(
                root=root,
                link=directory,
                target=None,
                reason="it cannot be read",
            )
            return  # unreachable: the refusal raises
        for entry, is_link, is_real_dir in entries:
            child_plugin_scope = depth == 0 and entry.name == _PLUGIN_DIR_NAME
            if is_link:
                target = _resolve_state_link(entry, root=root)
                if not is_within(target, root):
                    if plugin_scope and entry.name.endswith(".py"):
                        continue  # the documented read-only plugin layout
                    if not plugin_scope and _is_nofollow_lock_sidecar(entry.name):
                        # The lock helper refuses a symlinked state or plan
                        # sidecar with ``O_NOFOLLOW`` and reports the
                        # lock-specific error; skipping those names keeps one
                        # door and one message. A progression ``.jsonl.lock``
                        # is plain-opened, so it is judged below.
                        continue
                    _refuse_state_entry(
                        root=root,
                        link=entry,
                        target=target,
                        reason="an entry leads outside the project",
                    )
                if not plugin_scope and target.is_dir():
                    # A writer follows this link, so its contents are judged
                    # in the tree the link names. A plugin root keeps its
                    # scope whether it is a real directory or an in-project
                    # link, so the read-only ``*.py`` file layout behaves the
                    # same in both spellings.
                    pending.append((target, depth + 1, child_plugin_scope))
            elif is_real_dir:
                pending.append((entry, depth + 1, child_plugin_scope))


def _resolve_default_path(args: argparse.Namespace) -> None:
    """Fill args.path from detected language or default source path.

    For the review command, the last scan path (stored in state) is used as the
    default so that ``amussis review --prepare`` works on the same scope as
    the preceding scan even when the project files are not under ``src/``.

    The value is always a directory that exists.  ``get_default_scan_path``
    honours the language's ``default_src`` only when it is really there and
    falls back to the project root otherwise, so a root-level project is never
    refused over a ``<root>/src`` nobody named.  Both an auto-detected language
    and an explicit ``--lang`` go through that one rule.
    """
    refuse_empty_target_args(args)
    if getattr(args, "path", None) is not None:
        # An explicit --path is honoured as-is; "" was refused above.
        return
    if not hasattr(args, "path"):
        return
    runtime_root = get_project_root()
    if getattr(args, "command", None) == "review":
        try:
            state_file = state_path(args)
            if state_file:
                saved = load_state(state_file)
                saved_path = saved.get("scan_path")
                if saved_path:
                    args.path = str((runtime_root / saved_path).resolve())
                    return
        except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
            log_best_effort_failure(logger, "resolve default review path from saved state", exc)
    lang = resolve_lang(args)
    default_path = get_default_scan_path(
        project_root=runtime_root,
        default_src=lang.default_src if lang else None,
    )
    args.path = str(default_path)


def _load_shared_runtime(args: argparse.Namespace) -> None:
    """Load config/state and attach shared objects to parsed args."""
    config = load_config()

    state_file = state_path(args)
    state = load_state(state_file)
    _apply_persisted_exclusions(args, config)

    args.runtime = CommandRuntime(config=config, state=state, state_path=state_file)


def _looks_like_amussis_checkout(root: Path) -> bool:
    """Return True when *root* appears to be the amussis source checkout."""
    package_dir = root / "amussis"
    pyproject = root / "pyproject.toml"
    if not package_dir.is_dir() or not (package_dir / "__init__.py").is_file():
        return False
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8")
    except OSError:
        return False
    return 'name = "amussis"' in text or "name='amussis'" in text


def _running_installed_package_from_checkout(
    *,
    cwd_root: Path | None = None,
    module_file: str | Path | None = None,
) -> bool:
    """Detect running an installed package while standing in a repo checkout."""
    root = (cwd_root or get_project_root()).resolve()
    if not _looks_like_amussis_checkout(root):
        return False
    current_module = Path(module_file or __file__).resolve()
    try:
        current_module.relative_to(root)
        return False
    except ValueError:
        return True


def _warn_if_running_installed_package_from_checkout() -> None:
    """Emit a warning when CLI resolution bypasses the current checkout."""
    if not _running_installed_package_from_checkout():
        return
    root = get_project_root().resolve()
    print(
        colorize(
            "  WARNING: running installed amussis package while current directory "
            "looks like the amussis checkout.",
            "yellow",
        ),
        file=sys.stderr,
    )
    print(
        colorize(
            f"  Current checkout: {root}",
            "dim",
        ),
        file=sys.stderr,
    )
    print(
        colorize(
            "  Use `python -m amussis ...` or `./.venv/bin/amussis ...` here "
            "to run the local checkout instead of the installed package.",
            "dim",
        ),
        file=sys.stderr,
    )


def _wants_error_document(args: argparse.Namespace) -> bool:
    """Whether this invocation asked for a JSON payload on stdout.

    Gated on the command rather than applied to every ``--json`` flag:
    ``status --json`` already writes its own refusal document inside the
    command, and emitting here too would put two documents on stdout for one
    request.  ``next --format json`` is the same story with a different flag.
    """
    return getattr(args, "command", None) == "detect" and bool(
        getattr(args, "json", False)
    )


def _command_error_document(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a command that asked for JSON.

    ``detect --json`` refused a bad invocation with prose on stderr and an
    *empty stdout*, so ``amussis detect --json | jq`` got nothing to parse
    and a wrapper could not tell a refusal from a crash.  The shape is the one
    ``status --json`` already writes (``app/commands/status/cmd.py``), so one
    parser reads both, and the prose remedy still reaches stderr through the
    same funnel.
    """
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _resolve_handler(command: str) -> CommandHandler:
    """Resolve a CLI command name to its typed handler callable."""
    return get_command_handlers()[command]


def main() -> None:
    # Ensure Unicode output works on Windows terminals (cp1252 etc.)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                logger.debug(
                    "Skipping stream reconfigure for %s (not supported)",
                    getattr(stream, "name", "<stream>"),
                )

    # Answer --version before building the parser.  Parser construction is the
    # most expensive part of cold start, and the version string needs nothing
    # from it (PLAN-B §3.3).  Mirrors argparse's ``action="version"``: print to
    # stdout and exit 0.
    if len(sys.argv) == 2 and sys.argv[1] in {"--version", "-V"}:
        print(cli_version_string())
        return

    parser = create_parser()
    args = parser.parse_args()
    # Configure the package logger before any command runs so that warnings
    # emitted by the state/plan write path are actually visible.  The global
    # --log-level flag (or AMUSSIS_LOG_LEVEL) decides the level; getattr
    # keeps this working if a future parser drops the flag.
    configure_logging(level=getattr(args, "log_level", None))
    # An operator asking for plugin execution on this invocation.  This is
    # deliberately a flag/env decision and never a value read out of the
    # scanned repository's config file (PLAN-D §1).
    if bool(getattr(args, "trust_plugins", False)):
        set_runtime_trust_all(True)
    if not args.command:
        parser.print_help()
        return

    try:
        # Refuse an empty --path/--state before anything is written or read:
        # Path("") is Path("."), so the value would silently become "the whole
        # project" / "the inferred state file" instead of the caller's intent.
        refuse_empty_target_args(args)
        with runtime_scope() as runtime:
            explicit_state = getattr(args, "state", None)
            pre_anchor_root = get_project_root()
            uses_shared_runtime = args.command not in {"setup", "update-skill"}
            if uses_shared_runtime:
                # Layer one runs before the --state gate below, so a link at a
                # default artifact location is named as the entry that is
                # wrong. Layer two (the nested artifact roots) runs after it.
                _refuse_untrusted_state_top_level(pre_anchor_root)
            explicit_state_file: Path | None = None
            if explicit_state:
                explicit_state_file = resolve_state_path(explicit_state)
                if explicit_state_file is None:
                    _refuse_state_entry(
                        root=pre_anchor_root,
                        link=Path(explicit_state),
                        target=None,
                        reason=(
                            "the --state path is a symlink loop or cannot be resolved"
                        ),
                    )
                else:
                    selected_state_file = Path(explicit_state).absolute()
                    if _explicit_state_escapes_pre_anchor(
                        root=pre_anchor_root,
                        selected=selected_state_file,
                        resolved=explicit_state_file,
                    ):
                        _refuse_state_entry(
                            root=pre_anchor_root,
                            link=selected_state_file,
                            target=explicit_state_file,
                            reason=(
                                "the --state path leads outside the project "
                                "through .amussis"
                            ),
                        )
                    # Containment is judged on the resolved target, but the plan
                    # belongs beside the state location the operator selected:
                    # an in-project symlinked state file must keep queue and plan
                    # together at that spelling.  Escapes never reach this line.
                    runtime.plan_file = plan_path_for_state(selected_state_file)
            if uses_shared_runtime:
                # Layer two runs after the --state gate: a nested link that is
                # the state file the operator selected is reported as the
                # --state escape above, and every other nested artifact path is
                # judged here, before _load_shared_runtime can repair a state
                # file or any handler can create a run directory.
                _refuse_nested_state_entries(pre_anchor_root)
            inferred = _project_root_from_state_path(explicit_state_file)
            if inferred is not None:
                runtime.project_root = inferred
            _warn_if_running_installed_package_from_checkout()

            # Lightweight commands that don't need state/config/exclusions.
            if not uses_shared_runtime:
                handler = _resolve_handler(args.command)
                handler(args)
            else:
                if inferred is not None and inferred != pre_anchor_root:
                    _refuse_untrusted_state_dir(inferred)
                _resolve_default_path(args)
                _load_shared_runtime(args)
                handler = _resolve_handler(args.command)
                if args.command == "scan":
                    # One CLI scan is one process over static package sources:
                    # --by-language merges once per language and each merge used
                    # to rehash ~1600 files. Memoize for this invocation only.
                    with tool_hash_memo_scope():
                        handler(args)
                else:
                    handler(args)
    except CommandError as exc:
        # A command that asked for a JSON payload answers a refusal in the same
        # channel it answered success with: stdout carries the document, stderr
        # carries the prose remedy. The exit code says it a third way.
        if _wants_error_document(args):
            emit_document(_command_error_document(exc))
        emit_error(exc.message)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        # stderr, and the conventional SIGINT code: a Ctrl-C during a machine
        # payload used to print "Interrupted." onto stdout and exit 1, which
        # looks like an ordinary failure to every wrapper script (PLAN-D §3.4).
        emit_interrupted()
        sys.exit(EXIT_INTERRUPTED)


if __name__ == "__main__":
    main()
