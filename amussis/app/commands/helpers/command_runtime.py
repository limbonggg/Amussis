"""Command runtime context helpers for command handlers."""

from __future__ import annotations

import argparse
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from amussis.app.commands.helpers.state import state_path
from amussis.base.config import ConfigView, load_config
from amussis.base.exception_sets import UsageError
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.runtime_state import current_runtime_context
from amussis.base.tool_execution_policy import apply_operator_tool_consent
from amussis.engine.state_api import load_state_preview, load_state_read_only
from amussis.state_io import StateModel, empty_state, load_state, mutate_state

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandRuntime:
    """Explicit runtime dependencies shared by command handlers."""

    config: dict[str, Any]
    state: StateModel
    state_path: Path | None
    settings: ConfigView = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "settings", ConfigView.from_mapping(self.config))


def strip_embedded_state_config(path: Path) -> None:
    """Remove a migrated legacy ``config`` block via ``mutate_state``.

    The state lock and durable-write discipline come from the engine
    door, so a concurrent ``mutate_state`` either lands before this
    strip (and is preserved by it) or after it (and sees the stripped
    document) — never in between, where an unlocked rewrite would
    clobber it. Best-effort: a refused or failed strip (a
    forward-incompatible document, a busy lock) leaves the embedded
    block in place for a later setup instead of failing the command.
    """
    if not path.exists():
        return

    def _strip(state: StateModel) -> None:
        cast(dict[str, Any], state).pop("config", None)

    try:
        mutate_state(_strip, path)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        log_best_effort_failure(
            logger, f"strip migrated config from state file {path}", exc
        )


_MISSING = object()


def _consent_flag_values(
    args: argparse.Namespace, ambient: Any
) -> tuple[object, object] | None:
    if (
        getattr(args, "_by_language_child", False)
        and ambient.untrusted_project is not None
    ):
        return None
    untrusted_flag = getattr(args, "untrusted_project", _MISSING)
    allowed_values = getattr(args, "allow_tool_execution", _MISSING)
    # Consent is established once, never revoked by a later flagless
    # namespace (synthetic/internal callers that omit the attributes):
    # only a namespace that actually carries the attributes (present
    # even when false/None, as the real parser always sets them) may
    # re-establish the decision for a fresh top-level scan.
    if (
        untrusted_flag is _MISSING
        and allowed_values is _MISSING
        and ambient.untrusted_project is not None
    ):
        return None
    return untrusted_flag, allowed_values


def apply_tool_consent(
    args: argparse.Namespace,
    *,
    error_type: type[Exception] = UsageError,
) -> None:
    """Establish the operator tool-execution consent on the ambient runtime.

    Consent comes only from the operator's CLI flags and environment
    (see ``amussis.base.tool_execution_policy``); repository config is
    never consulted. A by-language child inherits the top-level
    runtime's established decision untouched, exactly like the scan
    deadline: ``None`` means "not established yet", so the first child
    establishes it and later ones keep it instead of resetting to the
    opposite policy. *error_type* wraps an invalid operator value; it
    is a caller-supplied error class so each command keeps its own
    failure taxonomy for the same validation message.
    """
    ambient = current_runtime_context()
    flags = _consent_flag_values(args, ambient)
    if flags is None:
        return
    untrusted_flag, allowed_values = flags
    try:
        apply_operator_tool_consent(
            ambient,
            untrusted_flag=cast(
                "bool | None",
                None if untrusted_flag is _MISSING else untrusted_flag,
            ),
            allowed_values=cast(
                "Iterable[str] | str | None",
                None if allowed_values is _MISSING else allowed_values,
            ),
        )
    except ValueError as exc:
        raise error_type(str(exc)) from exc


def load_runtime_state(
    args: argparse.Namespace,
    state_file: Path | None,
    *,
    read_only: bool,
) -> StateModel:
    """Load CLI shared state, previewing plan-resolve recovery in memory."""
    if (
        read_only
        and getattr(args, "command", None) == "plan"
        and getattr(args, "plan_action", None) == "resolve"
    ):
        return cast(StateModel, load_state_preview(state_file))
    loader = load_state_read_only if read_only else load_state
    return cast(StateModel, loader(state_file))


def command_runtime(
    args: argparse.Namespace,
    *,
    read_only: bool = False,
    preview_recovery: bool = False,
    with_state: bool = True,
) -> CommandRuntime:
    """Return runtime context from explicit args.runtime or construct one.

    *read_only* loads config and state without writing anything: no
    config.json migration, no embedded-config strip, no sibling consolidation
    or quarantine. A legacy layout that still needs consolidating is refused
    unless *preview_recovery* asks for an in-memory recovery preview.
    *with_state=False* skips the state load entirely and hands back an empty
    state, for a mode that never reads it.
    """
    apply_tool_consent(args)
    runtime = getattr(args, "runtime", None)
    if isinstance(runtime, CommandRuntime):
        return runtime

    state_file = state_path(args)
    if not with_state:
        config = load_config(read_only=True)
        state = empty_state()
    elif read_only:
        config = load_config(read_only=True)
        loader = load_state_preview if preview_recovery else load_state_read_only
        state = cast(StateModel, loader(state_file))
    else:
        config = load_config(strip_config_fn=strip_embedded_state_config)

        state = load_state(state_file)

    return CommandRuntime(config=config, state=state, state_path=state_file)


def read_only_mode(args: argparse.Namespace) -> bool:
    """True when the invocation promises to leave state, plan and configuration untouched.

    ``status``, ``trend`` and ``gate``, plus the reporting review modes --
    ``review --validate-import``, ``review --coverage`` and the ``--dry-run``
    previews of ``--import`` and ``--merge`` -- read without changing state,
    plan or configuration.
    Loading their runtime write-capably would migrate configuration and
    consolidate or quarantine state before they run, so they load read-only.
    ``status`` may still write its own explicit ``query.json`` reporting
    artifact: that document is the output the command exists to produce, not
    a state change.
    """
    command = getattr(args, "command", None)
    if command in {"status", "trend", "gate"}:
        return True
    if command != "review":
        return False
    if getattr(args, "validate_import_file", None) or getattr(args, "coverage", False):
        return True
    return bool(getattr(args, "dry_run", False)) and bool(
        getattr(args, "merge", False) or getattr(args, "import_file", None)
    )


__all__ = [
    "CommandRuntime",
    "command_runtime",
    "load_runtime_state",
    "read_only_mode",
    "strip_embedded_state_config",
]
