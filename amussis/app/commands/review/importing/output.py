"""Output and rendering helpers for review imports."""

from __future__ import annotations

import sys
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.base.enums import Status
from amussis.base.output.terminal import format_name_list, safe_display
from amussis.base.shell_quoting import quote_shell_arg
from amussis.state_io import StateModel, work_items_of
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    AssessmentImportPolicy,
)

from amussis.intelligence.review.importing.policy import (
    ATTESTED_EXTERNAL_ATTEST_EXAMPLE,
    assessment_mode_label,
)


def _print_import_error_hints(
    errors: list[str],
    *,
    import_file: str,
    colorize_fn,
) -> None:
    """Print actionable retry commands for common import policy failures."""
    joined = " ".join(err.lower() for err in errors)
    quoted_import = quote_shell_arg(import_file)
    import_cmd = (
        "amussis review --import "
        f"{quoted_import} --attested-external --attest "
        f"\"{ATTESTED_EXTERNAL_ATTEST_EXAMPLE}\""
    )
    validate_cmd = (
        "amussis review --validate-import "
        f"{quoted_import} --attested-external --attest "
        f"\"{ATTESTED_EXTERNAL_ATTEST_EXAMPLE}\""
    )
    issues_only_cmd = f"amussis review --import {quoted_import}"

    if "--attested-external requires a non-empty --attest" in joined:
        print(
            colorize_fn(
                "  Hint: rerun with a substantive --attest statement:",
                "yellow",
            ),
            file=sys.stderr,
        )
        print(colorize_fn(f"    `{import_cmd}`", "dim"), file=sys.stderr)
        print(
            colorize_fn(
                f"  Preflight without state changes: `{validate_cmd}`",
                "dim",
            ),
            file=sys.stderr,
        )
        return

    if "--operator-attested requires a non-empty --attest" in joined:
        op_cmd = (
            f"amussis review --import {quoted_import} --operator-attested "
            f'--attest "{ATTESTED_EXTERNAL_ATTEST_EXAMPLE}"'
        )
        print(
            colorize_fn(
                "  Hint: rerun with a substantive --attest statement:",
                "yellow",
            ),
            file=sys.stderr,
        )
        print(colorize_fn(f"    `{op_cmd}`", "dim"), file=sys.stderr)
        return

    if "--manual-override requires --attest" in joined:
        override_cmd = (
            f"amussis review --import {quoted_import} --manual-override "
            '--attest "Manual override after reviewing the blind-packet findings."'
        )
        print(
            colorize_fn(
                "  Hint: rerun with a substantive --attest statement:",
                "yellow",
            ),
            file=sys.stderr,
        )
        print(colorize_fn(f"    `{override_cmd}`", "dim"), file=sys.stderr)
        return

    if (
        "--attested-external requires valid blind packet provenance" in joined
        or "supports runner='claude'" in joined
    ):
        print(
            colorize_fn(
                "  Hint: if provenance is valid, rerun with:",
                "yellow",
            ),
            file=sys.stderr,
        )
        print(colorize_fn(f"    `{import_cmd}`", "dim"), file=sys.stderr)
        print(
            colorize_fn(
                f"  Preflight without state changes: `{validate_cmd}`",
                "dim",
            ),
            file=sys.stderr,
        )
        print(
            colorize_fn(
                f"  Issues-only fallback: `{issues_only_cmd}`",
                "dim",
            ),
            file=sys.stderr,
        )


def print_import_load_errors(
    errors: list[str],
    *,
    import_file: str,
    colorize_fn,
) -> None:
    """Print import payload validation errors and actionable hints.

    A policy error embeds payload provenance text (the rejected ``kind`` or
    ``runner``), so each message is sanitised before it is printed: one error
    stays one line, whatever the payload spelled.
    """
    for err in errors:
        print(
            colorize_fn(f"  Error: {safe_display(err, limit=0)}", "red"),
            file=sys.stderr,
        )
    _print_import_error_hints(errors, import_file=import_file, colorize_fn=colorize_fn)


def print_coverage_warnings(warnings: list[str], *, colorize_fn) -> None:
    """Print dropped or degraded coverage/usage items.

    ``--allow-partial`` drops invalid payload entries, and packet joins can
    degrade to unknown when trusted evidence is unsafe or stale. Either way
    the loss must be visible, not silent, or an unsafe/unbound path would look
    accepted. Each problem keeps its own line.
    """
    for warning in warnings:
        print(
            colorize_fn(f"  Warning: {safe_display(warning, limit=0)}", "yellow"),
            file=sys.stderr,
        )


