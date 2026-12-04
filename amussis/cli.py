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

from amussis.base.discovery.paths import is_within
from amussis.app.cli_support.lang_manifest import LANG_NAMES
from amussis.app.cli_support.parser import cli_version_string
from amussis.app.cli_support.parser import create_parser as _create_parser
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.state import (
    refuse_empty_output_arg,
    refuse_empty_target_args,
    state_path,
)
from amussis.app.commands.helpers.state_tree_containment import (
    _refuse_state_entry,
    _resolve_state_link,
    refuse_nested_state_entries,
    refuse_untrusted_state_top_level,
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
    start.  Dispatch still resolves real language configs.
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

    * :func:`refuse_untrusted_state_top_level` judges the directory and its
      direct entries. It runs before the ``--state`` gate, so a link at the
      default artifact location is reported as the entry that is wrong.
    * :func:`refuse_nested_state_entries` walks every directory below the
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

    One layout is exempt inside the canonical ``plugins`` directory: an
    individual ``*.py`` link may leave the project. A plugin is read for its
    digest and executed only under an operator decision (the operator pins the
    file it approved), and nothing is written through it. Every other escaping
    entry -- including a ``plugins/__pycache__`` directory the import system
    would create through -- is refused. The ``plugins`` entry itself is not
    exempt: a directory-level link would make the whole plugin tree
    repository-chosen. Only the direct ``start/plugins`` child is the
    plugin-only scope: its ordinary real and linked subdirectories are pruned
    because discovery reads their direct ``*.py`` entries only, except a
    ``__pycache__`` matched case-insensitively, which is walked as a real
    directory or an in-project link because the import system writes
    predictable bytecode names there. The start directory never receives the
    exemption or the pruning, so ``.amussis/plugins -> .`` cannot turn the
    state tree into the read-only layout. Any other arrival at the canonical
    root is artifact scope and is rescanned without pruning, so an alias to
    the plugin directory cannot hide a write path. The root is identified by
    its resolved path and the direct child is queued by that path, so the
    verdict does not depend on scan order or on the spelling of a case variant
    on a case-insensitive filesystem.

    Cost: one streaming ``scandir`` pass per visited scope plus one
    ``resolve`` per link; regular entries are classified from the directory
    entry's own type, so they cost no extra ``stat``. The walk is bounded per
    invocation by a depth budget (``32`` edges), a unique-path budget
    (``4096``, start included, a dual-scope rescan costing nothing extra) and
    an inspected-entry budget (``100000``), because a repository can ship a
    tree large enough that verifying it is itself the denial of service. No
    directory entry list is materialised in either layer; an over-budget or
    unreadable tree is refused with the existing blocked error naming the
    budget and, when a link was followed to reach it, the followed link as
    ``via:``. It is one bounded pass per gate
    invocation (at most two per CLI invocation: before anchoring and, for a
    cross-tree ``--state``, on the tree that receives the writes). It is not
    per file written; the walk never opens a file.
    """
    refuse_untrusted_state_top_level(project_root)
    refuse_nested_state_entries(project_root)


def _resolve_default_path(args: argparse.Namespace) -> None:
    """Fill args.path from detected language or default source path.

    For the review command, the last scan path (stored in state) is used as the
    default so that ``amussis review --prepare`` works on the same scope as the
    preceding scan even when the project files are not under ``src/``.

    The value is always a directory that exists.  ``get_default_scan_path``
    honours the language's ``default_src`` only when it is really there and
    falls back to the project root otherwise, so a root-level project is never
    refused over a ``<root>/src`` nobody named.  Both an auto-detected language
    and an explicit ``--lang`` go through that one rule.

    ``plugins`` is exempt from the fill: its documented default is the
    plugin directory ``.amussis/plugins`` (applied by the command layer's
    ``_default_plugins_dir``), not a scan target, and filling a scan default
    here would point a bare ``plugins trust`` at the project root instead.
    ``main()`` refuses an empty target before this runs, so the exemption
    does not reopen the empty-``--path`` hole.
    """
    if getattr(args, "command", None) == "plugins":
        return
    refuse_empty_target_args(args)
    if getattr(args, "path", None) is not None:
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


def _wants_error_document(
    args: argparse.Namespace,
    *,
    handler_started: bool = False,
    document_emitted: bool = False,
) -> bool:
    """Whether this invocation's JSON refusal is the funnel's to write.

    Gated on the command rather than applied to every JSON-shaped flag.
    ``detect --json`` and ``backlog --format json`` have no in-command
    emission on their *validation* paths, so the funnel owns those refusals
    -- including one raised before the handler runs.  But ``detect`` also has
    a self-emitting failure path: an external tool (cargo check, cppcheck)
    that printed real findings and then died mid-run.  There the payload
    itself is the machine document -- it already carries
    ``status``/``error_kind``/``message`` -- the refusal travels on stderr
    and the exit code, and a funnel error envelope appended after it would
    corrupt stdout into two JSON documents.  Those raises carry
    ``CommandError(document_emitted=True)``, and the funnel stays out.

    ``status --json`` and ``next --format json`` have handler-time refusal
    paths that write their own document and then re-raise (the scan-required
    gate).  The funnel therefore stays out once the handler has run, so those
    paths keep exactly one document; it assumes the handler-time refusals on
    these commands are the self-emitting ones, and a handler-time refusal
    raised before that emission is outside this seam's contract.  A refusal
    raised *before* dispatch (an empty ``--state``, an untrusted state entry)
    never reaches the in-command emission, so the funnel fills that gap and
    the caller still gets exactly one document.  ``handler_started`` is the
    seam for those two; ``main`` sets it immediately before invoking the
    resolved handler.
    """
    if document_emitted:
        return False
    command = getattr(args, "command", None)
    if command == "detect":
        return bool(getattr(args, "json", False))
    if command == "backlog":
        return getattr(args, "format", "terminal") == "json"
    if command == "status":
        return not handler_started and bool(getattr(args, "json", False))
    if command == "next":
        return not handler_started and getattr(args, "format", "terminal") == "json"
    return False


def _command_error_document(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a command that asked for JSON.

    ``detect --json`` and ``backlog --format json`` refused a bad invocation
    with prose on stderr and an *empty stdout*, so ``... | jq`` got nothing to
    parse and a wrapper could not tell a refusal from a crash.  The shape is
    the one ``status --json`` already writes (``app/commands/status/cmd.py``),
    so one parser reads all of them, and the prose remedy still reaches stderr
    through the same funnel.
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
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                logger.debug(
                    "Skipping stream reconfigure for %s (not supported)",
                    getattr(stream, "name", "<stream>"),
                )

    if len(sys.argv) == 2 and sys.argv[1] in {"--version", "-V"}:
        print(cli_version_string())
        return

    parser = create_parser()
    args = parser.parse_args()
    configure_logging(level=getattr(args, "log_level", None))
    if bool(getattr(args, "trust_plugins", False)):
        set_runtime_trust_all(True)
    if not args.command:
        parser.print_help()
        return

    handler_started = False
    try:
        refuse_empty_target_args(args)
        refuse_empty_output_arg(args)
        with runtime_scope() as runtime:
            explicit_state = getattr(args, "state", None)
            pre_anchor_root = get_project_root()
            refuse_untrusted_state_top_level(pre_anchor_root)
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
                    runtime.plan_file = plan_path_for_state(selected_state_file)
            refuse_nested_state_entries(pre_anchor_root)
            inferred = _project_root_from_state_path(explicit_state_file)
            if inferred is not None:
                runtime.project_root = inferred
            _warn_if_running_installed_package_from_checkout()

            if inferred is not None and inferred != pre_anchor_root:
                _refuse_untrusted_state_dir(inferred)
            _resolve_default_path(args)
            _load_shared_runtime(args)
            handler = _resolve_handler(args.command)
            handler_started = True
            if args.command == "scan":
                with tool_hash_memo_scope():
                    handler(args)
            else:
                handler(args)
    except CommandError as exc:
        if _wants_error_document(
            args, handler_started=handler_started, document_emitted=exc.document_emitted
        ):
            emit_document(_command_error_document(exc))
        emit_error(exc.message)
        sys.exit(exc.exit_code)
    except KeyboardInterrupt:
        emit_interrupted()
        sys.exit(EXIT_INTERRUPTED)


if __name__ == "__main__":
    main()
