"""CLI parser group builders for admin/workflow command families."""

from __future__ import annotations

import argparse
import logging

from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    attestation_requirement_help,
)

from .arg_types import positive_int
from .parser_groups_admin_review import _add_review_parser  # noqa: F401 (re-export)
from .target_path_help import TARGET_PATH_HELP

logger = logging.getLogger(__name__)


def _add_detect_parser(sub, detector_names: list[str]) -> None:
    p_detect = sub.add_parser(
        "detect",
        help="Run a single detector directly (bypass state)",
        epilog=f"detectors: {', '.join(detector_names)}",
    )
    p_detect.add_argument("detector", type=str, help="Detector to run")
    p_detect.add_argument("--top", type=positive_int, default=20, help="Max items to show (default: 20)")
    p_detect.add_argument("--path", type=str, default=None, help=TARGET_PATH_HELP)
    p_detect.add_argument("--json", action="store_true", help="Output as JSON")
    p_detect.add_argument(
        "--fix",
        action="store_true",
        help="Auto-fix detected issues (logs detector only)",
    )
    p_detect.add_argument(
        "--category",
        choices=["imports", "vars", "params", "all"],
        default="all",
        help="Filter unused by category",
    )
    p_detect.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="LOC threshold (large) or similarity (dupes)",
    )
    p_detect.add_argument(
        "--file", type=str, default=None, help="Show deps for specific file"
    )
    p_detect.add_argument(
        "--lang-opt",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Language runtime option override (repeatable)",
    )


def _add_move_parser(sub) -> None:
    p_move = sub.add_parser(
        "move", help="Move a file or directory and update all import references"
    )
    p_move.add_argument(
        "source", type=str, help="File or directory to move (relative to project root)"
    )
    p_move.add_argument("dest", type=str, help="Destination path (file or directory)")
    p_move.add_argument(
        "--dry-run", action="store_true", help="Show changes without modifying files"
    )


def _add_zone_parser(sub) -> None:
    # Deferred so the CLI does not pull the work-queue / zone chains into
    # every invocation's import graph (same reason as `_add_suppress_parser`).
    from amussis.engine.work_queue import (  # noqa: PLC0415
        ATTEST_EXAMPLE,
    )
    from amussis.engine.contracts.zones import (  # noqa: PLC0415
        FINDING_REMOVING_ZONE_VALUES,
    )

    # `--path`/`--state` are accepted on both sides of the subcommand:
    # `zone --state S show` (the historical spelling the CLI resolves before
    # dispatch) and `zone show --state S` (what an operator actually types).
    # A subparser parses into a fresh namespace and copies it over the parent's,
    # so the subcommand copies use SUPPRESS: when the flag is absent there, the
    # value parsed before the subcommand survives instead of being reset.
    def _zone_target_parent(*, suppress: bool) -> argparse.ArgumentParser:
        parent = argparse.ArgumentParser(add_help=False)
        default = argparse.SUPPRESS if suppress else None
        parent.add_argument(
            "--path", type=str, default=default, help=TARGET_PATH_HELP
        )
        parent.add_argument(
            "--state",
            type=str,
            default=default,
            help=(
                "Path to state file; a state file under another tree's "
                ".amussis/ re-anchors the project identity for this command"
            ),
        )
        return parent

    zone_target = _zone_target_parent(suppress=False)
    zone_target_sub = _zone_target_parent(suppress=True)

    p_zone = sub.add_parser(
        "zone",
        help="Show/set/clear/adopt per-file zone classifications",
        parents=[zone_target],
        description=(
            "Zone overrides are project-scoped by default. Global entries "
            "(legacy flat maps and v2 'global') are stored for every project; "
            "a valid zone applies there until removed or adopted, while a "
            "value outside the zone names is ignored by scans and zone show."
        ),
    )
    zone_sub = p_zone.add_subparsers(dest="zone_action")
    zone_sub.add_parser(
        "show",
        help="Show classifications, override sources and scope counts",
        parents=[zone_target_sub],
    )
    # `sorted`: the derived set is a frozenset, so unsorted iteration would make
    # the help text vary between interpreter runs.
    attest_help = (
        "Anti-gaming attestation. Required when the zone removes findings "
        "from any detector or excludes the file from scoring ("
        + ", ".join(sorted(FINDING_REMOVING_ZONE_VALUES))
        + "). "
        + attestation_requirement_help(
            JUDGMENT_ATTESTATION_PHRASES,
            JUDGMENT_ATTESTATION_ALTERNATIVES,
        )
        + " Example: "
        + f'--attest "{ATTEST_EXAMPLE}"'
    )
    z_set = zone_sub.add_parser(
        "set",
        help="Override a file's zone in this project",
        parents=[zone_target_sub],
        description=(
            "Writes this project's bucket only. A matching valid global entry "
            "is shadowed, not removed, and other projects are untouched. An "
            "invalid global value is ignored and is not shadowed."
        ),
    )
    z_set.add_argument("zone_path", type=str, help="Relative file path")
    z_set.add_argument(
        "zone_value",
        type=str,
        help="Zone (production, test, config, generated, script, vendor)",
    )
    z_set.add_argument(
        "--attest",
        type=str,
        default=None,
        help=attest_help,
    )
    z_adopt = zone_sub.add_parser(
        "adopt",
        help="Move a valid global (all-project) override into this project",
        parents=[zone_target_sub],
        description=(
            "Moves one valid global (all-project) entry into this project. "
            "Other projects stop inheriting it; a finding-removing zone "
            "requires --attest and is recorded in the audit log. An invalid "
            "global value is refused; remove it with `zone clear --global`."
        ),
    )
    z_adopt.add_argument("zone_path", type=str, help="Relative file path")
    z_adopt.add_argument(
        "--attest",
        type=str,
        default=None,
        help=attest_help,
    )
    z_clear = zone_sub.add_parser(
        "clear",
        help="Remove this project's override for a file",
        parents=[zone_target_sub],
        description=(
            "Removes this project's entry only; a valid global entry keeps "
            "applying to every project (use --global to remove that one). An "
            "invalid global value is ignored and is removed with --global."
        ),
    )
    z_clear.add_argument("zone_path", type=str, help="Relative file path")
    z_clear.add_argument(
        "--global",
        dest="global_scope",
        action="store_true",
        help=(
            "Remove the global (all-project) entry instead; a valid value "
            "applies to every project, while an invalid value is already "
            "ignored"
        ),
    )


