"""``plan skip`` help, examples and gate bounds must agree with the code.

Two failure modes live here. The first is documentation that describes only
part of a gate: ``--confirm``'s help advertised the more-than-5-items rule while
enforcement additionally demanded ``--reason`` and an attestation carrying two
specific phrases, so the invocation the help implied exited 2 with a requirement
found nowhere in the help. The second is a numeric flag with no floor:
``--review-after 0`` was accepted and written into the skip record, where expiry
is ``current_scan_count >= skipped_at_scan + review_after`` — a threshold in the
past, so the item resurfaced on the next reconciliation while the command
reported a deferral.

These tests read the parser and the handler, never a copy of either, so a change
to one side that misses the other is caught rather than documented.
"""

from __future__ import annotations

import argparse
import shlex

import pytest

from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan.override import skip as skip_mod
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.cli import create_parser


def _subparser(parser: argparse.ArgumentParser, *path: str) -> argparse.ArgumentParser:
    current = parser
    for name in path:
        for action in current._actions:
            if isinstance(action, argparse._SubParsersAction):
                current = action.choices[name]
                break
        else:
            raise AssertionError(f"no subcommand chain for {path!r}")
    return current


def _option_action(
    parser: argparse.ArgumentParser, option: str
) -> argparse.Action:
    for action in parser._actions:
        if option in action.option_strings:
            return action
    raise AssertionError(f"{parser.prog} does not define {option}")


def _epilog_examples(parser: argparse.ArgumentParser, prefix: str) -> list[str]:
    """The example command lines an epilog prints for *prefix*.

    A printed example is what an operator copies, so a line continued with a
    trailing backslash is ONE command: the continuations are joined and the
    backslashes dropped before the caller sees it. Without this, the parse test
    would exercise a truncated command that happens to parse and call it proof.
    """
    lines = (parser.epilog or "").splitlines()
    examples: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line.startswith(prefix):
            continue
        while line.endswith("\\") and index < len(lines):
            line = line[: -1].rstrip() + " " + lines[index].strip()
            index += 1
        examples.append(line)
    return examples


def _skip_help_text(parser: argparse.ArgumentParser) -> str:
    """Everything a reader of ``plan skip --help`` sees, in one string."""
    skip_parser = _subparser(parser, "plan", "skip")
    parts = [skip_parser.description or "", skip_parser.epilog or ""]
    parts.extend(action.help or "" for action in skip_parser._actions)
    return "\n".join(parts)


def test_plan_skip_epilog_examples_parse_as_printed() -> None:
    """Every printed ``plan skip`` example must survive the real parser."""
    parser = create_parser()
    examples = _epilog_examples(
        _subparser(parser, "plan", "skip"), "amussis plan skip"
    )
    assert len(examples) == 3, "the skip epilog prints the three documented forms"

    for example in examples:
        args = parser.parse_args(shlex.split(example)[1:])
        assert args.command == "plan"
        assert args.plan_action == "skip"
        assert args.reason or args.note


def test_plan_skip_confirm_epilog_example_satisfies_enforcement() -> None:
    """The example the help prints must be accepted by the gate it triggers."""
    parser = create_parser()
    confirm_example = next(
        example
        for example in _epilog_examples(
            _subparser(parser, "plan", "skip"), "amussis plan skip"
        )
        if "--confirm" in example
    )
    args = parser.parse_args(shlex.split(confirm_example)[1:])

    assert skip_mod._validate_temporary_skip_confirmation(
        confirm=args.confirm,
        kind="temporary",
        reason=args.reason,
        attestation=args.attest,
    ) is None


def test_plan_skip_help_names_every_phrase_enforcement_checks() -> None:
    """Drift guard: the phrases compared in code must appear in the help.

    The attestation check is a substring match on normalized phrases, so a
    reader cannot discover the required wording by trial and error -- the only
    honest place to put it is the help text itself.
    """
    collapsed = " ".join(_skip_help_text(create_parser()).lower().split())

    for phrase in skip_mod._TEMPORARY_SKIP_ATTESTATION_PHRASES:
        assert phrase in collapsed, f"--confirm attestation phrase {phrase!r} is undocumented"
    for phrase in skip_mod._TRIAGE_SKIP_ATTESTATION_PHRASES:
        assert phrase in collapsed, f"triage-skip attestation phrase {phrase!r} is undocumented"
    for alternative in skip_mod._TRIAGE_SKIP_ATTESTATION_ALTERNATIVES:
        assert any(word in collapsed for word in alternative), (
            f"triage-skip attestation alternative {alternative!r} is undocumented"
        )


def test_plan_skip_confirm_help_names_the_coupling() -> None:
    """``--confirm`` cannot describe itself as a bulk-skip flag alone."""
    confirm_help = (
        _option_action(_subparser(create_parser(), "plan", "skip"), "--confirm").help or ""
    )
    assert "5 items" in confirm_help, "the bulk-skip rule is still documented"
    assert "--reason" in confirm_help
    assert "--attest" in confirm_help


def test_plan_skip_review_after_help_names_when_resurfacing_is_checked() -> None:
    """Help must say resurfacing keys off the lifecycle count, not raw scans.

    Deferred mid-queue scans fold out of ``lifecycle_scan_count``, so a
    reader counting raw scans would expect the skip back sooner than the
    scan reconcile can actually bring it.
    """
    help_text = (
        _option_action(_subparser(create_parser(), "plan", "skip"), "--review-after").help
        or ""
    )
    collapsed = " ".join(help_text.lower().split())
    assert "lifecycle scan count" in collapsed
    assert "threshold set by n" in collapsed
    assert "only boundary scans advance" in collapsed
    assert "deferred mid-queue scans do not" in collapsed