def print_assessment_mode_banner(
    policy: AssessmentImportPolicy,
    *,
    colorize_fn,
) -> None:
    """Print the selected assessment import mode to make policy explicit."""
    policy_model = AssessmentImportPolicyModel.from_mapping(policy)
    mode = policy_model.mode.strip().lower()
    assessments_present = bool(policy_model.assessments_present)
    if not assessments_present and mode == "none":
        return
    style = "yellow" if mode in {"manual_override", "issues_only"} else "dim"
    print(colorize_fn(f"  Assessment import mode: {assessment_mode_label(policy)}", style))


def print_assessment_policy_notice(
    policy: AssessmentImportPolicy,
    *,
    import_file: str,
    colorize_fn,
) -> None:
    """Render trust/override status for assessment-bearing imports."""
    policy_model = AssessmentImportPolicyModel.from_mapping(policy)
    if not policy_model.assessments_present:
        return
    mode = policy_model.mode.strip().lower()
    handlers = {
        "trusted": lambda: _print_trusted_policy_notice(policy_model, colorize_fn=colorize_fn),
        "trusted_internal": lambda: _print_trusted_internal_policy_notice(
            policy_model,
            colorize_fn=colorize_fn,
        ),
        "manual_override": lambda: _print_manual_override_policy_notice(
            policy_model,
            colorize_fn=colorize_fn,
        ),
        "attested_external": lambda: _print_attested_external_policy_notice(
            policy_model,
            colorize_fn=colorize_fn,
        ),
        "operator_attested": lambda: _print_operator_attested_policy_notice(
            policy_model,
            colorize_fn=colorize_fn,
        ),
        "issues_only": lambda: _print_issues_only_policy_notice(
            policy_model,
            import_file=import_file,
            colorize_fn=colorize_fn,
        ),
    }
    handler = handlers.get(mode)
    if handler:
        handler()


def _print_reason_line(reason: str, *, colorize_fn) -> None:
    if reason:
        print(colorize_fn(f"  Reason: {safe_display(reason, limit=0)}", "dim"))


def _print_trusted_policy_notice(policy_model: AssessmentImportPolicyModel, *, colorize_fn) -> None:
    packet_path = policy_model.provenance.packet_path.strip() or None
    detail = (
        f" · blind packet {safe_display(packet_path, limit=0)}" if packet_path else ""
    )
    print(
        colorize_fn(
            f"  Assessment provenance: trusted blind batch artifact{detail}.",
            "dim",
        )
    )


def _print_trusted_internal_policy_notice(
    policy_model: AssessmentImportPolicyModel,
    *,
    colorize_fn,
) -> None:
    count = int(policy_model.assessment_count or 0)
    reason = policy_model.reason.strip()
    suffix = f" ({safe_display(reason, limit=0)})" if reason else ""
    print(
        colorize_fn(
            f"  Assessment updates applied: {count} dimension(s){suffix}.",
            "dim",
        )
    )


def _print_manual_override_policy_notice(
    policy_model: AssessmentImportPolicyModel,
    *,
    colorize_fn,
) -> None:
    count = int(policy_model.assessment_count or 0)
    print(
        colorize_fn(
            f"  WARNING: applying {count} assessment update(s) via manual override from untrusted provenance.",
            "yellow",
        )
    )
    _print_reason_line(policy_model.reason.strip(), colorize_fn=colorize_fn)


def _print_attested_external_policy_notice(
    policy_model: AssessmentImportPolicyModel,
    *,
    colorize_fn,
) -> None:
    count = int(policy_model.assessment_count or 0)
    print(
        colorize_fn(
            f"  Assessment updates applied via attested external blind review: {count} dimension(s).",
            "dim",
        )
    )
    _print_reason_line(policy_model.reason.strip(), colorize_fn=colorize_fn)


def _print_operator_attested_policy_notice(
    policy_model: AssessmentImportPolicyModel,
    *,
    colorize_fn,
) -> None:
    count = int(policy_model.assessment_count or 0)
    print(
        colorize_fn(
            f"  Assessment updates applied via operator attestation without verified provenance: {count} dimension(s).",
            "yellow",
        )
    )
    _print_reason_line(policy_model.reason.strip(), colorize_fn=colorize_fn)


