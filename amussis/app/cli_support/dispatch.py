"""Dispatch-time CLI helpers extracted from the entry point.

Covers state-path selection, handler invocation, stream setup, command-attempt
telemetry and stderr cleanup. The patchable collaborators (parser, runtime
scope, emitter) stay in ``amussis.cli`` and are passed in at the call site.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.state_tree_containment import (
    _refuse_state_entry,
    refuse_nested_state_entries,
    refuse_untrusted_state_top_level,
)
from amussis.app.commands.registry import CommandHandler, get_command_handlers
from amussis.base.discovery.paths import is_within
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    EXIT_INTERRUPTED,
    EXIT_USAGE,
    CommandError,
)
from amussis.base.output.emit import emit_document
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.pipe_guard import (
    silence_stderr_after_dead_channel,
    silence_stdout_after_broken_pipe,
    write_error_message,
)
from amussis.base.tooling import tool_hash_memo_scope
from amussis.state_io import get_state_dir

logger = logging.getLogger(__name__)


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


def _resolve_explicit_state(
    args: argparse.Namespace,
    pre_anchor_root: Path,
    runtime: Any,
    *,
    resolve_state_path: Callable[[Path | str], Path | None],
    plan_path_for_state: Callable[[Path], Path],
) -> Path | None:
    explicit_state = getattr(args, "state", None)
    if not explicit_state:
        return None
    explicit_state_file = resolve_state_path(explicit_state)
    if explicit_state_file is None:
        _refuse_state_entry(
            root=pre_anchor_root,
            link=Path(explicit_state),
            target=None,
            reason="the --state path is a symlink loop or cannot be resolved",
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
                reason="the --state path leads outside the project through .amussis",
            )
        runtime.plan_file = plan_path_for_state(selected_state_file)
    return explicit_state_file


_ATTEMPT_SUBCOMMAND_DESTS = (
    "plan_action",
    "cluster_action",
    "commit_log_action",
    "policy_action",
    "zone_action",
    "config_action",
    "plugins_action",
    "dev_action",
    "skill_action",
    "state_action",
)

_TRIAGE_STAGE_DESTS = ("stage", "confirm", "stage_prompt", "stage_prompt_preview")


def _attempt_outcome(exit_code: int) -> str:
    """Map a process exit code to its friction-outcome class."""
    return {
        0: "success",
        2: "usage_error",
        3: "blocked_gate",
        EXIT_INTERRUPTED: "interrupted",
    }.get(exit_code, "failure")


def _dest_values(args: argparse.Namespace, dests: tuple[str, ...]) -> list[str]:
    values: list[str] = []
    for dest in dests:
        value = getattr(args, dest, None)
        if isinstance(value, str) and value:
            values.append(value)
    return values


def _attempt_subcommand(args: argparse.Namespace) -> str | None:
    """Derive the subcommand path from argparse dests — never raw argv.

    Only dest *values* are read, so free-form arguments (patterns,
    attestations, notes) cannot reach the envelope. The triage stage
    dests are ``choices``-constrained enums, so appending the stage name
    keeps attempts attributable per stage without recording argument
    content.
    """
    segments = _dest_values(args, _ATTEMPT_SUBCOMMAND_DESTS)
    if segments == ["triage"]:
        stage_values = _dest_values(args, _TRIAGE_STAGE_DESTS)
        if stage_values:
            segments.append(stage_values[0])
    return "/".join(segments) if segments else None


def _record_attempt(
    args: argparse.Namespace,
    *,
    exit_code: int,
    error_code: str | None = None,
    state_dir: Path | None = None,
) -> None:
    """Best-effort ``command_attempt`` append; never raises, never exits.

    ``state_dir`` is captured by ``main`` only after the state-trust gates
    pass, so a refusal raised *by* those gates records nothing — writing
    through an untrusted state tree for observability would reopen the
    hole the gates exist to close. The recorder behind
    ``amussis.state_ops`` re-checks existence and symlinks and swallows
    its own failures; this wrapper additionally absorbs import and
    extraction failures so the funnel's exit code and output cannot move.

    A failed or refused ``plan resolve`` is deliberately not recorded: that
    command's contract is that a refusal leaves the project's state and
    progression artifacts untouched, and observability must not append a
    ``command_attempt`` (or create its lock sidecar) on that path.
    """
    try:
        if state_dir is None:
            return
        command = getattr(args, "command", None)
        if not isinstance(command, str) or not command:
            return
        if (
            command == "plan"
            and getattr(args, "plan_action", None) == "resolve"
            and (exit_code != 0 or error_code is not None)
        ):
            return
        from amussis.state_ops import record_command_attempt

        record_command_attempt(
            command=command,
            subcommand=_attempt_subcommand(args),
            outcome=_attempt_outcome(exit_code),
            exit_code=exit_code,
            error_code=error_code,
            state_dir=state_dir,
        )
    except Exception as exc:  # observability never breaks the product
        logger.debug("command_attempt funnel capture failed: %s", exc)


_GLOBAL_VALUE_OPTIONS = frozenset(
    {"--lang", "--exclude", "--log-level", "--allow-tool-execution"}
)

#: Plan-level options that consume a following token. ``_first_plan_action``
#: uses this to avoid reading an option value (``--state resolve``) as the
#: plan action.
_PLAN_VALUE_OPTIONS = _GLOBAL_VALUE_OPTIONS | frozenset({"--state", "--output"})


def _first_positional_token(
    argv: Sequence[str], value_options: frozenset[str]
) -> tuple[int, str] | None:
    """Return the first positional token's index and value, or ``None``."""
    skip_next = False
    after_separator = False
    for index, token in enumerate(argv):
        if skip_next:
            skip_next = False
            continue
        if not after_separator and token == "--":
            after_separator = True
            continue
        if not after_separator and token.startswith("-"):
            option = token.split("=", 1)[0]
            skip_next = "=" not in token and option in value_options
            continue
        return index, token
    return None


