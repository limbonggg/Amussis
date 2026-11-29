"""exclude command: add an attested path pattern for the next scan.

The pattern is a scan-time fact. This command records it in the operator
config, logs the attestation, and marks the config stale; it deletes no
records and rewrites no plan, so the published score cannot move before a scan
re-measures it.
"""

from __future__ import annotations

import argparse

# ``tests/commands/test_cmd_exclude.py`` monkeypatches ``state_mod.save_state``
# through this module's namespace, so the import stays as its seam.
from amussis import state as state_mod  # noqa: F401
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
from amussis.base import config as config_mod
from amussis.base.config.operator import (
    OPERATOR_CONFIG_ENV,
    OperatorConfigInTreeError,
    operator_config_in_project,
)
from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine._state.schema import work_items_of
from amussis.engine.work_queue import ATTEST_EXAMPLE


def _matching_open_issue_count(state, pattern: str) -> int:
    """Count the open issues a pattern covers (read-only)."""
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


def cmd_exclude(args: argparse.Namespace) -> None:
    """Add a path pattern to the operator-scoped exclude list.

    The pattern decides what the tool looks at, so it changes the scope of
    every scan from now on -- at least as much as ``suppress`` silences one
    finding at a time, and it removes scope rather than a single record. It
    therefore takes the same anti-gaming attestation ``suppress`` does.
    """
    attestation: str = getattr(args, "attest", None) or ""
    if not validate_attestation(
        attestation,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    ):
        show_attestation_requirement(
            "Exclude",
            attestation,
            ATTEST_EXAMPLE,
            required_phrases=JUDGMENT_ATTESTATION_PHRASES,
            any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
        )
        raise UsageError("Exclude requires a valid attestation.")

    runtime = command_runtime(args)
    config = runtime.config

    # The write destination is checked before anything is marked, recorded or
    # written (D-9c): ``save_operator_config`` refuses an in-tree target
    # itself, but by then the ``needs_rescan`` flag and the audit entry below
    # are already on disk -- an operator who followed the README's
    # ``AMUSSIS_OPERATOR_CONFIG`` advice would get a refusal *and* a
    # project file claiming its scores are stale for a lever that never
    # moved. Refusing here costs nothing the late check does not also catch:
    # same predicate, same exception class, one policy.
    if operator_config_in_project():
        raise UsageError(
            f"could not write operator config: it resolves inside the tree being "
            f"scanned ({config_mod.operator_config_path()}), so the repository "
            f"could edit it. Point {OPERATOR_CONFIG_ENV} outside the project, "
            f"or unset it to use the user-level config."
        )

    affected = _matching_open_issue_count(runtime.state, args.pattern)

    # Audit first (see ``record_attested_lever``): a failed write below leaves
    # a truthful record of an attested attempt, never a moved lever with no
    # record of who authorised it.
    record_attested_lever(
        runtime.state_path,
        command="exclude",
        subject=args.pattern,
        attestation=attestation,
        affected=affected,
    )

    # `exclude` is operator-scoped: it decides what the tool looks at, so it is
    # persisted outside the scanned repository. `save_config` deliberately drops
    # operator-scoped keys, so the pattern never reaches the project config --
    # it is written here and nowhere else (PLAN-D §1.2). The marker lands
    # before the lever: a failed lever write then discloses staleness rather
    # than hiding it, and a failed marker write leaves the lever unmoved.
    config["needs_rescan"] = True
    save_config_or_exit(config)

    def _add_pattern(current: dict) -> None:
        # Runs against the authoritative document read under the
        # operator-config lock: a concurrent ``config set`` between the
        # staleness marker above and this write must survive.
        patterns = current.get("exclude")
        if not isinstance(patterns, list):
            patterns = []
        if args.pattern not in patterns:
            patterns.append(args.pattern)
        current["exclude"] = patterns

    try:
        config_mod.mutate_operator_config(_add_pattern)
    except OperatorConfigInTreeError as exc:
        # Operator-fixable by repointing the env var: usage (2), not failure (1).
        raise UsageError(f"could not write operator config: {exc}") from exc
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc

    print(colorize(f"Added exclude pattern: {args.pattern}", "green"))
    print(
        colorize(
            f"  Recorded in the operator config: {config_mod.operator_config_path()}"
            " -- it applies to ALL projects scanned by this user.",
            "yellow",
        )
    )
    print(
        colorize(
            f"  {affected} matching open issue(s) drop out of scope on the next "
            "scan; their records stay in the state until then.",
            "dim",
        )
    )
    config_warning = check_config_staleness(config)
    if config_warning:
        print(colorize(f"  {config_warning}", "yellow"))


__all__ = ["cmd_exclude"]
