"""Payload and artifact helpers for scan command output."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.dynamic_loaders import load_optional_scorecard_module
from amussis.app.commands.scan.contracts import ScanQueryPayload
from amussis.app.commands.scan.workflow import (
    ScanMergeResult,
    ScanNoiseSnapshot,
)
from amussis.base.coercions import coerce_mapping, coerce_optional_mapping, coerce_sequence
from amussis.base.config import CONFIG_SCHEMA, ConfigView, config_for_query
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS, CommandError
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.terminal import colorize
from amussis.base.output.contract import OutputResult
from amussis.base.discovery.paths import get_project_root
from amussis.state_scoring import compute_health_breakdown
from amussis.state_ops import open_scope_breakdown
from amussis.state_io import work_items_of
from amussis.engine.plan_state import load_plan
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.state_scoring import measured_score_snapshot

logger = logging.getLogger(__name__)


def build_scan_query_payload(
    state: dict[str, object],
    config: dict[str, object],
    profile: str,
    diff: dict[str, object],
    warnings: list[str],
    narrative: dict[str, object],
    merge: ScanMergeResult,
    noise: ScanNoiseSnapshot,
) -> ScanQueryPayload:
    """Build the canonical query payload persisted after a scan."""
    # The measured snapshot, not the raw stored tuple: query.json is a
    # machine document, and on a scan measured only by incomplete
    # potentials the stored aggregates are placeholders the terminal
    # already refused to claim.
    scores = measured_score_snapshot(state)
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    open_scope = (
        open_scope_breakdown(issues, scan_path_of(state))
        if isinstance(issues, dict)
        else None
    )
    payload: ScanQueryPayload = {
        "command": "scan",
        "overall_score": scores.overall,
        "objective_score": scores.objective,
        "strict_score": scores.strict,
        "verified_strict_score": scores.verified,
        "prev_overall_score": merge.prev_overall,
        "prev_objective_score": merge.prev_objective,
        "prev_strict_score": merge.prev_strict,
        "prev_verified_strict_score": merge.prev_verified,
        "profile": profile,
        "noise_budget": noise.noise_budget,
        "noise_global_budget": noise.global_noise_budget,
        "hidden_by_detector": noise.hidden_by_detector,
        "hidden_total": noise.hidden_total,
        "diff": diff,
        "stats": coerce_mapping(state.get("stats")),
        "open_scope": open_scope,
        "warnings": warnings,
        "dimension_scores": coerce_optional_mapping(state.get("dimension_scores")),
        "score_breakdown": (
            dict(compute_health_breakdown(dim_scores)) if dim_scores else None
        ),
        # Same evidence dialect as ``status --json``: when the scores above
        # are null because only incomplete potentials were measured, this
        # says why without re-deriving ``complete: false`` from potentials.
        "score_evidence": coerce_optional_mapping(state.get("score_evidence")),
        "subjective_integrity": coerce_optional_mapping(state.get("subjective_integrity")),
        "score_confidence": coerce_optional_mapping(state.get("score_confidence")),
        "potentials": coerce_optional_mapping(state.get("potentials")),
        "scan_coverage": coerce_optional_mapping(state.get("scan_coverage")),
        "zone_distribution": coerce_optional_mapping(state.get("zone_distribution")),
        "narrative": narrative,
        "config": config_for_query(config),
    }

    try:
        plan = load_plan()
        if plan.get("queue_order") or plan.get("clusters") or plan.get("skipped"):
            payload["plan"] = {
                "active": True,
                "focus": plan.get("active_cluster"),
                "total_ordered": len(coerce_sequence(plan.get("queue_order"))),
                "total_skipped": len(coerce_mapping(plan.get("skipped"))),
                "plan_overrides_narrative": True,
            }
    except PLAN_LOAD_EXCEPTIONS as exc:
        log_best_effort_failure(logger, "load plan context for scan artifacts", exc)

    return payload


def _load_scorecard_helpers():
    """Load scorecard helper callables lazily through the approved loader seam.

    Deferred: scorecard depends on PIL (optional dependency).
    """
    scorecard_module = load_optional_scorecard_module()
    if scorecard_module is None:
        return None, None
    generate = getattr(scorecard_module, "generate_scorecard", None)
    badge_config = getattr(scorecard_module, "get_badge_config", None)
    return generate, badge_config


def _badge_explicitly_requested(args, config: ConfigView) -> bool:
    """Whether the operator explicitly asked for a scorecard badge.

    ``--badge-path`` and ``AMUSSIS_BADGE_PATH`` are unambiguous.  A
    configured ``badge_path`` is only explicit when it differs from the schema
    default: ``load_config`` fills every operator-scoped key with its default
    (``"scorecard.png"``), so a truthy configured value is not evidence of a
    request -- on a base install the default would otherwise make every scan
    exit 1.
    """
    configured = config.get("badge_path")
    return bool(
        getattr(args, "badge_path", None)
        or (configured and configured != CONFIG_SCHEMA["badge_path"].default)
        or os.environ.get("AMUSSIS_BADGE_PATH")
    )


def _missing_scorecard_result(args, config: ConfigView) -> tuple[Path | None, OutputResult]:
    if _badge_explicitly_requested(args, config):
        print(
            colorize(
                "  Scorecard support not installed. Install with: "
                'pip install "amussis[scorecard] @ '
                'git+https://github.com/limbonggg/Amussis.git"',
                "yellow",
            )
        )
        return None, OutputResult(
            ok=False,
            status="error",
            message="scorecard support not installed",
            error_kind="scorecard_dependency_missing",
        )
    return None, OutputResult(ok=True, status="skipped", message="badge generation disabled")


def _badge_relative_path(badge_path: Path) -> str:
    try:
        return str(badge_path.relative_to(get_project_root()))
    except ValueError:
        return str(badge_path)


def _readme_references_badge(rel_path: str) -> bool:
    for readme_name in ("README.md", "readme.md", "README.MD"):
        readme_path = get_project_root() / readme_name
        if not readme_path.exists():
            continue
        try:
            return rel_path in readme_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return False


DEFAULT_BADGE_REMEDIES: tuple[str, str] = ("--no-badge", "--badge-path <path>")
REVIEW_BADGE_REMEDIES: tuple[str, str] = (
    "AMUSSIS_NO_BADGE=true",
    "AMUSSIS_BADGE_PATH=<path>",
)
_BADGE_LOAD_ERRORS = (ImportError, OSError, AttributeError)
_BADGE_CONFIG_ERRORS = (AttributeError, OSError, TypeError, ValueError)
_BADGE_RENDER_ERRORS = (
    AttributeError,
    ImportError,
    KeyError,
    OSError,
    TypeError,
    ValueError,
)


def _badge_remedy_hint(args) -> str:
    """Return the disable/move hint for the caller's real badge routes."""
    disable, move = getattr(args, "badge_remedies", DEFAULT_BADGE_REMEDIES)
    return f"(disable: {disable} | move: {move})"