def _add_config_parser(sub) -> None:
    # Deferred so the CLI does not pull the work-queue chain into every
    # invocation's import graph (same reason as `_add_zone_parser`). The gated
    # key list comes from ``base/config/operator.py`` -- the policy's own
    # source, dependency-free for the same reason -- so the help names the keys
    # the handler actually gates instead of a prose copy that can drift.
    from amussis.base.config.operator import (  # noqa: PLC0415
        ATTESTED_OPERATOR_LEVER_KEYS,
        MIGRATION_REFUSED_KEYS,
    )
    from amussis.engine.work_queue import (  # noqa: PLC0415
        ATTEST_EXAMPLE,
    )

    p_config = sub.add_parser("config", help="Show/set/unset project configuration")
    config_sub = p_config.add_subparsers(dest="config_action")
    config_sub.add_parser("show", help="Show all config values")
    c_set = config_sub.add_parser("set", help="Set a config value")
    c_set.add_argument("config_key", type=str, help="Config key name")
    c_set.add_argument("config_value", type=str, help="Value to set")
    # Every operator-scope key is decided by a table in
    # ``app/commands/config.py``: the keys listed below gate on an attestation,
    # ``trust_plugins``/``trusted_plugins`` are refused outright with a pointer
    # at ``amussis plugins trust``, and a non-operator key takes the ordinary
    # write. The flags are accepted on ``config set`` generally -- enforcement
    # is per-key -- so ``--attest`` never trips argparse's ``unrecognized
    # arguments`` on the keys that do not need it.
    c_set.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Anti-gaming attestation. Required when KEY is an operator scope "
            "lever ("
            + ", ".join(sorted(ATTESTED_OPERATOR_LEVER_KEYS))
            + "), each of which applies to every project this user scans. "
            + attestation_requirement_help(
                JUDGMENT_ATTESTATION_PHRASES, JUDGMENT_ATTESTATION_ALTERNATIVES
            )
            + f' Example: --attest "{ATTEST_EXAMPLE}"'
        ),
    )
    c_set.add_argument(
        "--attest-from",
        type=str,
        default=None,
        metavar="PATH",
        help="Read the attestation from a file (--attest takes precedence).",
    )
    c_unset = config_sub.add_parser("unset", help="Reset a config key to default")
    c_unset.add_argument("config_key", type=str, help="Config key name")
    c_migrate = config_sub.add_parser(
        "migrate",
        help="Report operator-scoped keys the repo ships",
        description=(
            "List the operator-scoped settings ("
            + ", ".join(sorted(MIGRATION_REFUSED_KEYS))
            + ") that .amussis/config.json tries to set, and refuse to copy "
            "any of them: they decide what the tool does, so a value the "
            "scanned repository wrote is not the operator's decision and a "
            "bulk copy would make it one (D-8). Each key stays in the project "
            "file, ignored there, and is reported with the deliberate command "
            "that sets it -- 'amussis plugins trust', 'amussis exclude', "
            "'amussis suppress', 'amussis zone set', or "
            "'amussis config set <key> --attest'."
        ),
    )
    c_migrate.add_argument(
        "--operator-scope",
        action="store_true",
        help="Report operator-scoped keys (required)",
    )
    c_migrate.add_argument(
        "--yes",
        action="store_true",
        help=(
            "Rewrite the project file after reporting. Every operator-scoped "
            "key is refused today, so no key is deleted from it either way -- "
            "without this flag the file is not touched at all."
        ),
    )


