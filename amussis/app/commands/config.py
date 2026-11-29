"""config command: show/set/unset project configuration, migrate operator scope."""

from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
from pathlib import Path

from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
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
    OperatorConfigInTreeError,
    operator_config_in_project,
)
from amussis.base.config.trust import TRUST_ALL_ENV
from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.exception_sets import EXIT_USAGE, CommandError, UsageError
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.tooling import check_config_staleness
from amussis.engine._state.schema import work_items_of
from amussis.engine.work_queue import ATTEST_EXAMPLE
from amussis.state_io import StateModel

#: The contract ``config set`` carries for one attestation-gated operator lever.
#:
#: One row per key the generic setter may write in operator scope. Every member
#: of ``OPERATOR_SCOPE_KEYS`` is therefore decided: the rows here, the
#: refusals in ``_SET_REFUSALS``, and anything else -- a key a future commit
#: adds to the set without writing its policy -- hits the deny-by-default
#: branch in :func:`_config_set` rather than the old generic write.
@dataclass(frozen=True)
class _LeverGate:
    key: str

    #: Label the attestation gate prints. ``exclude`` keeps the exact word
    #: ``amussis exclude`` uses, so the two routes cannot state the
    #: requirement differently.
    label: str

    #: Success line. Sees ``{value}`` (the raw argument) and ``{stored}`` (the
    #: parsed value now in the operator config).
    headline: str

    #: What the value decides from now on -- the consequence the operator has
    #: to read next to the write, not in a manual.
    effect: str

    #: True when the value is a path pattern, so the write drops matching open
    #: issues from scope and the audit entry records how many.
    takes_pattern: bool


