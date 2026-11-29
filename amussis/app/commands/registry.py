"""Central command registry for CLI command handler resolution."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from functools import lru_cache

CommandHandler = Callable[[argparse.Namespace], None]


def _build_handlers() -> dict[str, CommandHandler]:
    """Import all command modules and build the handler dict on first access."""
    from amussis.app.commands.autofix import cmd_autofix
    from amussis.app.commands.backlog import cmd_backlog
    from amussis.app.commands.config import cmd_config
    from amussis.app.commands.detect import cmd_detect
    from amussis.app.commands.directives import cmd_directives
    from amussis.app.commands.dev import cmd_dev
    from amussis.app.commands.exclude import cmd_exclude
    from amussis.app.commands.langs import cmd_langs
    from amussis.app.commands.move import cmd_move
    from amussis.app.commands.next import cmd_next
    from amussis.app.commands.plan import cmd_plan
    from amussis.app.commands.plugins import cmd_plugins
    from amussis.app.commands.suppress import cmd_suppress
    from amussis.app.commands.review import cmd_review
    from amussis.app.commands.scan import cmd_scan
    from amussis.app.commands.setup import cmd_setup
    from amussis.app.commands.show import cmd_show
    from amussis.app.commands.status import cmd_status
    from amussis.app.commands.update_skill import cmd_update_skill
    from amussis.app.commands.viz import cmd_tree, cmd_viz
    from amussis.app.commands.zone import cmd_zone

    return {
        "scan": cmd_scan,
        "setup": cmd_setup,
        "status": cmd_status,
        "show": cmd_show,
        "next": cmd_next,
        "backlog": cmd_backlog,
        "suppress": cmd_suppress,
        "exclude": cmd_exclude,
        "autofix": cmd_autofix,
        "plan": cmd_plan,
        "detect": cmd_detect,
        "tree": cmd_tree,
        "viz": cmd_viz,
        "move": cmd_move,
        "zone": cmd_zone,
        "review": cmd_review,
        "config": cmd_config,
        "plugins": cmd_plugins,
        "directives": cmd_directives,
        "dev": cmd_dev,
        "langs": cmd_langs,
        "update-skill": cmd_update_skill,
    }


@lru_cache(maxsize=1)
def get_command_handlers() -> dict[str, CommandHandler]:
    """Return cached command handler dict, building on first access."""
    return _build_handlers()


__all__ = ["CommandHandler", "get_command_handlers"]
