"""directives command: view and manage agent directives."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base.config import save_config
from amussis.base.exception_sets import CommandError, EXIT_USAGE
from amussis.base.output.terminal import colorize, format_name_list, safe_display

# The blind packet's path is run-scoped and published by ``review --prepare``
# (it prints ``Blind packet: <path>``), so the example directive names the
# command that prints it rather than a file that moves between runs. Kept
# quote-free of backticks and double quotes: ``directives show`` prints this
# string inside a copy-pasteable ``amussis directives set review "..."`` line.
_REVIEW_EXAMPLE_DIRECTIVE = (
    "Score from the blind packet 'amussis review --prepare' prints."
    " Never read prior scores or targets."
)

# Every phase a directive can hook: the display phases the lifecycle engine
# derives (engine._plan.lifecycle.constants) plus the ``postflight`` catch-all
# the transition emitter falls back to for any non-execute/scan transition
# without an exact match. Single source of truth: ``set``/``unset`` accept
# exactly these names and ``show`` renders exactly these entries.
# Each has: short description, when it fires, example use case.
_PHASES: list[tuple[str, str, str, str]] = [
    (
        "execute",
        "Working the fix queue — code changes, refactors, and fixes.",
        "Fires when the queue fills with work items after triage,\n"
        "    or when you unskip/reopen issues that push back into work mode.",
        "Commit after every 3 fixes. Don't refactor beyond what the issue asks.",
    ),
    (
        "postflight",
        "Catch-all for planning-phase transitions.",
        "Fires for any planning-phase transition (review, assessment, workflow,\n"
        "    triage, review_initial) that has no directive of its own. Never for\n"
        "    execute or scan.",
        "Stop and summarise what you fixed before continuing.",
    ),
    (
        "workflow",
        "Working postflight workflow items — rescans, score communication, bookkeeping.",
        "Fires when workflow items are injected or waiting in the queue\n"
        "    (rescan requests, score-communication steps).",
        "Run the requested rescan and report the score delta before moving on.",
    ),
    (
        "triage",
        "Reading issues, deciding what's real, clustering into a plan.",
        "Fires when workflow items complete and triage stages are injected,\n"
        "    or when review surfaces issues that need strategic decisions.",
        "Open every flagged file before deciding. Skip nothing without reading the code.",
    ),
    (
        "review_initial",
        "First review of a fresh scan — scoring subjective dimensions for the first time.",
        "Fires on a fresh cycle boundary when subjective items are queued unscored;\n"
        "    objective items stay hidden until the initial review completes.",
        "Score each dimension from the code alone. Flag anything you cannot verify.",
    ),
    (
        "assessment",
        "Postflight assessment — re-scoring subjective dimensions after changes.",
        "Fires when subjective items reach the queue outside the initial review\n"
        "    (re-assessment after work landed).",
        "Re-score only the dimensions the landed changes could have affected.",
    ),
    (
        "review",
        "Scoring subjective dimensions — reading code and assessing quality.",
        "Fires when triage has run and the plan needs a subjective re-review, or\n"
        "    when a reassessment is blocked and no workflow or triage work applies.",
        _REVIEW_EXAMPLE_DIRECTIVE,
    ),
    (
        "scan",
        "Running detectors and analyzing the codebase.",
        "Fires when the lifecycle resets to the scan phase after a cycle\n"
        "    completes or when no other phase applies.",
        "Include --skip-slow if this is a mid-cycle rescan.",
    ),
]

_PHASE_NAMES = {name for name, _, _, _ in _PHASES}

_EXAMPLE_DIRECTIVES = {
    "execute": "Commit after every 3 fixes. Don't refactor beyond what the issue asks.",
    "triage": "Open every flagged file before deciding. Skip nothing without reading the code.",
    "review": _REVIEW_EXAMPLE_DIRECTIVE,
}


def cmd_directives(args: argparse.Namespace) -> None:
    """Handle directives subcommands: show, set, unset."""
    action = getattr(args, "directives_action", None)
    if action == "set":
        _directives_set(args)
    elif action == "unset":
        _directives_unset(args)
    else:
        _directives_show(args)


def _directives_show(args: argparse.Namespace) -> None:
    """Show all phases with their directives (if configured)."""
    config = command_runtime(args).config
    messages = config.get("transition_messages", {})
    if not isinstance(messages, dict):
        messages = {}

    active = {
        phase: text
        for phase, text in messages.items()
        if isinstance(text, str) and text.strip()
    }

    print(colorize("\n  Agent Directives\n", "bold"))
    print(
        "  Messages shown to AI agents at lifecycle phase transitions.\n"
        "  Use them to switch models, set constraints, or give context-\n"
        "  specific instructions at key moments in the workflow.\n"
    )

    displayed = 0
    for name, description, when, example_use in _PHASES:
        directive = active.get(name)
        if directive:
            displayed += 1
            marker = colorize("*", "green")
            print(f"  {marker} {colorize(name, 'cyan')}  {description}")
            print(colorize(f"    When: {when}", "dim"))
            print(f"    Directive: {safe_display(directive, limit=0)}")
        else:
            print(f"    {colorize(name, 'cyan')}  {description}")
            print(colorize(f"    When: {when}", "dim"))
            print(colorize(f"    e.g.: {example_use}", "dim"))
        print()

    stale = sorted(phase for phase in active if phase not in _PHASE_NAMES)
    if stale:
        keys = format_name_list(stale, limit=0)
        print(colorize(
            "  Note: configured phase keys that are not directive phases and"
            f" never fire: {keys}\n",
            "yellow",
        ))

    if displayed:
        print(colorize(f"  {displayed} directive{'s' if displayed != 1 else ''} configured.\n", "green"))
    else:
        print(colorize("  No directives configured.\n", "dim"))

    print(colorize("  Examples:", "dim"))
    for phase, text in _EXAMPLE_DIRECTIVES.items():
        print(colorize(f'    amussis directives set {phase} "{text}"', "dim"))
    print()
    print(colorize("  Commands:", "dim"))
    print(colorize('    amussis directives set <phase> "<message>"', "dim"))
    print(colorize("    amussis directives unset <phase>", "dim"))
    print()


def _require_known_phase(phase: str) -> None:
    """Reject an unknown phase before it reaches the config.

    Validation runs against the same table ``show`` renders, so every phase
    ``set``/``unset`` accepts is visible in ``show`` afterwards. Both commands
    call this: without it ``unset nonsense`` answered "no directive set for
    phase 'nonsense'", which implies the phase was valid.
    """
    if phase not in _PHASE_NAMES:
        valid = ", ".join(sorted(_PHASE_NAMES))
        raise CommandError(
            f"unknown phase {phase!r}; valid phases: {valid}", exit_code=EXIT_USAGE
        )


def _directives_set(args: argparse.Namespace) -> None:
    """Set a directive for a lifecycle phase."""
    phase = args.phase
    text = args.message

    _require_known_phase(phase)

    config = command_runtime(args).config
    messages = config.get("transition_messages", {})
    if not isinstance(messages, dict):
        messages = {}
    messages[phase] = text
    config["transition_messages"] = messages

    try:
        save_config(config)
    except OSError as e:
        raise CommandError(f"could not save config: {e}") from e
    print(colorize(f"  Set directive for {phase}:", "green"))
    print(f"    {safe_display(text, limit=0)}")


def _directives_unset(args: argparse.Namespace) -> None:
    """Remove a directive for a lifecycle phase."""
    phase = args.phase

    _require_known_phase(phase)

    config = command_runtime(args).config
    messages = config.get("transition_messages", {})
    if not isinstance(messages, dict):
        messages = {}

    if phase not in messages:
        # The requested end state already holds, so this is a no-op, not a
        # failure -- the same answer ``config unset`` gives for an unset key.
        print(colorize(f"  No directive set for {phase}", "yellow"))
        return

    del messages[phase]
    config["transition_messages"] = messages

    try:
        save_config(config)
    except OSError as e:
        raise CommandError(f"could not save config: {e}") from e
    print(colorize(f"  Removed directive for {phase}", "green"))
