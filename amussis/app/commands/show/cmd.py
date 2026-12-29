"""show command: dig into issues by file, directory, detector, or pattern."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass

from amussis.app.commands.helpers.guardrails import print_triage_guardrail_info
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.base.config import ConfigView, target_strict_score_from_config
from amussis.base.enums import Status
from amussis.base.exception_sets import EXIT_USAGE, PLAN_LOAD_EXCEPTIONS, CommandError
from amussis.base.output.emit import emit_document, emit_warning
from amussis.base.tooling import check_config_staleness
from amussis.engine.plan_state import load_plan
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative

from .concerns_view import _show_concerns
from .subjective import _show_subjective_view
from .dimension_views import (
    _load_dimension_issues,
    _render_clean_mechanical_dimension,
    _render_no_matches,
    _render_subjective_dimension,
    _render_subjective_views_guide,
)
from .payload import ShowPayloadMeta, build_show_document
from .render import (
    render_issues,
    show_agent_plan,
    show_subjective_followup,
    write_show_output_file,
)
from .scope import load_matches, resolve_entity, resolve_noise, resolve_show_scope

logger = logging.getLogger(__name__)


def _json_mode(args: argparse.Namespace) -> bool:
    """Whether this invocation asked for the JSON document on stdout.

    ``cli.main`` normalizes ``--json`` and ``--format json`` onto each other
    before dispatch; accepting either spelling here keeps direct
    ``cmd_show`` callers (whose namespaces may carry only one) honest too.
    """
    return bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )


@dataclass(frozen=True)
class ShowOptions:
    """All user-facing show command options extracted once from argparse."""

    pattern_raw: str = ""
    show_code: bool = False
    chronic: bool = False
    no_budget: bool = False
    output_file: str | None = None
    top: int = 20
    json_mode: bool = False

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> ShowOptions:
        return cls(
            pattern_raw=str(getattr(args, "pattern", "") or ""),
            show_code=bool(getattr(args, "code", False)),
            chronic=bool(getattr(args, "chronic", False)),
            no_budget=bool(getattr(args, "no_budget", False)),
            output_file=getattr(args, "output", None),
            top=int(getattr(args, "top", 20) or 20),
            json_mode=_json_mode(args),
        )


def _handle_special_entity_views(
    *,
    entity,
    state: dict,
    config: ConfigView,
    lang_name: str | None,
    pattern_raw: str,
) -> bool:
    lowered = entity.pattern.strip().lower() if entity.kind == "special_view" else ""
    if entity.kind == "special_view" and lowered == "concerns":
        _show_concerns(state, lang_name)
        return True
    if entity.kind == "special_view" and lowered in ("subjective", "subjective_review"):
        _show_subjective_view(state, config, lowered)
        return True
    if entity.kind == "dimension" and entity.is_subjective:
        _render_subjective_dimension(state, config, entity, pattern_raw)
        return True
    return False


def _view_has_no_payload(entity) -> bool:
    """True for early-return views that never produce a JSON payload."""
    return entity.kind == "special_view" or (
        entity.kind == "dimension" and entity.is_subjective
    )


def _load_entity_matches(
    *,
    state: dict,
    entity,
    pattern: str,
    status_filter: str,
    scope: str | None,
    chronic: bool,
    wants_payload: bool,
) -> tuple[str, list[dict]] | None:
    if entity.kind != "dimension" or entity.is_subjective:
        return pattern, load_matches(
            state, scope=scope, status_filter=status_filter, chronic=chronic
        )
    matches = _load_dimension_issues(state, entity, status_filter)
    if not matches:
        if wants_payload:
            # A clean mechanical dimension is a zero-match *query*, not a
            # payloadless view: the same view writes a payload when issues
            # exist, so --output/--format json must get the empty schema.
            return entity.display_name, []
        _render_clean_mechanical_dimension(state, entity)
        return None
    return entity.display_name, matches


def _active_plan_or_none() -> dict | None:
    try:
        plan = load_plan()
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.debug("Show command skipped active-plan lookup.", exc_info=exc)
        return None
    if plan.get("queue_order") or plan.get("clusters"):
        return plan
    return None


def cmd_show(args: argparse.Namespace) -> None:
    """Show all issues for a file, directory, detector, or pattern.

    In JSON mode (``--json``/``--format json``) without ``--output`` the
    stdout payload is exactly one document -- the same ``build_show_document``
    artifact ``--output`` writes to its file -- on both the match and the
    zero-match path, and every handler-time refusal self-emits its error
    document before re-raising so stdout still holds exactly one document
    with the preserved exit code (mirroring ``next``/``status``; the CLI
    funnel stays out once this handler has started and covers only
    pre-dispatch refusals).  ``--output`` keeps the payload file-only on
    success (stdout empty) even combined with ``--json``; the refusal
    document is the one exception, because a failed invocation has no file
    payload to carry the reason.  Terminal rendering is unchanged.
    """
    try:
        _render_show(args)
    except CommandError as exc:
        if _json_mode(args):
            emit_document(_show_error_payload(exc))
        raise


def _show_error_payload(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a JSON show request.

    ``{"error": {"code", "exit_code", "message", "details"}}`` -- the same
    envelope ``status``/``next`` write, so one parser reads all of them.
    """
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _emit_staleness_warning(runtime) -> None:
    config_warning = check_config_staleness(runtime.config)
    if config_warning:
        emit_warning(config_warning)