def test_plan_skip_confirm_without_reason_refuses_once_naming_both() -> None:
    """One refusal, both missing halves -- not two round trips to learn one rule."""
    with pytest.raises(skip_mod.CommandError) as excinfo:
        skip_mod._validate_temporary_skip_confirmation(
            confirm=True, kind="temporary", reason=None, attestation=None,
        )
    error = excinfo.value
    assert error.exit_code == EXIT_USAGE
    assert "--reason" in error.message
    assert "--attest" in error.message
    assert error.details["required_flags"] == ["--reason", "--attest"]


@pytest.mark.parametrize("raw", [0, -1, -3])
def test_plan_skip_refuses_a_non_positive_review_after(raw: int) -> None:
    """Zero or negative puts the re-surface threshold in the past.

    ``resurface_stale_skips`` compares ``current_scan_count >= skipped_at_scan +
    review_after``, so such a skip expires on the very next reconciliation: it
    defers nothing while the command prints "Skipped N item(s)" and exits 0. The
    footer is worse company — guarded by a truthy check, it prints nothing for
    ``0`` and "Will re-surface after -3 scan(s)" for a negative.
    """
    with pytest.raises(UsageError) as excinfo:
        skip_mod._validate_review_after(raw)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert str(raw) in excinfo.value.message
    assert "--review-after must be at least 1" in excinfo.value.message
    assert "lifecycle scan count" in excinfo.value.message
    assert "only boundary scans advance" in excinfo.value.message


@pytest.mark.parametrize("raw", [None, 1, 5])
def test_plan_skip_accepts_a_positive_review_after(raw: int | None) -> None:
    """Omitting the flag and any real deferral length both parse through."""
    assert skip_mod._validate_review_after(raw) is None


def test_the_handler_refuses_a_bad_bound_before_it_touches_the_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The floor is enforced on the path, not only in a helper nobody calls."""
    runtime = CommandRuntime(
        config={},
        state={"last_scan": "2026-03-01T00:00:00+00:00", "scan_count": 2, "issues": {}},
        state_path=None,
    )
    monkeypatch.setattr(skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(skip_mod, "require_issue_inventory", lambda _state: True)

    resolved: list[str] = []
    monkeypatch.setattr(
        skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: resolved.append("called") or [],
    )

    with pytest.raises(UsageError, match="--review-after must be at least 1"):
        skip_mod.cmd_plan_skip(
            argparse.Namespace(
                patterns=["review::*"],
                reason=None,
                review_after=0,
                permanent=False,
                false_positive=False,
                note=None,
                attest=None,
                confirm=False,
            )
        )

    assert resolved == [], "a refused skip must not resolve or rewrite anything"


@pytest.mark.parametrize("kind", ["permanent", "false_positive"])
def test_plan_skip_refuses_review_after_for_a_non_temporary_kind(kind: str) -> None:
    """``--review-after`` on a durable skip promises a re-surface that never comes.

    ``resurface_stale_skips`` only resurfaces ``temporary`` entries, so a
    permanent/false-positive record carrying ``review_after`` keeps the
    value forever and the "Marked to re-surface" footer describes exactly
    what will not happen. The combination is user error (exit 2), like the
    non-positive bound: the help already says "(temporary only ...)".
    """
    with pytest.raises(UsageError) as excinfo:
        skip_mod._validate_review_after(3, kind=kind)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--review-after" in excinfo.value.message
    assert "temporary" in excinfo.value.message


@pytest.mark.parametrize("kind", ["temporary", "permanent", "false_positive"])
def test_plan_skip_without_review_after_is_accepted_for_every_kind(kind: str) -> None:
    """Omitting the flag is fine for every kind; only the combination is refused."""
    assert skip_mod._validate_review_after(None, kind=kind) is None


@pytest.mark.parametrize(
    "flags", [{"permanent": True, "false_positive": False}, {"permanent": False, "false_positive": True}]
)
def test_the_handler_refuses_review_after_on_a_durable_kind_before_touching_the_plan(
    monkeypatch: pytest.MonkeyPatch, flags: dict[str, bool]
) -> None:
    """The kind gate is enforced on the path, before anything is resolved or written."""
    runtime = CommandRuntime(
        config={},
        state={"last_scan": "2026-03-01T00:00:00+00:00", "scan_count": 2, "issues": {}},
        state_path=None,
    )
    monkeypatch.setattr(skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(skip_mod, "require_issue_inventory", lambda _state: True)

    called: list[str] = []
    monkeypatch.setattr(
        skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: called.append("called") or [],
    )

    with pytest.raises(UsageError, match="--review-after"):
        skip_mod.cmd_plan_skip(
            argparse.Namespace(
                patterns=["review::*"],
                reason=None,
                review_after=3,
                note="deliberate",
                attest="I have reviewed this and I am not gaming the score.",
                confirm=False,
                **flags,
            )
        )

    assert called == [], "a refused skip must not resolve or rewrite anything"


def test_the_review_after_flag_lands_in_the_field_the_record_writes() -> None:
    """The parser's dest is the one ``skip_items`` stores as ``review_after``."""
    args = create_parser().parse_args(["plan", "skip", "app.py", "--review-after", "3"])
    assert args.plan_action == "skip"
    assert args.review_after == 3
    assert _option_action(_subparser(create_parser(), "plan", "skip"), "--review-after").metavar == "N"