_OPERATOR_LEVER_GATES: dict[str, _LeverGate] = {
    gate.key: gate
    for gate in (
        _LeverGate(
            key="exclude",
            label="Exclude",
            headline="Added exclude pattern: {value}",
            effect=(
                "{affected} matching open issue(s) drop out of scope on the "
                "next scan; their records stay in the state until then."
            ),
            takes_pattern=True,
        ),
        _LeverGate(
            key="target_strict_score",
            label="Target strict score",
            headline="Set target_strict_score = {stored} (operator scope)",
            effect=(
                "Every scan this user runs is measured against {stored} from "
                "now on: it is the north-star target and the subjective gate, "
                "so a lower number makes the published score look like it "
                "meets the target. Nothing is re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="badge_path",
            label="Badge path",
            headline="Set badge_path = {stored} (operator scope)",
            effect=(
                "Every scan this user runs writes its scorecard image here "
                "instead, so this path decides where the tool writes on this "
                "machine."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="bandit_skip_tests",
            label="Bandit skip tests",
            headline="Added bandit skip test: {value} (operator scope)",
            effect=(
                "Bandit test {value} is skipped on every scan this user runs: "
                "findings it would produce are never reported, so the security "
                "score no longer charges them."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="large_files_threshold",
            label="Large files threshold",
            headline="Set large_files_threshold = {stored} (operator scope)",
            effect=(
                "This threshold decides which files count as large on every "
                "scan this user runs: a higher number narrows what is "
                "reported, so large-file findings the language default would "
                "produce are never reported and the structural score no "
                "longer charges them (0 restores the language default). "
                "Nothing is re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
        _LeverGate(
            key="props_threshold",
            label="Props threshold",
            headline="Set props_threshold = {stored} (operator scope)",
            effect=(
                "This threshold decides which interfaces count as bloated on "
                "every scan this user runs: a higher number narrows what is "
                "reported, so bloated-interface findings the default of 14 "
                "would produce are never reported and the structural score "
                "no longer charges them (0 restores the default). Nothing is "
                "re-measured until the next scan."
            ),
            takes_pattern=False,
        ),
    )
}

#: Keys the generic ``config set`` route must refuse, with the reason a caller
#: can act on. A key whose value is bookkept by a dedicated command cannot be
#: written honestly by the generic setter: ``amussis suppress`` performs five
#: effects at once (the attestation gate, the ``ignore`` pattern,
#: ``ignore_metadata`` fingerprints, ``needs_rescan``, and pruning the matched
#: records via ``remove_ignored_issues``) and a bare key write reproduces none of
#: them. ``zone_overrides`` is the same shape through ``amussis zone set``
#: (attestation for finding-removing zones, the marker, the exact-file check),
#: and the stored map is one bucket per project -- a raw value write would
#: flatten every project's bucket in one command issued from whichever project
#: happened to be the cwd. Attestation-gating such a write would not make it
#: honest, only a licensed inconsistency, so the answer is refuse-and-point.
#:
#: ``needs_rescan`` is refused for the same reason from the other side: it is the
#: disclosure channel that makes a pending scope lever visible
#: (``base/tooling.py::check_config_staleness`` fires iff it is set), so a manual
#: write -- to ``false``, or an ``unset`` that resets it to its ``false`` default
#: -- revokes the warning every gated lever depends on.
#:
#: The two plugin-trust keys are refused because a strictly better route exists
#: and the generic write is a downgrade, not a shortcut: ``plugins trust`` pins
#: each plugin by path *and* sha256, while ``trust_plugins: true`` authorises
#: every plugin in the scanned tree with no digest check at all.
#:
#: Keys with a dedicated gated command are refused outright rather than
#: partially written. The remaining operator-scoped keys are attestation-gated
#: in ``_OPERATOR_LEVER_GATES`` above; the non-operator keys
#: (``test_roots``, ``issue_noise_budget``) keep their generic write:
#: ``test_roots`` widens test discovery locations while canonical zone rules
#: still decide what counts as a test, and ``issue_noise_budget`` tunes
#: presentation.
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
}

#: Same policy for ``config unset``. ``needs_rescan`` is here because its
#: default is ``False``, so resetting it is exactly the write refused above.
#: ``zone_overrides`` is here because the key holds one bucket per project:
#: popping it from whichever checkout the operator was standing in deletes
#: every project's overrides at once, including projects this run never saw.
#: The honest routes are per-file ``zone clear`` / ``zone adopt`` /
#: ``zone clear --global``. ``{operator_config}`` in a message is substituted
#: at call time so the refusal names the file this run would have rewritten.
#: ``ignore`` stays unsettable on purpose -- no ``unsuppress`` command exists, so
#: ``config unset ignore`` is the only route that lifts a suppression, and lifting
#: one can only widen scope back, never inflate a score.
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


def _usage_error(exc: Exception) -> CommandError:
    """Render an exception's first argument as a clean usage message.

    ``str(KeyError(msg))`` reprs its argument, so the operator saw quotes
    around the message -- ``'Unknown config key: nosuchkey'`` with the leading
    and trailing quote -- for the one class of mistake whose text was written
    to be read verbatim.
    """
    message = exc.args[0] if exc.args else str(exc)
    return CommandError(str(message), exit_code=EXIT_USAGE)


def _config_show(args: argparse.Namespace):
    """Print all config keys with current values and descriptions."""
    config = command_runtime(args).config

    print(colorize("\n  Amussis Configuration\n", "bold"))
    for key, schema in CONFIG_SCHEMA.items():
        value = config.get(key, schema.default)
        is_default = value == schema.default

        # Format display value
        if schema.type is int and key.endswith("_days") and value == 0:
            display = "never (0)"
        elif isinstance(value, list):
            display = ", ".join(value) if value else "(empty)"
        elif isinstance(value, dict):
            display = f"{len(value)} entries" if value else "(empty)"
        else:
            display = str(value)

        scope_tag = (
            colorize(" [operator]", "cyan") if key in OPERATOR_SCOPE_KEYS else ""
        )
        default_tag = colorize(" (default)", "dim") if is_default else ""
        print(f"  {key:<25} {display}{default_tag}{scope_tag}")
        print(colorize(f"  {'':25} {schema.description}", "dim"))
    print()
    print(
        colorize(
            f"  Operator-scoped values are read from {operator_config_path()}",
            "dim",
        )
    )
    print()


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

    # Policy table first: a refused key never reaches any write path, in either
    # scope.
    refusal = _SET_REFUSALS.get(key)
    if refusal is not None:
        raise UsageError(refusal)

    # Operator scope is decided per key by the tables above; nothing in it
    # reaches the generic write. A scope lever written without its gate is the
    # defect this replaced.
    if key in OPERATOR_SCOPE_KEYS:
        gate = _OPERATOR_LEVER_GATES.get(key)
        if gate is None:
            # Deny by default. The only way to land here is to add a key to
            # ``OPERATOR_SCOPE_KEYS`` without writing its policy, and the
            # alternative -- the old generic operator branch -- would make that
            # a silent unaudited lever again.
            raise UsageError(
                f"cannot set {key!r} via config set: it is operator-scoped and "
                "carries no write policy yet, so the generic setter refuses it "
                "rather than moving scope silently. Give it a row in "
                "app/commands/config.py::_OPERATOR_LEVER_GATES (attestation-"
                "gated) or a message in _SET_REFUSALS naming its dedicated "
                "command."
            )
        _config_set_lever(args, gate, value)
        return

    config = command_runtime(args).config
    try:
        set_config_value(config, key, value)
    except (KeyError, ValueError) as e:
        # An unknown key or an unparseable value is bad input, not a failure:
        # The exit-code table defines 2 as "bad flag ... fix the input and
        # retry" (reference/cli.md#exit-codes).
        raise _usage_error(e) from e

    try:
        save_config(config)
    except OSError as e:
        raise CommandError(f"could not save config: {e}") from e
    display = config[key]
    if isinstance(display, int) and key.endswith("_days") and display == 0:
        display = "never (0)"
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
                # A file's trailing newline is formatting, not content.
                attestation = Path(path).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise UsageError(
                    f"could not read attestation file: {path} ({exc})"
                ) from exc
    if not validate_attestation(
        attestation,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    ):
        show_attestation_requirement(
            label,
            attestation,
            ATTEST_EXAMPLE,
            required_phrases=JUDGMENT_ATTESTATION_PHRASES,
            any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
        )
        raise UsageError(f"{label} requires a valid attestation.")
    return attestation or ""


def _matching_open_issue_count(state: StateModel, pattern: str) -> int:
    """Count the open work items this pattern will drop out of scope.

    Same computation as ``app/commands/exclude.py``: the number the operator
    is about to remove from the denominator, stated before the next scan
    hides it.
    """
    issues = work_items_of(state)
    if not isinstance(issues, dict):
        return 0
    return sum(
        1
        for issue in issues.values()
        if isinstance(issue, dict)
        and issue.get("status") == "open"
        and matches_exclusion(str(issue.get("file", "")), pattern)
    )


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

    # Parse before any write. A value the schema rejects changes nothing, so it
    # must not leave a ``needs_rescan`` marker behind either -- a stale flag
    # with no lever behind it spends the disclosure on a lie.
    operator_config = load_operator_config()
    operator_config.setdefault(
        gate.key, copy.deepcopy(CONFIG_SCHEMA[gate.key].default)
    )
    try:
        set_config_value(operator_config, gate.key, value)
    except (KeyError, ValueError) as e:
        # Same bad input as the project-scope branch: operator scope must not
        # answer a different exit code for the same mistake.
        raise _usage_error(e) from e

    runtime = command_runtime(args)

    # The write destination is checked before anything is marked or written.
    # ``save_operator_config`` refuses an in-tree target itself, but by
    # then the ``needs_rescan`` flag below is already on disk: an operator who
    # followed the ``AMUSSIS_OPERATOR_CONFIG`` advice would get a
    # refusal *and* a project file claiming its scores are stale for a lever
    # that never moved (reference/trust.md). Refusing here costs nothing the
    # late check does not also catch -- same predicate, same exception class,
    # one policy.
    if operator_config_in_project():
        raise UsageError(
            f"could not write operator config: it resolves inside the tree being "
            f"scanned ({operator_config_path()}), so the repository could edit it. "
            f"Point {OPERATOR_CONFIG_ENV} outside the project, or unset it to use "
            f"the user-level config."
        )

    stored = operator_config[gate.key]
    affected = (
        _matching_open_issue_count(runtime.state, value)
        if gate.takes_pattern
        else 0
    )
    # A pattern key's audit subject is the pattern the operator typed; anything
    # else is recorded as the value that landed in the operator config.
    subject = value if gate.takes_pattern else str(stored)

    # Audit first (see ``record_attested_lever``): an entry for a lever whose
    # write then fails is a truthful record of an attested attempt, where the
    # old audit-last order could persist a moved lever with no record of who
    # authorised it.
    record_attested_lever(
        runtime.state_path,
        command=f"config set {gate.key}",
        subject=subject,
        attestation=attestation,
        affected=affected,
    )

    # Marked before the operator write, exactly as ``exclude`` orders it: the
    # value changes what the next scan decides, so every score on disk is stale
    # now. The order is deliberate and asymmetric -- a *deliberate* refusal is
    # caught above and leaves nothing behind, while a genuine disk failure below
    # still marks the project stale, because erring toward disclosure is safe
    # and erring toward "fresh" is the silence this gate exists to remove.
    runtime.config["needs_rescan"] = True
    save_config_or_exit(runtime.config)

    def _apply_lever(current: dict) -> None:
        # Re-applied against the authoritative document read under the
        # operator-config lock: a concurrent ``config set``/``exclude``
        # between the parse above and this write must survive, and the
        # list setter's append semantics must run against what is actually
        # on disk, not the parse snapshot.
        current.setdefault(gate.key, copy.deepcopy(CONFIG_SCHEMA[gate.key].default))
        set_config_value(current, gate.key, value)

    try:
        mutate_operator_config(_apply_lever)
    except OperatorConfigInTreeError as e:
        # Operator-fixable by repointing the env var: usage (2), not failure (1).
        raise UsageError(f"could not write operator config: {e}") from e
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


def _config_unset(args: argparse.Namespace):
    """Reset a config key to its default."""
    key = args.config_key

    # Resetting a system-managed key to its default is a write. For
    # ``needs_rescan`` the default is the revocation described in the table;
    # for ``zone_overrides`` it is the cross-project wipe. Both refuse before
    # any operator read or write. ``{operator_config}`` in a table message is
    # substituted here (plain replace, not ``str.format``: a future message may
    # legitimately contain JSON braces) so the refusal names the path this run
    # would have written, not the one active at import time.
    refusal = _UNSET_REFUSALS.get(key)
    if refusal is not None:
        raise UsageError(
            refusal.replace("{operator_config}", str(operator_config_path()))
        )

    if key in OPERATOR_SCOPE_KEYS:
        operator_config = load_operator_config()
        if key not in operator_config:
            print(colorize(f"  {key} is not set in operator scope", "yellow"))
            return

        def _pop(current: dict) -> None:
            current.pop(key, None)

        try:
            # The deletion runs against the authoritative document under the
            # operator-config lock: saving a popped snapshot would re-merge
            # the key from a concurrent writer's update.
            mutate_operator_config(_pop)
        except OperatorConfigInTreeError as e:
            # Same split as the gated write above: an in-tree target is the
            # operator's to fix (repoint the env var), so it is usage (2) with
            # the remedy, not the failure wording. No ordering pre-check is
            # needed here -- ``unset`` writes nothing before this call, so there
            # is no half-written ``needs_rescan`` to protect (pinned by
            # ``test_config_unset_operator_lever_stays_a_plain_reset``).
            raise UsageError(f"could not write operator config: {e}") from e
        except OSError as e:
            raise CommandError(f"could not save operator config: {e}") from e
        print(
            colorize(
                f"  Reset {key} in operator scope (default: "
                f"{CONFIG_SCHEMA[key].default})",
                "green",
            )
        )
        return

    config = command_runtime(args).config
    try:
        unset_config_value(config, key)
    except KeyError as e:
        raise _usage_error(e) from e

    try:
        save_config(config)
    except OSError as e:
        raise CommandError(f"could not save config: {e}") from e
    default = CONFIG_SCHEMA[key].default
    print(colorize(f"  Reset {key} to default ({default})", "green"))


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
    try:
        report = migrate_operator_scope(prune=apply_changes)
    except OSError as e:
        # A genuine write-side disk failure (ENOSPC, EACCES on a valid path)
        # is a real failure (1), never bad input.
        raise CommandError(f"could not write operator config: {e}") from e
    if error := report.get("error"):
        if report.get("stage") == "write":
            raise UsageError(f"could not write operator config: {error}")
        # Read stage, or an untagged error from a future producer.
        raise UsageError(f"could not read project config: {error}")
    if not report["project_config_exists"]:
        print(
            colorize(
                f"  No project config at {report['project_config']} — nothing to migrate.",
                "yellow",
            )
        )
        return

    migrated: dict = report["migrated"]
    kept: list[str] = report["kept_operator"]
    refused: dict = report.get("refused") or {}
    if not migrated and not kept and not refused:
        print(colorize("  Nothing to migrate: no operator-scoped keys found.", "green"))
        return

    if migrated or kept:
        heading = (
            "\n  Migrating operator-scoped settings\n"
            if apply_changes
            else "\n  Operator-scoped settings found (dry run)\n"
        )
        print(colorize(heading, "bold"))
        for key, value in sorted(migrated.items()):
            print(f"  {key:<25} → operator scope  ({safe_display(value, limit=0)})")
        for key in sorted(kept):
            print(
                colorize(
                    f"  {key:<25} kept existing operator value (repo value discarded)",
                    "yellow",
                )
            )

    if refused:
        print(
            colorize(
                "\n  Refused — the repository supplied these, so they stay in the "
                "project\n  file (ignored there) and nothing was written to operator "
                "scope:\n",
                "bold",
            )
        )
        for key, value in sorted(refused.items()):
            # The value is repository-supplied: safe_display strips the control
            # characters a crafted pattern could use to forge the next line of
            # this report, and limit=0 keeps it whole, because the operator has
            # to see exactly what the repo asked for to decide about it.
            print(f"  {key:<25} refused  ({safe_display(value, limit=0)})")
            # The remedy is per-key because the route differs: some keys have a
            # dedicated gated command, the rest are settable under an
            # attestation. Same table the warning logs, so the two cannot
            # disagree about what the operator should do next.
            print(
                colorize(
                    f"{'':27}set it yourself: {MIGRATION_REFUSED_REMEDIES[key]}",
                    "dim",
                )
            )

    print(f"\n  Operator config: {report['operator_config']}")
    # Only a key that actually migrated is popped from the project payload, so
    # "(keys removed)" would be false on a run that refused everything -- the
    # normal run now. "(no keys removed)" describes the mapping, not the bytes:
    # with --yes the file is still rewritten in place, which normalises its
    # formatting and mtime while leaving every key in it.
    if report["pruned"] and migrated:
        print(f"  Project config:  {report['project_config']} (keys removed)")
    else:
        print(f"  Project config:  {report['project_config']} (no keys removed)")
    # Guarded by ``migrated``: a run that refused everything -- the only run the
    # real layer can produce -- never promises a move that this command no longer
    # performs. The branch stays for the report contract, which still carries
    # ``migrated`` for a key that is not in MIGRATION_REFUSED_KEYS.
    if migrated and not apply_changes:
        print(
            colorize(
                "  Re-run with --yes to move these keys and remove them from the "
                "project file.",
                "dim",
            )
        )
    print()
