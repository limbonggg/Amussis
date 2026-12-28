"""config command: show/set/unset project configuration, migrate operator scope."""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

from amussis.app.commands.helpers.attestation import (
    matching_open_issue_count,
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.app.commands.helpers.state_persistence import (
    save_config_or_exit,
)
from amussis.base.config import (
    CONFIG_SCHEMA,
    OPERATOR_SCOPE_KEYS,
    load_operator_config,
    migrate_operator_scope,
    mutate_operator_config,
    operator_config_path,
    save_config,
    set_config_value,
    unset_config_value,
)
from amussis.base.config.operator import (
    MIGRATION_REFUSED_REMEDIES,
    OPERATOR_CONFIG_ENV,
    operator_config_in_project,
)
from amussis.base.config.trust import TRUST_ALL_ENV
from amussis.base.exception_sets import CommandError, LockTimeoutError, UsageError
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.tooling import check_config_staleness

from amussis.app.commands.config_gates import (  # noqa: F401  (re-exported: one identity)
    _OPERATOR_LEVER_GATES, _PINNED_SET_REFUSALS, _LeverGate,
)
from amussis.app.commands.config_helpers import _invalid_tag, _usage_error
from amussis.app.commands.config_migrate_helpers import (
    print_migration_changes,
    print_migration_footer,
    print_no_project_config,
    print_nothing_to_migrate,
)

_SET_REFUSALS: dict[str, str] = {
    "ignore": (
        "cannot set 'ignore' via config set: suppressing an issue is a decision "
        "with bookkeeping that only 'amussis suppress' performs -- it gates on "
        "an attestation, records ignore_metadata fingerprints, marks the scores "
        "stale, and prunes the matched records. Setting the key by hand does none "
        'of that. Use: amussis suppress <pattern> --attest "<attestation>"'
    ),
    "ignore_metadata": (
        "cannot set 'ignore_metadata' via config set: the fingerprints it holds "
        "are read from the issues a pattern matched, so an honest entry is one "
        "the tool computed while recording the suppression. Use: amussis "
        'suppress <pattern> --attest "<attestation>"'
    ),
    "zone_overrides": (
        "cannot set 'zone_overrides' via config set: an override decides which "
        "detectors run and which findings leave the score, and the stored map "
        "holds one bucket per project (version 2), so a raw value write would "
        "replace every project's overrides with the keys of this command. "
        "'amussis zone set' is the write that audits the decision and lands in "
        "the current project's bucket. Use: amussis zone set <file> <zone> (a "
        'finding-removing zone requires --attest "<attestation>"). Legacy flat '
        "entries stay global to every project until you move one into this "
        "project with amussis zone adopt <file> or remove it with amussis zone "
        "clear --global <file>."
    ),
    "needs_rescan": (
        "cannot set 'needs_rescan' via config set: it is managed by the tools "
        "that change scope. Clearing it by hand hides the 'scores may be stale' "
        "warning that discloses a pending scope lever."
    ),
    "trust_plugins": (
        "cannot set 'trust_plugins' via config set: it authorises loading EVERY "
        "plugin file in the scanned tree with no digest check, so a repository "
        "that swaps a plugin's bytes inherits the approval, and the grant applies "
        "to every project this user scans. 'amussis plugins trust' pins each "
        "plugin by path and sha256 instead, so a changed file is refused until it "
        "is re-approved. Use: amussis plugins trust <path> (no path pins every "
        "plugin in .amussis/plugins), or set "
        f"{TRUST_ALL_ENV}=1 for one run only"
    ),
    "trusted_plugins": (
        "cannot set 'trusted_plugins' via config set: it is the path-to-sha256 "
        "pin map, and an honest pin is a digest the tool computed from the file "
        "it read -- a raw CLI value cannot express one. Use: amussis plugins "
        "trust <path>"
    ),
    **_PINNED_SET_REFUSALS,
}

_UNSET_REFUSALS: dict[str, str] = {
    "needs_rescan": (
        "cannot reset 'needs_rescan' via config unset: its default is False, so "
        "unsetting it clears the 'scores may be stale' warning that discloses a "
        "pending scope lever. It is managed by the tools that change scope."
    ),
    "zone_overrides": (
        "cannot reset 'zone_overrides' via config unset: the key holds one "
        "override map per project (version 2), so a generic reset would delete "
        "every project's overrides at once, including projects this run never "
        "scanned. Legacy flat entries live in the same key and stay global to "
        "every project until adopted or removed. Remove entries one file at a "
        "time: 'amussis zone clear <file>' (this project only), 'amussis zone "
        "adopt <file>' (move a global or legacy entry into this project), or "
        "'amussis zone clear --global <file>' (remove a global or legacy entry "
        "for every project). Operator config: {operator_config}"
    ),
}


def cmd_config(args: argparse.Namespace) -> None:
    """Handle config subcommands: show, set, unset, migrate."""
    action = getattr(args, "config_action", None)
    if action == "set":
        _config_set(args)
    elif action == "unset":
        _config_unset(args)
    elif action == "migrate":
        _config_migrate(args)
    else:
        _config_show(args)


def _config_show(args: argparse.Namespace):
    """Print all config keys with current values and descriptions."""
    runtime = command_runtime(args)

    print(colorize("\n  Amussis Configuration\n", "bold"))
    for key, schema in CONFIG_SCHEMA.items():
        value, usable, clamped = runtime.settings.effective(key)

        if schema.type is int and key.endswith("_days") and value == 0:
            display = "never (0)"
        elif isinstance(value, list):
            display = safe_display(", ".join(value), limit=0) if value else "(empty)"
        elif isinstance(value, dict):
            display = f"{len(value)} entries" if value else "(empty)"
        else:
            display = safe_display(value, limit=0)

        scope_tag = (
            colorize(" [operator]", "cyan") if key in OPERATOR_SCOPE_KEYS else ""
        )
        default_tag = (
            colorize(" (default)", "dim")
            if usable and value == schema.default
            else ""
        )
        invalid_tag = _invalid_tag(usable, clamped)
        print(f"  {key:<25} {display}{default_tag}{invalid_tag}{scope_tag}")
        print(colorize(f"  {'':25} {schema.description}", "dim"))
    print()
    print(
        colorize(
            f"  Operator-scoped values are read from {operator_config_path()}",
            "dim",
        )
    )
    print()


def _save_project_config(config: dict) -> None:
    try:
        save_config(config)
    except LockTimeoutError:
        raise
    except OSError as e:
        raise CommandError(f"could not save config: {e}") from e


def _config_display_value(key: str, value: object) -> object:
    if isinstance(value, int) and key.endswith("_days") and value == 0:
        return "never (0)"
    return value


def _set_operator_key(args: argparse.Namespace, key: str, value: str) -> None:
    gate = _OPERATOR_LEVER_GATES.get(key)
    if gate is None:
        raise UsageError(
            f"cannot set {key!r} via config set: it is operator-scoped and "
            "carries no write policy yet, so the generic setter refuses it "
            "rather than moving scope silently. Give it a row in "
            "app/commands/config.py::_OPERATOR_LEVER_GATES (attestation-"
            "gated) or a message in _SET_REFUSALS naming its dedicated "
            "command."
        )
    _config_set_lever(args, gate, value)


def _config_set(args: argparse.Namespace):
    """Set a config key to a value.

    Operator-scoped keys are written to the operator config, never to the
    project file: a value the scanned repository could edit would not be a
    decision. Inside operator scope every key is decided by a
    table -- refused in ``_SET_REFUSALS``, or attestation-gated in
    ``_OPERATOR_LEVER_GATES`` -- so none of them reaches the generic write
    below.
    """
    key = args.config_key
    value = args.config_value

    refusal = _SET_REFUSALS.get(key)
    if refusal is not None:
        raise UsageError(refusal)

    if key in OPERATOR_SCOPE_KEYS:
        _set_operator_key(args, key, value)
        return

    config = command_runtime(args).config
    try:
        set_config_value(config, key, value)
    except (KeyError, ValueError) as e:
        raise _usage_error(e) from e

    _save_project_config(config)
    display = _config_display_value(key, config[key])
    print(colorize(f"  Set {key} = {display}", "green"))


def _resolve_lever_attestation(args: argparse.Namespace, label: str) -> str:
    """Return the attestation for a gated lever write, or refuse without one.

    One gate for every attestation-gated operator key: the same phrases
    ``suppress`` and ``exclude`` check, the same requirement text on stderr
    (printed under the key's own ``label``), the same exit code. Resolved
    before any state is touched, so an operator who cannot attest never sees a
    partial write.
    """
    attestation = getattr(args, "attest", None)
    if attestation is None:
        path = getattr(args, "attest_from", None)
        if path is not None:
            try:
                attestation = Path(path).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise UsageError(
                    f"could not read attestation file: {path} ({exc})"
                ) from exc
    if not validate_attestation(attestation):
        show_attestation_requirement(label)
        raise UsageError(f"{label} requires a valid attestation.")
    return attestation or ""


def _config_set_lever(
    args: argparse.Namespace, gate: _LeverGate, value: str
) -> None:
    """Write one attestation-gated operator-scope lever.

    Every gated lever does the same five things, in the same order, so no key
    can quietly skip one of them: resolve the attestation, parse the value,
    append the audit entry, mark ``needs_rescan``, write the operator
    config -- then state the global reach out loud.

    The generic operator branch this replaced did none of those: it wrote the
    value and printed it. ``exclude`` was lifted out of that branch first and
    left its four siblings in it, which made ``config set trust_plugins
    true`` -- the grant that authorises ``exec_module()`` on repo-local files
    (``base/config/operator.py:16-19``) -- a silent, unaudited, global
    decision, and made ``target_strict_score`` / ``badge_path`` move the score
    denominator and the write target just as silently. Because none of them set
    ``needs_rescan``, ``base/tooling.py::check_config_staleness`` never fired
    either, so the published score kept reading as fresh after the scope had
    already changed.
    """
    attestation = _resolve_lever_attestation(args, gate.label)

    operator_config = load_operator_config()
    operator_config.setdefault(
        gate.key, copy.deepcopy(CONFIG_SCHEMA[gate.key].default)
    )
    try:
        set_config_value(operator_config, gate.key, value)
    except (KeyError, ValueError) as e:
        raise _usage_error(e) from e

    runtime = command_runtime(args)

    if operator_config_in_project():
        raise UsageError(
            f"could not write operator config: it resolves inside the tree being "
            f"scanned ({operator_config_path()}), so the repository could edit it. "
            f"Point {OPERATOR_CONFIG_ENV} outside the project, or unset it to use "
            f"the user-level config."
        )

    stored = operator_config[gate.key]
    affected = (
        matching_open_issue_count(runtime.state, value)
        if gate.takes_pattern
        else 0
    )
    subject = value if gate.takes_pattern else str(stored)

    record_attested_lever(
        runtime.state_path,
        command=f"config set {gate.key}",
        subject=subject,
        attestation=attestation,
        affected=affected,
    )

    runtime.config["needs_rescan"] = True
    save_config_or_exit(runtime.config)

    def _apply_lever(current: dict) -> None:
        current.setdefault(gate.key, copy.deepcopy(CONFIG_SCHEMA[gate.key].default))
        set_config_value(current, gate.key, value)

    try:
        with translate_operator_config_error():
            mutate_operator_config(_apply_lever)
    except LockTimeoutError:
        raise
    except OSError as e:
        raise CommandError(f"could not save operator config: {e}") from e

    disclosed = {"value": value, "stored": stored, "affected": affected}
    print(colorize(gate.headline.format(**disclosed), "green"))
    print(
        colorize(
            f"  Recorded in the operator config: {operator_config_path()}"
            " -- it applies to ALL projects scanned by this user.",
            "yellow",
        )
    )
    print(colorize(f"  {gate.effect.format(**disclosed)}", "dim"))
    config_warning = check_config_staleness(runtime.config)
    if config_warning:
        print(colorize(f"  {config_warning}", "yellow"))


def _mark_rescan_before_unset(args: argparse.Namespace, key: str) -> None:
    if key != "target_strict_score":
        return
    # Mark and persist the stale disclosure before the lever moves:
    # a failed pop must not leave the pass mark changed with no marker.
    runtime = command_runtime(args)
    runtime.config["needs_rescan"] = True
    save_config_or_exit(runtime.config)


def _pop_operator_config_key(key: str) -> None:
    def _pop(current: dict) -> None:
        current.pop(key, None)

    try:
        with translate_operator_config_error():
            mutate_operator_config(_pop)
    except LockTimeoutError:
        raise
    except OSError as e:
        raise CommandError(f"could not save operator config: {e}") from e


def _unset_operator_scope_key(args: argparse.Namespace, key: str) -> None:
    operator_config = load_operator_config()
    if key not in operator_config:
        print(colorize(f"  {key} is not set in operator scope", "yellow"))
        return
    _mark_rescan_before_unset(args, key)
    _pop_operator_config_key(key)
    print(
        colorize(
            f"  Reset {key} in operator scope (default: "
            f"{CONFIG_SCHEMA[key].default})",
            "green",
        )
    )


def _config_unset(args: argparse.Namespace):
    """Reset a config key to its default."""
    key = args.config_key

    refusal = _UNSET_REFUSALS.get(key)
    if refusal is not None:
        raise UsageError(
            refusal.replace("{operator_config}", str(operator_config_path()))
        )

    if key in OPERATOR_SCOPE_KEYS:
        _unset_operator_scope_key(args, key)
        return

    config = command_runtime(args).config
    try:
        unset_config_value(config, key)
    except KeyError as e:
        raise _usage_error(e) from e

    _save_project_config(config)
    default = CONFIG_SCHEMA[key].default
    print(colorize(f"  Reset {key} to default ({default})", "green"))


def _print_migration_refused(refused: dict) -> None:
    if not refused:
        return
    print(
        colorize(
            "\n  Refused — the repository supplied these, so they stay in the "
            "project\n  file (ignored there) and nothing was written to operator "
            "scope:\n",
            "bold",
        )
    )
    for key, value in sorted(refused.items()):
        print(f"  {key:<25} refused  ({safe_display(value, limit=0)})")
        print(
            colorize(
                f"{'':27}set it yourself: {MIGRATION_REFUSED_REMEDIES[key]}",
                "dim",
            )
        )


def _migration_report(apply_changes: bool) -> dict:
    try:
        return migrate_operator_scope(prune=apply_changes)
    except LockTimeoutError:
        raise
    except OSError as e:
        raise CommandError(f"could not write operator config: {e}") from e


def _check_migration_error(report: dict) -> None:
    if error := report.get("error"):
        if report.get("stage") == "write":
            raise UsageError(f"could not write operator config: {error}")
        raise UsageError(f"could not read project config: {error}")


def _config_migrate(args: argparse.Namespace) -> None:
    """Report the operator-scoped keys a repo ships (``--operator-scope``).

    Every operator-scoped key is refused, so this command copies nothing any
    more (``base/config/operator.py::MIGRATION_REFUSED_KEYS``): a bulk copy
    of a file the scan target owns would make the target's decision a global
    one under the operator's signature. What it does instead is show the
    operator which keys the repository tried to set, keep the evidence in place,
    and name the deliberate per-key command for each.

    Without ``--yes`` this is a dry run: it prints the diff and changes nothing,
    so a destructive rewrite of a file the user owns is always reviewed first.
    """
    if not getattr(args, "operator_scope", False):
        raise UsageError(
            "config migrate requires --operator-scope (the only migration that exists)"
        )
    apply_changes = bool(getattr(args, "yes", False))
    report = _migration_report(apply_changes)
    _check_migration_error(report)
    if not report["project_config_exists"]:
        print_no_project_config(report["project_config"])
        return

    migrated: dict = report["migrated"]
    kept: list[str] = report["kept_operator"]
    refused: dict = report.get("refused") or {}
    if not migrated and not kept and not refused:
        print_nothing_to_migrate()
        return

    print_migration_changes(migrated, kept, apply_changes)
    _print_migration_refused(refused)
    print_migration_footer(report, migrated, apply_changes)
