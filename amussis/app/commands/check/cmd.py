"""Read-only certification gate command."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.certification import (
    blocker_codes,
    blocker_lines,
    evaluate_command_certification,
    validate_policy_override,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.lang import load_language_plugins_read_only
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_OK,
    CheckGateUnmetError,
    CommandError,
)
from amussis.base.output.emit import emit_document, emit_warning
from amussis.base.output.terminal import colorize
from amussis.base.rounding import display_score_int


def _json_mode(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )


def _error_payload(exc: CommandError) -> dict[str, object]:
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _build_check_payload(args: argparse.Namespace) -> dict[str, object]:
    policy_override = getattr(args, "policy", None)
    if policy_override is not None:
        validate_policy_override(policy_override)
    runtime = command_runtime(args, read_only=True)
    state = runtime.state
    require_issue_inventory(state)
    load_language_plugins_read_only()
    evaluation = evaluate_command_certification(
        state,
        runtime.settings,
        policy_override=policy_override,
    )
    strict_target = evaluation.strict_target
    met = bool(strict_target.get("met"))
    return {
        "command": "check",
        "ok": met,
        "exit_code": EXIT_OK if met else EXIT_BLOCKED,
        "policy": evaluation.policy,
        "scores": {
            "overall": evaluation.scores.get("overall"),
            "objective": evaluation.scores.get("objective"),
            "strict": evaluation.scores.get("strict"),
            "verified": evaluation.scores.get("verified"),
        },
        "target": evaluation.target,
        "strict_target": strict_target,
        "certification": evaluation.certification,
        "blockers": strict_target.get("blockers", []),
        "warnings": list(evaluation.warnings),
    }


def _render_terminal_check(payload: dict[str, object]) -> None:
    warnings = payload.get("warnings")
    if isinstance(warnings, list):
        for warning in warnings:
            emit_warning(str(warning))
    policy = str(payload.get("policy") or "certified")
    raw_target = payload.get("target")
    target = (
        float(raw_target)
        if isinstance(raw_target, (int, float)) and not isinstance(raw_target, bool)
        else 0.0
    )
    scores = payload.get("scores")
    strict = scores.get("strict") if isinstance(scores, dict) else None
    strict_text = (
        f"{display_score_int(float(strict))}/100" if strict is not None else "n/a"
    )
    if payload.get("ok") is True:
        certification = payload.get("certification")
        status = (
            certification.get("status")
            if isinstance(certification, dict)
            else "certified"
        )
        print(
            colorize(
                f"Check passed: strict {strict_text} meets target {target:.1f} "
                f"(policy {policy}; certification {status})",
                "green",
            )
        )
        return
    strict_target = payload.get("strict_target")
    strict_map = strict_target if isinstance(strict_target, dict) else {}
    codes = blocker_codes(strict_map)
    print(
        colorize(
            f"Check failed: certification gate unmet (policy {policy}; "
            f"strict {strict_text} vs target {target:.1f}; "
            f"blockers: {', '.join(codes) or 'none'})",
            "red",
        )
    )
    for line in blocker_lines(strict_map):
        print(colorize(line, "dim"))


def cmd_check(args: argparse.Namespace) -> None:
    """Evaluate the certification gate without writing state, plan or query."""
    json_mode = _json_mode(args)
    try:
        payload = _build_check_payload(args)
    except CommandError as exc:
        if json_mode:
            emit_document(_error_payload(exc))
        raise
    if json_mode:
        emit_document(payload)
    else:
        _render_terminal_check(payload)
    if payload.get("ok") is not True:
        strict_target = payload.get("strict_target")
        details = {
            "policy": payload.get("policy"),
            "blockers": [
                item
                for item in (
                    strict_target.get("blockers", [])
                    if isinstance(strict_target, dict)
                    else []
                )
                if isinstance(item, dict)
            ],
        }
        codes = blocker_codes(strict_target if isinstance(strict_target, dict) else {})
        raise CheckGateUnmetError(
            f"Check gate unmet (policy {payload.get('policy')}): "
            f"{', '.join(codes) or 'gate blocked'}",
            details=details,
            document_emitted=json_mode,
        )


__all__ = ["cmd_check"]