def _add_plugins_parser(sub) -> None:
    p_plugins = sub.add_parser(
        "plugins",
        help="Inspect and manage which plugin files may execute",
        description=(
            "Plugins are arbitrary Python from the scanned repository. Approval "
            "comes from you (this command, --trust-plugins, or "
            "AMUSSIS_TRUST_PLUGINS=1), never from the repo's config file."
        ),
    )
    plugins_sub = p_plugins.add_subparsers(dest="plugins_action")
    plugins_sub.add_parser(
        "list", help="Show trust state and this project's plugin decision"
    )
    p_trust = plugins_sub.add_parser(
        "trust",
        help="Approve plugin file(s) by path and sha256",
        description=(
            "Approve a plugin file, or every .py file in a directory, by pinning "
            "its resolved path and sha256. Approving a plugin is equivalent to "
            "running its author's code: plugins execute in-process with the "
            "scanner's full privileges -- network, filesystem, and any "
            "credentials in the environment. If the file's contents change, it "
            "is skipped until you approve it again."
        ),
    )
    p_trust.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Plugin file or directory (default: .amussis/plugins)",
    )
    p_untrust = plugins_sub.add_parser(
        "untrust", help="Revoke approval for a plugin file or directory"
    )
    p_untrust.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Plugin file or directory (default: .amussis/plugins)",
    )


def _add_directives_parser(sub) -> None:
    p = sub.add_parser("directives", help="View/set agent directives for phase transitions")
    d_sub = p.add_subparsers(dest="directives_action")
    d_sub.add_parser("show", help="Show all configured directives")
    d_set = d_sub.add_parser("set", help="Set a directive for a lifecycle phase")
    d_set.add_argument("phase", type=str, help="Lifecycle phase name")
    d_set.add_argument("message", type=str, help="Message to show at this transition")
    d_unset = d_sub.add_parser("unset", help="Remove a directive for a lifecycle phase")
    d_unset.add_argument("phase", type=str, help="Lifecycle phase name")


#: Shown in ``autofix --help``.  The live per-language fixer list moved to
#: ``autofix --list``: building the old 12-line epilog resolved every plugin
#: (~190 ms of cold start) to print mostly "none yet" (PLAN-B §3.2).
_AUTOFIX_EPILOG = "fixers: run 'amussis autofix --list'"


def load_lang_config(lang_name: str):
    """Resolve one language config, importing the resolver lazily.

    ``app.commands.helpers.lang`` pulls ``amussis.languages`` in at module
    scope, which would make every ``import amussis.cli`` load the language
    framework.  This indirection keeps that out of the import path while
    preserving the patch seam callers and tests rely on.
    """
    from amussis.app.commands.helpers.lang import (
        load_lang_config as _load_lang_config,
    )

    return _load_lang_config(lang_name)