def _load_badge_helpers(
    args, config: ConfigView
) -> tuple[Any, Any, OutputResult | None]:
    try:
        generate_scorecard, get_badge_config = _load_scorecard_helpers()
    except _BADGE_LOAD_ERRORS as exc:
        log_best_effort_failure(logger, "load the scorecard badge helpers", exc)
        _, missing_result = _missing_scorecard_result(args, config)
        return None, None, missing_result
    if not callable(generate_scorecard) or not callable(get_badge_config):
        _, missing_result = _missing_scorecard_result(args, config)
        return None, None, missing_result
    return generate_scorecard, get_badge_config, None


def _resolve_badge_config(
    args,
    config: ConfigView,
    get_badge_config: Any,
) -> tuple[Path | None, bool, OutputResult | None]:
    try:
        badge_path, disabled = get_badge_config(args, config)
    except _BADGE_CONFIG_ERRORS as exc:
        log_best_effort_failure(logger, "resolve the scorecard badge path", exc)
        print(
            colorize(f"  ⚠ Could not resolve scorecard badge path: {exc}", "yellow")
        )
        return (
            None,
            True,
            OutputResult(
                ok=False,
                status="error",
                message=str(exc),
                error_kind="badge_path_resolution_error",
            ),
        )
    return badge_path, disabled, None


