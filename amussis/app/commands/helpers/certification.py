"""Command-layer certification resolution, verdict rendering and remedies."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.config import (
    ConfigView,
    is_certification_policy,
    resolve_certification_policy,
    resolve_target_strict_score,
)
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.base.rounding import display_score_int
from amussis.engine.state_api import (
    CertificationEvaluation,
    certification_blocker_remedy,
    evaluate_certification,
)


def validate_policy_override(raw: object) -> str:
    """Validate an explicit ``--policy`` spelling; invalid input is exit 2."""
    value = raw.strip() if isinstance(raw, str) else raw
    if not is_certification_policy(value):
        raise UsageError(
            f"Invalid --policy {raw!r}; expected one of "
            "certified, mechanical-only."
        )
    return str(value)


def evaluate_command_certification(
    state: Mapping[str, Any],
    config: Mapping[str, Any] | ConfigView | None,
    *,
    policy_override: str | None = None,
) -> CertificationEvaluation:
    """Resolve config policy/target and evaluate the certification gate."""
    target, target_warning = resolve_target_strict_score(config)
    if policy_override is not None:
        policy = validate_policy_override(policy_override)
        policy_warning = None
    else:
        policy, policy_warning = resolve_certification_policy(config)
    warnings = [item for item in (target_warning, policy_warning) if item]
    return evaluate_certification(
        state,
        policy=policy,
        target_strict_score=float(target),
        config_warnings=warnings,
    )


def _blockers(strict_target: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = strict_target.get("blockers")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def blocker_lines(strict_target: Mapping[str, Any]) -> list[str]:
    """One concise line per blocker with its remedy."""
    lines: list[str] = []
    for blocker in _blockers(strict_target):
        code = str(blocker.get("code") or "unknown")
        message = str(blocker.get("message") or "").strip()
        remedy = certification_blocker_remedy(code)
        detail = f"    - [{code}] {message}".rstrip()
        if remedy:
            detail = f"{detail} — {remedy}"
        lines.append(detail)
    return lines


def blocker_codes(strict_target: Mapping[str, Any]) -> list[str]:
    return [str(blocker.get("code") or "unknown") for blocker in _blockers(strict_target)]


def gate_unmet_lines(strict_target: Mapping[str, Any]) -> list[str]:
    """Human gate-unmet explanation with blocker codes, messages and remedies."""
    policy = strict_target.get("policy") or "certified"
    codes = blocker_codes(strict_target)
    headline = (
        f"  Certification gate unmet (policy: {policy}; "
        f"blockers: {', '.join(codes) or 'none'})."
    )
    return [headline, *blocker_lines(strict_target), "  Run `amussis check` for the verdict."]


def render_status_certification_line(
    certification: Mapping[str, Any] | None,
    strict_target: Mapping[str, Any] | None,
) -> None:
    """Concise status terminal certification line."""
    if not isinstance(certification, Mapping):
        return
    status = str(certification.get("status") or "uncertified")
    policy = str(certification.get("policy") or "certified")
    blockers = certification.get("blockers")
    advisory = certification.get("advisory")
    active_codes = [
        str(item.get("code"))
        for item in blockers or []
        if isinstance(item, Mapping)
    ]
    advisory_codes = [
        str(item.get("code"))
        for item in advisory or []
        if isinstance(item, Mapping)
    ]
    line = f"  Certification: {status} (policy {policy})"
    if active_codes:
        line += f" — blockers: {', '.join(active_codes)}"
    if advisory_codes:
        line += f" — advisory: {', '.join(advisory_codes)}"
    style = "green" if status == "certified" else "yellow"
    print(colorize(line, style))


def render_empty_queue_outcome(
    strict: float | None,
    strict_target: Mapping[str, Any] | None,
) -> None:
    """Print the genuine-empty queue outcome, gated by strict_target.met."""
    if (
        isinstance(strict_target, Mapping)
        and strict_target.get("met") is False
    ):
        print(
            colorize(
                "\n  Queue empty, but the strict target is not certified.",
                "yellow",
            )
        )
        for line in gate_unmet_lines(strict_target):
            print(colorize(line, "yellow" if line.startswith("  Certification") else "dim"))
        return
    suffix = (
        f" Strict score: {display_score_int(float(strict))}/100"
        if strict is not None
        else ""
    )
    print(colorize(f"\n  Nothing to do!{suffix}", "green"))


def render_north_star_not_certified(
    strict_shown: float,
    target_strict_score: float,
    strict_target: Mapping[str, Any],
) -> None:
    """North-star outcome when score meets target numerically but gate is unmet."""
    blockers = _blockers(strict_target)
    count = len(blockers)
    noun = "blocker" if count == 1 else "blockers"
    print(
        colorize(
            f"\n  North star: strict {display_score_int(strict_shown)}/100 "
            f"numerically meets target {target_strict_score:.1f}, "
            f"not certified ({count} {noun})",
            "yellow",
        )
    )
    for line in blocker_lines(strict_target):
        print(colorize(line, "yellow"))


__all__ = [
    "blocker_codes",
    "blocker_lines",
    "evaluate_command_certification",
    "gate_unmet_lines",
    "render_empty_queue_outcome",
    "render_north_star_not_certified",
    "render_status_certification_line",
    "validate_policy_override",
]
