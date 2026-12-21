"""gate command: evaluate project state against a policy-as-code quality gate."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base.exception_sets import UsageError
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.contracts.state_boundary import StateSnapshotView
from amussis.engine.gate import (
    GateEvaluationResult,
    GatePolicy,
    _format_score_pair,
    evaluate_gate,
    state_provenance_warnings,
)


def _load_base_policy(args: argparse.Namespace) -> GatePolicy:
    policy_arg = getattr(args, "policy", None)
    if policy_arg is None:
        return GatePolicy()
    policy_path = Path(policy_arg)
    if not policy_path.exists():
        raise UsageError(f"Gate policy file not found: {policy_path}")
    try:
        return GatePolicy.load_file(policy_path)
    except (OSError, ValueError) as exc:
        raise UsageError(f"Invalid gate policy ({policy_path}): {exc}") from exc


def _resolve_policy(args: argparse.Namespace) -> GatePolicy:
    base = _load_base_policy(args)
    merged: dict[str, object] = {
        "min_strict_score": base.min_strict_score,
        "min_objective_score": base.min_objective_score,
        "max_t1_open": base.max_t1_open,
        "max_total_open": base.max_total_open,
        "max_coverage_warnings": base.max_coverage_warnings,
    }
    flag_map = (
        ("min_strict", "min_strict_score"),
        ("min_objective", "min_objective_score"),
        ("max_t1", "max_t1_open"),
        ("max_open", "max_total_open"),
        ("max_coverage_warnings", "max_coverage_warnings"),
    )
    for flag_name, policy_key in flag_map:
        override = getattr(args, flag_name, None)
        if override is not None:
            merged[policy_key] = override
    try:
        policy = GatePolicy.from_mapping(merged)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    if not policy.has_rules():
        raise UsageError(
            "No gate rules configured. Pass --policy <file> or at least one threshold flag "
            "(--min-strict, --min-objective, --max-t1, --max-open, --max-coverage-warnings)."
        )
    return policy


def _fmt_check_pair(actual: float | int, threshold: float | int) -> tuple[str, str]:
    if isinstance(actual, float) and isinstance(threshold, float):
        return _format_score_pair(actual, threshold)
    actual_s = f"{actual:.1f}" if isinstance(actual, float) else str(actual)
    threshold_s = f"{threshold:.1f}" if isinstance(threshold, float) else str(threshold)
    return actual_s, threshold_s


def _is_json_output(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "json", False)) or getattr(args, "format", None) == "json"


def _render_table(result: GateEvaluationResult) -> str:
    verdict = colorize("PASS", "green") if result.passed else colorize("FAIL", "red")
    lines = [
        f"Quality Gate: {verdict}",
        (
            f"  Strict: {result.strict_score:.1f} | "
            f"Objective: {result.objective_score:.1f} | "
            f"Open: {result.open_count} (T1: {result.t1_open_count}) | "
            f"Coverage Warnings: {result.coverage_warning_count}"
        ),
    ]
    if not result.checks:
        lines.append("  No gate rules configured.")
        return "\n".join(lines)

    lines.append("")
    lines.append(f"  {'STATUS':<6}  {'RULE':<23}  {'ACTUAL':>8}  {'LIMIT':>8}")
    lines.append(f"  {'-' * 6}  {'-' * 23}  {'-' * 8}  {'-' * 8}")
    for check in result.checks:
        tag = colorize("PASS", "green") if check.passed else colorize("FAIL", "red")
        actual_s, threshold_s = _fmt_check_pair(check.actual, check.threshold)
        lines.append(
            f"  {tag}    {check.rule:<23}  "
            f"{actual_s:>8}  {threshold_s:>8}"
        )
    return "\n".join(lines)


def cmd_gate(args: argparse.Namespace) -> None:
    """Evaluate the project state against policy-as-code quality gate rules."""
    policy = _resolve_policy(args)
    state = command_runtime(args, read_only=True).state
    for warning in state_provenance_warnings(state):
        # The warning embeds tool_version and other fields read from
        # .amussis/state.json, which arrives with the checkout: sanitize at
        # the emit boundary so a hostile state cannot inject terminal
        # controls that spoof the provenance warning itself. limit=0 keeps
        # the whole advisory; the JSON document is unaffected.
        print(
            colorize(
                f"  {safe_display(warning, limit=0)}",
                "yellow",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )
    result = evaluate_gate(StateSnapshotView.from_state(state), policy)

    if _is_json_output(args):
        emit_document(result.to_dict())
    else:
        print(_render_table(result))

    if not result.passed:
        sys.exit(1)


__all__ = ["cmd_gate"]
