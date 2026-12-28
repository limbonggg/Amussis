"""plugins command: inspect and manage operator plugin trust.

Plugins are arbitrary Python from the scanned repository, so the trust decision
lives with the operator and this command is the only sanctioned way to grant
it. ``plugins list`` also prints the decision for the current project
so "why were my plugins skipped?" has a one-command answer.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.base.config.operator import operator_config_path
from amussis.base.config.trust import (
    TRUST_ALL_ENV,
    describe_trusted_plugins,
    plugin_trust_decision,
    trust_all_enabled,
    trust_plugin_path,
    untrust_plugin_path,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import EXIT_USAGE, CommandError, LockTimeoutError
from amussis.base.output.terminal import colorize
from amussis.sdk import (
    DETECTOR_ENTRYPOINT_GROUP,
    LANGUAGE_ENTRYPOINT_GROUP,
    discover_entrypoint_plugins,
)

logger = logging.getLogger(__name__)


def cmd_plugins(args: argparse.Namespace) -> None:
    """Handle ``plugins list|trust|untrust``."""
    action = getattr(args, "plugins_action", None)
    if action == "trust":
        _plugins_trust(args)
    elif action == "untrust":
        _plugins_untrust(args)
    else:
        _plugins_list(args)


def _print_global_trust() -> None:
    if trust_all_enabled():
        print(
            colorize(
                f"  global: ALL plugins trusted for this process "
                f"({TRUST_ALL_ENV}=1 or --trust-plugins)",
                "yellow",
            )
        )
        return
    print("  global: not set (only plugins pinned below may load)")


def _print_approved_plugins(pins: list[dict[str, str]]) -> None:
    if not pins:
        print("\n  approved plugins: (none)")
        return
    print("\n  approved plugins (path pinned by sha256):")
    for entry in pins:
        label = {"ok": "ok", "changed": "CHANGED", "missing": "missing"}[
            entry["status"]
        ]
        colour = "green" if entry["status"] == "ok" else "yellow"
        print(f"    {colorize(label, colour)} {entry['path']}")
        if entry["status"] != "ok":
            print(
                colorize(
                    f"      pinned {entry['pinned'] or '(none)'} "
                    f"now {entry['actual'] or '(unreadable)'}",
                    "dim",
                )
            )


def _print_project_plugins(project_plugins: Path) -> None:
    print(f"\n  current project plugins: {project_plugins}")
    if not project_plugins.is_dir():
        print(colorize("    (directory does not exist)", "dim"))
        return
    candidates = sorted(project_plugins.glob("*.py"))
    if not candidates:
        print(colorize("    (no .py files)", "dim"))
    for candidate in candidates:
        decision = plugin_trust_decision(candidate)
        if decision.allowed:
            print(
                colorize(
                    f"    would load ({decision.reason}) {candidate.name}", "green"
                )
            )
        else:
            print(
                colorize(
                    f"    would skip ({decision.reason}) {candidate.name}", "yellow"
                )
            )


def _print_entrypoint_plugins() -> None:
    print("\n  installed entry-point plugins (read-only discovery):")
    ep_groups = (
        ("detectors", DETECTOR_ENTRYPOINT_GROUP),
        ("languages", LANGUAGE_ENTRYPOINT_GROUP),
    )
    found_any_ep = False
    for kind_label, group in ep_groups:
        for desc in discover_entrypoint_plugins(group=group):
            found_any_ep = True
            error = desc.get("error")
            if error:
                print(
                    f"    [{kind_label}] {desc['name']}: "
                    f"{colorize(str(error), 'red')}"
                )
                continue
            print(
                f"    [{kind_label}] {desc['name']} -> {desc['value']} "
                f"({colorize('untrusted', 'dim')})"
            )
    if not found_any_ep:
        print(colorize("    (none installed)", "dim"))


def _plugins_list(args: argparse.Namespace) -> None:
    """Show the trust model, pinned plugins, and this project's decision."""
    del args
    print(colorize("\n  Plugin trust\n", "bold"))
    _print_global_trust()
    _print_approved_plugins(describe_trusted_plugins())
    project_plugins = Path(get_project_root()) / ".amussis" / "plugins"
    _print_project_plugins(project_plugins)
    _print_entrypoint_plugins()
    print(f"\n  operator config: {operator_config_path()}")
    print()


def _default_plugins_dir() -> str:
    return str(Path(get_project_root()) / ".amussis" / "plugins")


def _plugins_trust(args: argparse.Namespace) -> None:
    """Pin a plugin file, or every plugin in a directory, by sha256."""
    raw = getattr(args, "path", None) or _default_plugins_dir()
    try:
        with translate_operator_config_error():
            pinned = trust_plugin_path(raw)
    except ValueError as exc:
        raise CommandError(str(exc), exit_code=EXIT_USAGE) from exc
    except LockTimeoutError:
        raise  # taxonomy: lock contention keeps exit 3 
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc

    print(colorize(f"  Approved {len(pinned)} plugin file(s):", "green"))
    for plugin_file in pinned:
        print(f"    {plugin_file}")
    print(
        colorize(
            "  These exact files will execute on the next scan. If their contents "
            "change, they are skipped until you approve them again.",
            "dim",
        )
    )


def _plugins_untrust(args: argparse.Namespace) -> None:
    """Remove pinned approvals for a file, or for every file in a directory."""
    raw = getattr(args, "path", None) or _default_plugins_dir()
    try:
        with translate_operator_config_error():
            removed = untrust_plugin_path(raw)
    except LockTimeoutError:
        raise  # taxonomy: lock contention keeps exit 3 
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc
    target = Path(raw).expanduser().resolve()
    if removed:
        print(colorize(f"  Revoked {removed} approval(s) under {target}", "green"))
        return
    print(colorize(f"  Nothing was approved for {target}", "yellow"))


__all__ = ["cmd_plugins"]