def _print_issues_only_policy_notice(
    policy_model: AssessmentImportPolicyModel,
    *,
    import_file: str,
    colorize_fn,
) -> None:
    count = int(policy_model.assessment_count or 0)
    reason = policy_model.reason.strip()
    print(
        colorize_fn(
            "  WARNING: untrusted assessment source detected. "
            f"Imported issues only; skipped {count} assessment score update(s).",
            "yellow",
        )
    )
    _print_reason_line(reason, colorize_fn=colorize_fn)
    quoted_import = quote_shell_arg(import_file)
    print(
        colorize_fn(
            "  Assessment scores in state were left unchanged.",
            "dim",
        )
    )
    print(
        colorize_fn(
            "  If you intentionally want manual assessment import, rerun with "
            f"`amussis review --import {quoted_import} --manual-override --attest \"Manual override after reviewing the blind-packet findings.\"`.",
            "dim",
        )
    )
    print(
        colorize_fn(
            "  Claude cloud path for durable scores: "
            f"`amussis review --import {quoted_import} --attested-external "
            f"--attest \"{ATTESTED_EXTERNAL_ATTEST_EXAMPLE}\"`",
            "dim",
        )
    )


def print_skipped_validation_details(diff: dict[str, Any], *, colorize_fn) -> None:
    """Print validation warnings for skipped imported issues."""
    n_skipped = diff.get("skipped", 0)
    if n_skipped <= 0:
        return
    print(
        colorize_fn(
            f"\n  ⚠ {n_skipped} issue(s) skipped (validation errors):",
            "yellow",
        )
    )
    for detail in diff.get("skipped_details", []):
        reasons = detail["missing"]
        missing_fields = [r for r in reasons if not r.startswith("invalid ")]
        validation_errors = [r for r in reasons if r.startswith("invalid ")]
        parts = []
        if missing_fields:
            parts.append(
                f"missing {', '.join(safe_display(field) for field in missing_fields)}"
            )
        parts.extend(safe_display(error, limit=0) for error in validation_errors)
        print(
            colorize_fn(
                f"    #{detail['index']} ({safe_display(detail['identifier'])}): "
                f"{'; '.join(parts)}",
                "yellow",
            )
        )


def print_assessments_summary(state: StateModel, *, colorize_fn) -> None:
    """Print holistic subjective assessment summary when present.

    The keys are assessment-store names, i.e. repository-controlled. Each is
    sanitized before it reaches the terminal, and a payload that is not a
    mapping reads as a missing score instead of raising ``TypeError``.
    """
    assessments = coerce_mapping(state.get("subjective_assessments"))
    if not assessments:
        return
    parts = [
        f"{safe_display(str(key).replace('_', ' '))} "
        f"{safe_display(coerce_mapping(value).get('score', '?'))}"
        for key, value in sorted(assessments.items())
    ]
    print(
        colorize_fn(
            f"\n  Assessments: {format_name_list(parts, item_limit=0)}",
            "bold",
        )
    )


def print_open_review_summary(state: StateModel, *, colorize_fn) -> str:
    """Print current open review work item count and return next command."""
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    open_review = [
        issue
        for issue in work_items.values()
        if issue["status"] == Status.OPEN and issue.get("detector") == "review"
    ]
    if not open_review:
        return "amussis scan"
    print(
        colorize_fn(
            f"\n  {len(open_review)} review work item{'s' if len(open_review) != 1 else ''} open total",
            "bold",
        )
    )
    print(colorize_fn("  Run `amussis show review --status open` to see the work queue", "dim"))
    return "amussis show review --status open"


def print_review_import_scores_and_integrity(
    state: StateModel,
    config: ConfigView | None,
    *,
    target_strict_score_from_config_fn,
    subjective_at_target_fn,
    subjective_rerun_command_fn,
    colorize_fn,
) -> list[dict[str, Any]]:
    """Print subjective integrity warnings (score line handled by print_score_update)."""
    target_strict = target_strict_score_from_config_fn(config)
    at_target = subjective_at_target_fn(
        state,
        coerce_mapping(state.get("dimension_scores")),
        target=target_strict,
    )
    if not at_target:
        return []

    command = subjective_rerun_command_fn(at_target, max_items=5)
    count = len(at_target)
    if count >= 2:
        print(
            colorize_fn(
                "  WARNING: "
                f"{count} subjective scores match the target score. "
                "On the next scan, those dimensions will be reset to 0.0 by the anti-gaming safeguard "
                f"unless you rerun and re-import objective reviews first: {command}",
                "red",
            )
        )
    else:
        print(
            colorize_fn(
                "  WARNING: "
                f"{count} subjective score matches the target score, indicating a high risk of gaming. "
                f"Can you rerun it by running {command} taking extra care to be objective.",
                "yellow",
            )
        )
    return at_target