def _first_positional_command(
    argv: Sequence[str], handlers: Mapping[str, object]
) -> str | None:
    """Return the command name at the positional slot, or ``None``.

    argparse's grammar is ``amussis [global options] command ...``: the
    first non-option token that is not an option's value is the command
    slot. Any other token matching a command name (an option value, a
    pattern, a neighbouring word) is not the invoked command — recording
    it would fabricate a phantom attempt. When the slot is occupied by
    something that is not a known command, nothing is recorded: honest
    under-recording beats a fabricated event.
    """
    found = _first_positional_token(argv, _GLOBAL_VALUE_OPTIONS)
    if found is None:
        return None
    _, token = found
    return token if token in handlers else None


def _first_plan_action(
    argv: Sequence[str], handlers: Mapping[str, object]
) -> str | None:
    """Return the first plan action token, skipping plan option values."""
    command_slot = _first_positional_token(argv, _GLOBAL_VALUE_OPTIONS)
    if command_slot is None:
        return None
    command_index, command = command_slot
    if command != "plan" or command not in handlers:
        return None
    action_slot = _first_positional_token(
        argv[command_index + 1 :], _PLAN_VALUE_OPTIONS
    )
    return None if action_slot is None else action_slot[1]


def _command_error_document(exc: CommandError) -> dict[str, object]:
    """Return the common machine-readable command refusal."""
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _argv_requests_json(argv: list[str]) -> bool:
    """Detect a JSON output request before argparse has built a namespace."""
    for index, token in enumerate(argv):
        if token in {"--json", "-J"}:
            return True
        if token in {"--format", "--output-format"}:
            following = argv[index + 1] if index + 1 < len(argv) else ""
            if following == "json":
                return True
        if token.startswith("--format=") or token.startswith("--output-format="):
            if token.split("=", 1)[1] == "json":
                return True
    return False


def _emit_parse_error_document(argv: list[str]) -> None:
    """Emit one JSON refusal without replacing argparse's exit code."""
    if not _argv_requests_json(argv):
        return
    try:
        emit_document(
            _command_error_document(
                CommandError(
                    "Invalid invocation; see the usage message on stderr.",
                    exit_code=EXIT_USAGE,
                    details={
                        "command": _first_positional_command(
                            argv[1:], get_command_handlers()
                        )
                    },
                )
            )
        )
    except (BrokenPipeError, OSError) as exc:
        log_best_effort_failure(logger, "write the JSON usage-error document", exc)
        silence_stdout_after_broken_pipe()


def _record_parse_usage_attempt() -> None:
    """Record an argparse usage error (exit 2) when identifiable.

    ``parse_args`` fails before any dest exists, so the command is
    recovered read-only from the positional slot (see
    :func:`_first_positional_command`). Argv itself is never stored or
    logged — the token only selects the command name. The same read-only
    trust refusals every other write path runs are applied before the
    state directory is resolved, so an untrusted state tree is never
    written through; the recorder's own guards still apply on top.
    Silent on every failure; the caller re-raises the original
    ``SystemExit`` so stderr and exit code stay byte-identical.
    """
    try:
        handlers = get_command_handlers()
        command = _first_positional_command(sys.argv[1:], handlers)
        if command is None:
            return
        refuse_untrusted_state_top_level()
        refuse_nested_state_entries()
        if command == "plan" and _first_plan_action(sys.argv[1:], handlers) == "resolve":
            return
        from amussis.state_ops import record_command_attempt

        record_command_attempt(
            command=command,
            subcommand=None,
            outcome="usage_error",
            exit_code=EXIT_USAGE,
            error_code="usage",
            state_dir=get_state_dir(),
        )
    except Exception as exc:  # observability never breaks the product
        logger.debug("command_attempt parse capture failed: %s", exc)


def _invoke_handler(
    args: argparse.Namespace,
    handler: CommandHandler,
    *,
    emit_error: Callable[[str], None],
) -> None:
    try:
        if args.command == "scan":
            with tool_hash_memo_scope():
                handler(args)
        else:
            handler(args)
    except BrokenPipeError:
        # The entrypoint wrapper owns closed-pipe termination. Keep
        # this exception distinct from genuine output write failures.
        raise
    except OSError as exc:
        # A full device or another genuine write error must remain
        # visible; only a closed pipe is quiet. ``CommandError``
        # subclasses that are also ``OSError`` (``LockTimeoutError``)
        # keep the taxonomy path below and are re-raised untouched.
        if isinstance(exc, CommandError):
            raise
        silence_stdout_after_broken_pipe()
        emit_error(write_error_message(exc))
        sys.exit(EXIT_FAILURE)


def _reconfigure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                logger.debug(
                    "Skipping stream reconfigure for %s (not supported)",
                    getattr(stream, "name", "<stream>"),
                )


def _flush_stderr_quietly() -> None:
    """Flush stderr best-effort so a dead channel never becomes exit 120."""
    try:
        sys.stderr.flush()
    except (OSError, ValueError):
        # A dead stderr must not replace an in-flight exit (for example a
        # CommandError taxonomy exit) raised from a finally block.
        silence_stderr_after_dead_channel()
