"""Central command registry for CLI command handler resolution."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Mapping
from functools import lru_cache

CommandHandler = Callable[[argparse.Namespace], None]


def _load_scan() -> CommandHandler:
    from amussis.app.commands.scan import cmd_scan

    return cmd_scan


def _load_status() -> CommandHandler:
    from amussis.app.commands.status import cmd_status

    return cmd_status


def _load_show() -> CommandHandler:
    from amussis.app.commands.show import cmd_show

    return cmd_show


def _load_next() -> CommandHandler:
    from amussis.app.commands.next import cmd_next

    return cmd_next


def _load_backlog() -> CommandHandler:
    from amussis.app.commands.backlog import cmd_backlog

    return cmd_backlog


def _load_suppress() -> CommandHandler:
    from amussis.app.commands.suppress import cmd_suppress

    return cmd_suppress


def _load_exclude() -> CommandHandler:
    from amussis.app.commands.exclude import cmd_exclude

    return cmd_exclude


def _load_autofix() -> CommandHandler:
    from amussis.app.commands.autofix import cmd_autofix

    return cmd_autofix


def _load_plan() -> CommandHandler:
    from amussis.app.commands.plan import cmd_plan

    return cmd_plan


def _load_detect() -> CommandHandler:
    from amussis.app.commands.detect import cmd_detect

    return cmd_detect


def _load_tree() -> CommandHandler:
    from amussis.app.commands.viz import cmd_tree

    return cmd_tree


def _load_viz() -> CommandHandler:
    from amussis.app.commands.viz import cmd_viz

    return cmd_viz


def _load_move() -> CommandHandler:
    from amussis.app.commands.move import cmd_move

    return cmd_move


def _load_zone() -> CommandHandler:
    from amussis.app.commands.zone import cmd_zone

    return cmd_zone


def _load_review() -> CommandHandler:
    from amussis.app.commands.review import cmd_review

    return cmd_review


def _load_config() -> CommandHandler:
    from amussis.app.commands.config import cmd_config

    return cmd_config


def _load_plugins() -> CommandHandler:
    from amussis.app.commands.plugins import cmd_plugins

    return cmd_plugins


def _load_dev() -> CommandHandler:
    from amussis.app.commands.dev import cmd_dev

    return cmd_dev


def _load_langs() -> CommandHandler:
    from amussis.app.commands.langs import cmd_langs

    return cmd_langs


def _load_export() -> CommandHandler:
    from amussis.app.commands.export import cmd_export

    return cmd_export


def _load_skill() -> CommandHandler:
    from amussis.app.commands.skill import cmd_skill

    return cmd_skill


def _load_gate() -> CommandHandler:
    from amussis.app.commands.gate import cmd_gate

    return cmd_gate


def _load_trend() -> CommandHandler:
    from amussis.app.commands.trend import cmd_trend

    return cmd_trend


def _load_state() -> CommandHandler:
    from amussis.app.commands.state_cmd import cmd_state

    return cmd_state


_HANDLER_LOADERS: dict[str, Callable[[], CommandHandler]] = {
    "scan": _load_scan,
    "status": _load_status,
    "show": _load_show,
    "next": _load_next,
    "backlog": _load_backlog,
    "suppress": _load_suppress,
    "exclude": _load_exclude,
    "autofix": _load_autofix,
    "plan": _load_plan,
    "detect": _load_detect,
    "tree": _load_tree,
    "viz": _load_viz,
    "move": _load_move,
    "zone": _load_zone,
    "review": _load_review,
    "config": _load_config,
    "plugins": _load_plugins,
    "dev": _load_dev,
    "langs": _load_langs,
    "export": _load_export,
    "skill": _load_skill,
    "gate": _load_gate,
    "trend": _load_trend,
    "state": _load_state,
}


class _LazyCommandHandlers(Mapping[str, CommandHandler]):
    """Read-only handler mapping that imports each command on first lookup."""

    def __init__(self, loaders: Mapping[str, Callable[[], CommandHandler]]) -> None:
        self._loaders = loaders
        self._loaded: dict[str, CommandHandler] = {}

    def __getitem__(self, command: str) -> CommandHandler:
        if command not in self._loaded:
            self._loaded[command] = self._loaders[command]()
        return self._loaded[command]

    def __contains__(self, command: object) -> bool:
        return command in self._loaders

    def __iter__(self) -> Iterator[str]:
        return iter(self._loaders)

    def __len__(self) -> int:
        return len(self._loaders)


@lru_cache(maxsize=1)
def get_command_handlers() -> Mapping[str, CommandHandler]:
    """Return cached read-only command handler mapping, loading on lookup."""
    return _LazyCommandHandlers(_HANDLER_LOADERS)


__all__ = ["CommandHandler", "get_command_handlers"]
