"""CLI context loading helpers for `amussis tree` and `amussis viz`."""

from __future__ import annotations

import json
from pathlib import Path

from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base.output.fallbacks import warn_best_effort
from amussis.state_io import StateModel, load_state


def load_cmd_context(args: object) -> tuple[Path, object | None, dict | None]:
    """Load language config and state from CLI args."""
    lang = resolve_lang(args)
    runtime = command_runtime(args)
    state: StateModel | None = runtime.state
    raw_state: object = state
    if not isinstance(raw_state, dict):
        scan_state_path = runtime.state_path
        try:
            state = load_state(scan_state_path)
        except (OSError, json.JSONDecodeError) as exc:
            warn_best_effort(
                "Could not load scan state for visualization "
                f"({scan_state_path}, {exc.__class__.__name__}: {exc}); "
                "rendering without issue overlays."
            )
            state = None
    return Path(args.path), lang, state


__all__ = ["load_cmd_context"]