def _resolve_show_lang_name(args: argparse.Namespace) -> str | None:
    lang = resolve_lang(args)
    return lang.name if lang else None


def _reject_payloadless_view(opts: ShowOptions, entity) -> None:
    if not ((opts.output_file or opts.json_mode) and _view_has_no_payload(entity)):
        return
    trigger = "--output" if opts.output_file else "--format json"
    raise CommandError(
        f"show {trigger} is not available for '{entity.pattern}': "
        "this view has no JSON payload",
        exit_code=EXIT_USAGE,
    )


def _zero_match_query(pattern: str, entity, status_filter: str) -> str:
    if (
        not pattern
        and entity.kind == "file_or_pattern"
        and status_filter == Status.OPEN
    ):
        return "chronic"
    return pattern


def _write_show_payload(
    opts: ShowOptions, document: dict, surfaced_count: int
) -> bool:
    write_query(document)
    if opts.output_file:
        if write_show_output_file(opts.output_file, document, surfaced_count):
            return True
        raise CommandError("Failed to write output file")
    if opts.json_mode:
        emit_document(document)
        return True
    return False


def _handle_show_zero_matches(
    *,
    opts: ShowOptions,
    entity,
    pattern: str,
    status_filter: str,
    state: dict,
    config: ConfigView,
    narrative: dict,
) -> None:
    _, _, zero_noise_budget, zero_global_noise_budget, _ = resolve_noise(
        config,
        [],
        no_budget=opts.no_budget,
    )
    zero_query = _zero_match_query(pattern, entity, status_filter)
    zero_document = build_show_document(
        [],
        zero_query,
        status_filter,
        narrative=narrative,
        meta=ShowPayloadMeta(
            total_matches=0,
            noise_budget=zero_noise_budget,
            global_noise_budget=zero_global_noise_budget,
        ),
    )
    if _write_show_payload(opts, zero_document, 0):
        return
    _render_no_matches(entity, pattern, status_filter, state, config)


def _render_show_matches(
    *,
    opts: ShowOptions,
    state: dict,
    config: ConfigView,
    entity,
    pattern: str,
    status_filter: str,
    narrative: dict,
    matches: list[dict],
) -> None:
    (
        surfaced_matches,
        hidden_by_detector,
        noise_budget,
        global_noise_budget,
        budget_warning,
    ) = resolve_noise(
        config,
        matches,
        no_budget=opts.no_budget,
    )
    hidden_total = sum(hidden_by_detector.values())
    document = build_show_document(
        surfaced_matches,
        pattern,
        status_filter,
        narrative=narrative,
        meta=ShowPayloadMeta(
            total_matches=len(matches),
            hidden_by_detector=hidden_by_detector,
            noise_budget=noise_budget,
            global_noise_budget=global_noise_budget,
        ),
    )
    if _write_show_payload(opts, document, len(surfaced_matches)):
        return
    render_issues(
        surfaced_matches,
        pattern=pattern,
        status_filter=status_filter,
        show_code=opts.show_code,
        top=opts.top,
        hidden_by_detector=hidden_by_detector,
        hidden_total=hidden_total,
        noise_budget=noise_budget,
        global_noise_budget=global_noise_budget,
        budget_warning=budget_warning,
        total_matches=len(matches),
    )
    plan_active = _active_plan_or_none()
    show_agent_plan(narrative, surfaced_matches, plan=plan_active)
    show_subjective_followup(
        state,
        target_strict_score_from_config(config),
    )
    _render_subjective_views_guide(entity)


def _render_show(args: argparse.Namespace) -> None:
    """The show render itself, with no error-document handling."""
    pattern, status_filter, scope = resolve_show_scope(args)

    runtime = command_runtime(args)
    state = runtime.state
    config = runtime.settings

    require_issue_inventory(state)

    opts = ShowOptions.from_args(args)
    _emit_staleness_warning(runtime)
    print_triage_guardrail_info(
        state=state,
        stream=sys.stderr if (opts.output_file or opts.json_mode) else None,
    )

    lang_name = _resolve_show_lang_name(args)
    narrative = compute_narrative(
        state,
        context=NarrativeContext(lang=lang_name, command="show"),
    )

    entity = resolve_entity(pattern, state)
    _reject_payloadless_view(opts, entity)
    if _handle_special_entity_views(
        entity=entity,
        state=state,
        config=config,
        lang_name=lang_name,
        pattern_raw=opts.pattern_raw,
    ):
        return

    match_result = _load_entity_matches(
        state=state,
        entity=entity,
        pattern=pattern,
        status_filter=status_filter,
        scope=scope,
        chronic=opts.chronic,
        wants_payload=bool(opts.output_file or opts.json_mode),
    )
    if match_result is None:
        return
    pattern, matches = match_result

    if not matches:
        _handle_show_zero_matches(
            opts=opts,
            entity=entity,
            pattern=pattern,
            status_filter=status_filter,
            state=state,
            config=config,
            narrative=narrative,
        )
        return

    _render_show_matches(
        opts=opts,
        state=state,
        config=config,
        entity=entity,
        pattern=pattern,
        status_filter=status_filter,
        narrative=narrative,
        matches=matches,
    )


__all__ = ["cmd_show"]
