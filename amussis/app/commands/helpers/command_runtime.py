"""Command runtime context helpers for command handlers."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.state import state_path
from amussis.base.config import ConfigView, load_config
from amussis.state_io import StateModel, load_state


@dataclass(frozen=True)
class CommandRuntime:
    """Explicit runtime dependencies shared by command handlers."""

    config: dict[str, Any]
    state: StateModel
    state_path: Path | None
    settings: ConfigView = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "settings", ConfigView.from_mapping(self.config))


def command_runtime(args: argparse.Namespace) -> CommandRuntime:
    """Return runtime context from explicit args.runtime or construct one."""
    runtime = getattr(args, "runtime", None)
    if isinstance(runtime, CommandRuntime):
        return runtime

    config = load_config()
    state_file = state_path(args)

    state = load_state(state_file)

    return CommandRuntime(config=config, state=state, state_path=state_file)


__all__ = ["CommandRuntime", "command_runtime"]