def _report_badge_written(args, badge_path: Path) -> OutputResult:
    rel_path = _badge_relative_path(badge_path)
    if _readme_references_badge(rel_path):
        print(
            colorize(
                f"  Scorecard → {rel_path}  {_badge_remedy_hint(args)}",
                "dim",
            )
        )
        return OutputResult(
            ok=True, status="written", message=f"scorecard badge written to {rel_path}"
        )

    print(colorize(f"  Scorecard → {rel_path}", "dim"))
    print(
        colorize(
            "  💡 Ask the user if they'd like to add it to their README with:",
            "dim",
        )
    )
    print(colorize(f'     <img src="{rel_path}" width="100%">', "dim"))
    print(colorize(f"     {_badge_remedy_hint(args)}", "dim"))
    return OutputResult(
        ok=True, status="written", message=f"scorecard badge written to {rel_path}"
    )


def _generate_badge(
    args,
    config: ConfigView,
    state: dict[str, object],
    generate_scorecard: Any,
    get_badge_config: Any,
) -> tuple[Path | None, OutputResult]:
    badge_path, disabled, config_error = _resolve_badge_config(
        args, config, get_badge_config
    )
    if config_error is not None:
        return None, config_error
    if disabled or not badge_path:
        return None, OutputResult(ok=True, status="skipped", message="badge generation disabled")

    badge_language = getattr(args, "_badge_language", None)
    if badge_language:
        badge_path = badge_path.with_name(
            f"{badge_path.stem}-{badge_language}{badge_path.suffix}"
        )

    try:
        generate_scorecard(state, badge_path)
    except _BADGE_RENDER_ERRORS as exc:
        log_best_effort_failure(logger, "generate the scorecard badge", exc)
        print(colorize(f"  ⚠ Could not generate scorecard badge: {exc}", "yellow"))
        return (
            None,
            OutputResult(
                ok=False,
                status="error",
                message=str(exc),
                error_kind="badge_generation_error",
            ),
        )

    return badge_path, _report_badge_written(args, badge_path)


def emit_scorecard_badge(
    args, config: ConfigView, state: dict[str, object]
) -> tuple[Path | None, OutputResult]:
    """Generate a scorecard image badge and print usage hints.

    One badge belongs to one state. A ``scan --by-language`` child carries
    its language in ``args._badge_language`` (set by the sweep orchestrator),
    and the resolved path is derived per language --
    ``scorecard.png`` becomes ``scorecard-python.png`` -- because a badge
    rendered from python's state must never overwrite the one rendered from
    rust's. A plain scan carries no marker and keeps the single documented
    path unchanged.
    """
    generate_scorecard, get_badge_config, load_error = _load_badge_helpers(
        args, config
    )
    if load_error is not None:
        return None, load_error
    return _generate_badge(
        args, config, state, generate_scorecard, get_badge_config
    )

def enforce_explicit_badge_request(
    args, config: ConfigView, result: OutputResult | None
) -> None:
    """Surface a failed badge generation the caller explicitly asked for.

    ``emit_scorecard_badge`` returns an ``OutputResult`` rather than raising, so
    a discarded result is a silent failure: ``amussis scan --badge-path
    out.png`` on a base install (or with an unwritable target) used to exit 0
    with no file written.  An *explicit* request (``--badge-path``, configured
    ``badge_path``, or ``AMUSSIS_BADGE_PATH``) makes that a failed command;
    an implicit/no request stays a soft skip, because the user never asked for
    a badge and the scan itself succeeded.
    """
    if not _badge_explicitly_requested(args, config) or result is None or result.ok:
        return
    error_kind = getattr(result, "error_kind", None) or "badge_generation_error"
    message = getattr(result, "message", None) or "scorecard badge was not written"
    raise CommandError(f"{message} (error_kind: {error_kind})")


__all__ = [
    "DEFAULT_BADGE_REMEDIES",
    "REVIEW_BADGE_REMEDIES",
    "build_scan_query_payload",
    "emit_scorecard_badge",
    "enforce_explicit_badge_request",
]
