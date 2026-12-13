"""Command runtime context helpers for command handlers."""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from amussis.app.commands.helpers.state import state_path
from amussis.base.config import ConfigView, load_config
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.state_io import StateModel, load_state, mutate_state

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


def command_runtime(args: argparse.Namespace) -> CommandRuntime:
    """Return runtime context from explicit args.runtime or construct one."""
    runtime = getattr(args, "runtime", None)
    if isinstance(runtime, CommandRuntime):
        return runtime

    config = load_config(strip_config_fn=strip_embedded_state_config)
    state_file = state_path(args)

    state = load_state(state_file)

    return CommandRuntime(config=config, state=state, state_path=state_file)


__all__ = ["CommandRuntime", "command_runtime", "strip_embedded_state_config"]
