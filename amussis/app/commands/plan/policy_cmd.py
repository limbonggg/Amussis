"""Policy subcommand handlers for plan command."""

from __future__ import annotations

import argparse

from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import (
    add_rule,
    load_policy_result,
    remove_rule,
    save_policy,
)


def cmd_policy_dispatch(args: argparse.Namespace) -> None:
    """Dispatch policy subcommand."""
    action = getattr(args, "policy_action", None)
    if action == "add":
        _cmd_policy_add(args)
    elif action == "remove":
        _cmd_policy_remove(args)
    else:
        _cmd_policy_list(args)


def _cmd_policy_add(args: argparse.Namespace) -> None:
    text = getattr(args, "rule_text", "")
    if not text or not text.strip():
        raise UsageError("Rule text is required.")
    result = load_policy_result()
    _print_policy_load_warning(result)
    policy = result.policy
    idx = add_rule(policy, text.strip())
    save_policy(policy)
    print(colorize(f"  Added rule #{idx}: {text.strip()}", "green"))


def _cmd_policy_list(_args: argparse.Namespace) -> None:
    result = load_policy_result()
    _print_policy_load_warning(result)
    policy = result.policy
    rules = policy.get("rules", [])
    if not rules:
        print(colorize("  No project policy rules defined.", "dim"))
        print(colorize('  Add one: amussis plan policy add "rule text"', "dim"))
        return
    print(colorize("  Project Policy Rules", "bold"))
    print()
    for i, rule in enumerate(rules, 1):
        # The policy file is persisted input: a rule may not be a mapping and
        # may have no "text", which ``load_policy_result`` does not reject (it
        # only validates that ``rules`` is a list). Read it defensively so
        # ``policy list`` shows the rule instead of raising KeyError.
        print(f"  {i}. {coerce_mapping(rule).get('text', '')}")
    print()
    print(colorize(
        f"  {len(rules)} rule(s). These are enforced during triage sense-check and review.",
        "dim",
    ))


def _cmd_policy_remove(args: argparse.Namespace) -> None:
    index = getattr(args, "rule_index", None)
    if index is None:
        # The subparser takes the rule number as a POSITIONAL argument, so
        # this branch is unreachable from the CLI (argparse refuses the
        # invocation first).  It stays for programmatic callers, and the
        # message names the argument that actually exists instead of a flag
        # the command never had.
        raise UsageError("rule number is required for remove.")
    result = load_policy_result()
    policy = result.policy
    removed = remove_rule(policy, index)
    if removed is None:
        # A bad index on a malformed file must refuse with empty stdout —
        # keep the load diagnostic inside the refusal instead of printing it.
        suffix = ""
        if not getattr(result, "ok", True):
            detail = getattr(result, "message", "") or "unknown error"
            suffix = f" (malformed policy file: {detail})"
        raise UsageError(f"No rule at index {index}.{suffix}")
    _print_policy_load_warning(result)
    save_policy(policy)
    print(colorize(f"  Removed rule #{index}: {removed}", "green"))


def _print_policy_load_warning(result) -> None:
    if getattr(result, "ok", True):
        return
    detail = getattr(result, "message", "") or "unknown error"
    print(
        colorize(
            f"  Warning: ignoring malformed project policy ({detail}).",
            "yellow",
        )
    )


__all__ = ["cmd_policy_dispatch"]