def _fixer_help_lines(langs: list[str]) -> list[str]:
    # Imported lazily, like ``load_lang_config`` above: this module is on the
    # ``import amussis.cli`` path and must not pull in the language
    # framework at module scope.
    from amussis.app.commands.helpers.lang import LangResolutionError

    fixer_help_lines: list[str] = []
    for lang_name in langs:
        try:
            fixer_names = sorted(load_lang_config(lang_name).fixers.keys())
        except LangResolutionError as exc:
            # A broken plugin degrades to one help line instead of aborting the
            # listing; an unknown name cannot occur here (langs come from the
            # manifest) but is caught by the same class.
            logger.debug("Failed to load fixer metadata for %s: %s", lang_name, exc)
            fixer_help_lines.append(
                f"fixers ({lang_name}): language plugin failed to load ({exc})"
            )
            continue
        fixer_list = ", ".join(fixer_names) if fixer_names else "none yet"
        fixer_help_lines.append(f"fixers ({lang_name}): {fixer_list}")
    return fixer_help_lines


def _add_autofix_parser(sub, langs: list[str]) -> None:
    # ``langs`` is retained for callers that pass the manifest through; the
    # epilog is static so no plugin is resolved here.
    del langs
    p_autofix = sub.add_parser(
        "autofix",
        help="Auto-fix mechanical issues",
        epilog=_AUTOFIX_EPILOG,
    )
    p_autofix.add_argument(
        "fixer",
        nargs="?",
        type=str,
        default=None,
        help="What to fix (run 'autofix --list' to see the options)",
    )
    p_autofix.add_argument(
        "--list",
        action="store_true",
        dest="list_fixers",
        help="List available fixers per language and exit",
    )
    p_autofix.add_argument("--path", type=str, default=None, help=TARGET_PATH_HELP)
    p_autofix.add_argument("--state", type=str, default=None, help="Path to state file")
    p_autofix.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without modifying files",
    )


def _add_viz_parser(sub) -> None:
    p_viz = sub.add_parser("viz", help="Generate interactive HTML treemap")
    p_viz.add_argument("--path", type=str, default=None, help=TARGET_PATH_HELP)
    p_viz.add_argument("--output", type=str, default=None, help="Output file path")
    p_viz.add_argument("--state", type=str, default=None, help="Path to state file")


def _add_dev_parser(sub) -> None:
    p_dev = sub.add_parser("dev", help="Developer utilities")
    dev_sub = p_dev.add_subparsers(dest="dev_action", required=True)
    d_scaffold = dev_sub.add_parser(
        "scaffold-lang", help="Generate a standardized language plugin scaffold"
    )
    d_scaffold.add_argument("name", type=str, help="Language name (snake_case)")
    d_scaffold.add_argument(
        "--extension",
        action="append",
        default=None,
        metavar="EXT",
        help="Source file extension (repeatable, e.g. --extension .go --extension .gomod)",
    )
    d_scaffold.add_argument(
        "--marker",
        action="append",
        default=None,
        metavar="FILE",
        help="Project-root detection marker file (repeatable)",
    )
    d_scaffold.add_argument(
        "--default-src",
        type=str,
        default="src",
        metavar="DIR",
        help="Default source directory for scans (default: src)",
    )
    d_scaffold.add_argument(
        "--force", action="store_true", help="Overwrite existing scaffold files"
    )
    d_scaffold.add_argument(
        "--no-wire-pyproject",
        dest="wire_pyproject",
        action="store_false",
        help="Do not edit pyproject.toml testpaths array",
    )
    d_scaffold.set_defaults(wire_pyproject=True)

    dev_sub.add_parser("test-hermes", help="Test Hermes model switching (switch and switch back)")


def _add_langs_parser(sub) -> None:
    sub.add_parser("langs", help="List all available language plugins with depth and tools")


def _add_update_skill_parser(sub) -> None:
    p = sub.add_parser(
        "update-skill",
        help="Install or update the amussis skill/agent document",
        description=(
            "Install or update a project-local skill document in the current "
            "directory (or AMUSSIS_ROOT). For a personal skill shared across "
            "projects, use: amussis setup --interface <interface>."
        ),
    )
    p.add_argument(
        "interface",
        nargs="?",
        default=None,
        help="Agent interface (amp, claude, codex, cursor, copilot, windsurf, gemini, hermes, droid, opencode, qwen, rovodev). "
        "Auto-detected on updates if omitted.",
    )


def _add_setup_parser(sub) -> None:
    p = sub.add_parser(
        "setup",
        help="Install amussis skill globally for AI coding assistants",
    )
    p.add_argument(
        "--interface",
        default=None,
        choices=["amp", "claude", "codex", "copilot", "gemini", "opencode", "qwen", "rovodev"],
        help="Install for a specific interface only",
    )
