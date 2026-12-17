"""status command: score dashboard with per-tier progress."""

from __future__ import annotations

import argparse
from collections.abc import Mapping

from amussis.state_io import StateModel
from amussis.app.commands.helpers.by_language import (
    language_score_rows,
    languages_in_state,
    reduced_coverage_message,
    scan_totals,
    scope_qualification,
    whole_document_aggregate,
)
from amussis.app.commands.helpers.certification import (
    evaluate_command_certification,
    render_status_certification_line,
    validate_policy_override,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.lang import (
    LangResolutionError,
    load_lang_config_read_only,
    load_language_plugins_read_only,
)
from amussis.app.commands.helpers.state import (
    ScanRequiredError,
    require_issue_inventory,
    state_path,
)
from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_optional_mapping,
    coerce_percent,
)
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.tooling import check_config_staleness
from amussis.intelligence.narrative.signals import compute_score_temporality, scoped_issues
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_score
from amussis.state_ops import open_scope_breakdown
from amussis.state_scoring import compute_health_breakdown
from amussis.state_io import work_items_of
from amussis.engine.scorecard.projection import (
    scorecard_dimensions_payload,
)
from amussis.state_scoring import measured_score_snapshot, suppression_metrics
from amussis.state_io import load_state
from amussis.engine.plan_state import load_plan
from amussis.engine.state_api import build_score_evidence
from amussis.engine.contracts.state_reads import (
    scan_metadata_by_lang,
    scan_path_of,
)

from .flow import render_terminal_status


def _refuse_flags_by_language_ignores(args: argparse.Namespace) -> None:
    """Refuse a flag the per-language view would silently discard.

    ``--by-language`` reads the one project state file and covers every
    language recorded in it, so neither a pinned ``--state`` file nor a
    pinned ``--lang`` selection can shape its rows.  Accepting them -- as
    ``scan --by-language`` does for the same pair -- lets a wrapper believe
    it scoped the view while the output covered everything; the refusal
    names the discarded flag.
    """
    if getattr(args, "state", None):
        raise UsageError(
            "--state cannot be combined with --by-language: the view reads "
            "the one project state file (.amussis/state.json), so the pinned "
            "file would be ignored. Drop --state, or run "
            "`status --lang <name> --state <file>` for a single language."
        )
    if getattr(args, "lang", None):
        raise UsageError(
            "--lang cannot be combined with --by-language: the view covers "
            "every detected language, so the selection would be ignored. "
            "Drop --lang, or run `status --lang <name>` for one language."
        )


def _refuse_unknown_explicit_lang(args: argparse.Namespace) -> None:
    """Resolve an explicit ``--lang`` so an unknown name refuses outright.

    A name the caller typed must be judged on its own validity: answering
    with a known language's scores for ``--lang klingon`` would report exit
    ``0`` for a language that does not exist.  The JSON form returned before
    the terminal renderer ever resolved the language, so ``status --json
    --lang klingon`` answered with another language's scores.  Resolving the
    explicit name up front makes the JSON form refuse exactly what the
    terminal form already refused.  The lookup uses read-only plugin
    discovery, so checking trust never creates or migrates ``config.json``;
    operator-approved user plugins remain eligible.
    """
    if getattr(args, "lang", None) is None:
        return
    load_lang_config_read_only(str(args.lang))


def _persisted_language(state: Mapping[str, object]) -> str | None:
    """Return the language recorded by the persisted state, if any.

    The state document is the source of truth for what was scanned; relying
    only on filesystem root markers misses marker-less projects.  When several
    languages were scanned, the most recent ``last_scan`` metadata entry is
    used; state carrying evidence without per-language metadata falls back to
    the same language union the per-language reporting helpers read.
    """
    entries = scan_metadata_by_lang(state)
    if entries:
        if len(entries) == 1:
            return next(iter(entries))
        latest = max(
            entries.items(),
            key=lambda item: str(item[1].get("last_scan") or ""),
        )
        return latest[0]
    candidates = languages_in_state(state)
    return candidates[0] if len(candidates) == 1 else None


def _resolve_persisted_language(
    args: argparse.Namespace, state: Mapping[str, object]
) -> None:
    if getattr(args, "lang", None) is not None:
        return
    lang_name = _persisted_language(state)
    if lang_name is None:
        return
    try:
        load_lang_config_read_only(lang_name)
    except LangResolutionError:
        return
    args.lang = lang_name


def cmd_status(args: argparse.Namespace) -> None:
    """Show score dashboard.

    In JSON mode every handler-time refusal self-emits its error document
    before raising, because the CLI funnel deliberately stays out once the
    handler has started -- a second document would corrupt stdout.
    """
    json_mode = bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )
    try:
        _cmd_status(args)
    except CommandError as exc:
        if json_mode:
            emit_document(_status_error_payload(exc))
        raise


def _cmd_status(args: argparse.Namespace) -> None:
    if getattr(args, "policy", None) is not None:
        validate_policy_override(args.policy)
    json_mode = bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )
    if getattr(args, "by_language", False):
        _refuse_flags_by_language_ignores(args)
    else:
        _refuse_unknown_explicit_lang(args)

    if getattr(args, "by_language", False):
        _cmd_status_by_language(args)
        return
    runtime = command_runtime(args)
    state = runtime.state
    settings = runtime.settings

    require_issue_inventory(state)

    load_language_plugins_read_only()
    _resolve_persisted_language(args, state)
    evaluation = evaluate_command_certification(
        state,
        settings,
        policy_override=getattr(args, "policy", None),
    )
    effective_state = evaluation.state
    stats = coerce_mapping(effective_state.get("stats"))
    dim_scores = coerce_mapping(effective_state.get("dimension_scores")) or {}
    scorecard_dims = scorecard_dimensions_payload(
        effective_state, dim_scores=dim_scores
    )
    subjective_measures = [row for row in scorecard_dims if row.get("subjective")]
    suppression = suppression_metrics(effective_state)

    if json_mode:
        emit_document(
            _status_json_payload(
                effective_state,  # type: ignore[arg-type]
                stats,
                dim_scores,
                scorecard_dims,
                subjective_measures,
                suppression,
                strict_target=evaluation.strict_target,
                certification=evaluation.certification,
                plan=load_plan(),
            )
        )
        return

    config_warning = check_config_staleness(runtime.config)
    render_terminal_status(
        args,
        state=effective_state,  # type: ignore[arg-type]
        config=settings,
        config_warning=config_warning,
        stats=stats,
        dim_scores=dim_scores,
        scorecard_dims=scorecard_dims,
        subjective_measures=subjective_measures,
        suppression=suppression,
        strict_target=evaluation.strict_target,
        certification=evaluation.certification,
        evaluation=evaluation,
    )


def _status_error_payload(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a JSON status request.

    ``{"error": {"code", "exit_code", "message", "details"}}`` -- the shape
    ``CommandError.code`` and ``CommandError.details`` exist for. A JSON
    consumer reads the reason as data instead of prose, and the exit code
    says the same thing to a wrapper that never reads stdout.
    """
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _fmt(value: object) -> str:
    """One decimal for a measured score, ``n/a`` for a language never scored.

    A language state can exist with no score at all (its scan was interrupted
    before scoring, or it has never been scored since the last reset). Printing
    ``0.0`` there claims the language scored zero; printing ``n/a`` says what is
    true, and matches the ``n/a`` the single-language dashboard shows.

    ``display_score`` is idempotent on the already-rounded aggregate path and
    keeps a legacy per-language ``99.96`` from printing ``100.0`` — the single
    number an agent scanning this row would never question.
    """
    number = coerce_percent(value)
    return "n/a" if number is None else f"{display_score(number):.1f}"

def _fmt_count(value: object) -> str:
    """A persisted count as text, or ``n/a`` when it is unreadable.

    ``row["open"]`` and ``row["scan_count"]`` arrive through ``coerce_count``;
    printing the raw value rendered ``None``/``abc`` mid-sentence.
    """
    count = coerce_count(value)
    return "n/a" if count is None else str(count)

def _cmd_status_by_language(args: argparse.Namespace) -> None:
    if getattr(args, "policy", None) is not None:
        validate_policy_override(args.policy)
    state_file = state_path(args)
    state = load_state(state_file)
    settings = command_runtime(args).settings
    load_language_plugins_read_only()
    evaluation = evaluate_command_certification(
        state,
        settings,
        policy_override=getattr(args, "policy", None),
    )
    effective_state = evaluation.state
    rows = language_score_rows(effective_state, state_file=state_file)  # type: ignore[arg-type]

    if not rows:
        raise ScanRequiredError(
            "No per-language scans yet. Run: amussis scan --by-language"
        )

    aggregate = whole_document_aggregate(effective_state, rows)
    if getattr(args, "json", False) or (
        getattr(args, "format", "terminal") == "json"
    ):
        emit_document(
            _by_language_json_payload(
                rows,
                aggregate,
                strict_target=evaluation.strict_target,
                certification=evaluation.certification,
            )
        )
        return

    print(colorize("\nAmussis Status by Language\n", "bold"))
    render_status_certification_line(
        evaluation.certification, evaluation.strict_target
    )
    if evaluation.strict_target.get("warning"):
        print(colorize(f"  ⚠ {evaluation.strict_target['warning']}", "yellow"))
    print(colorize("  Aggregate: whole-document score over the one project state", "dim"))
    if aggregate:
        aggregate_line = (
            f"  Overall {_fmt(aggregate['overall_score'])} | "
            f"Strict {_fmt(aggregate['strict_score'])} | "
            f"Open {_fmt_count(aggregate['open'])}"
        )
        if aggregate.get("partial_scope"):
            aggregate_qual = aggregate.get("scope_qualification")
            aggregate_line += (
                f" | partial scope ({safe_display(str(aggregate_qual), limit=0)})"
                if aggregate_qual
                else " | partial scope"
            )
        print(aggregate_line)
    coverage: dict[str, object] = {}
    for row in rows:
        coverage.update(coerce_mapping(row.get("scan_coverage")))
    reduced_message = reduced_coverage_message(coverage)
    if reduced_message:
        print(colorize(f"  * {safe_display(reduced_message, limit=0)}", "yellow"))
    print()
    for row in rows:
        row_line = (
            f"  {row['language']}: overall {_fmt(row['overall_score'])}, "
            f"strict {_fmt(row['strict_score'])}, open {_fmt_count(row['open'])}, "
            f"scans {_fmt_count(row['scan_count'])}"
        )
        if row.get("partial_scope"):
            row_qual = row.get("scope_qualification")
            row_line += (
                f", partial scope ({safe_display(str(row_qual), limit=0)})"
                if row_qual
                else ", partial scope"
            )
        print(row_line)


def _status_envelope(**values: object) -> dict[str, object]:
    """Build the one status envelope: every key present, values filled in.

    ``status --json`` and ``status --by-language --json`` answer with the
    same key set, so a consumer reads one shape and never has to branch on
    the flag it passed. A key that does not apply to a form keeps its empty
    value (``{}``/``[]``/``None``) instead of disappearing, so "not measured"
    and "not in this form" are both visible in the document.
    """
    payload: dict[str, object] = {
        "overall_score": None,
        "objective_score": None,
        "strict_score": None,
        "verified_strict_score": None,
        "partial_scope": False,
        "scope_qualification": None,
        "dimension_scores": {},
        "score_breakdown": None,
        "score_evidence": None,
        "scorecard_dimensions": [],
        "subjective_measures": [],
        "potentials": None,
        "codebase_metrics": None,
        "stats": {},
        "open_scope": None,
        "suppression": {},
        "scan_count": None,
        "last_scan": None,
        "scan_metadata": None,
        "scan_coverage": {},
        "score_confidence": {},
        "languages": [],
        "aggregate": None,
        "strict_target": None,
        "certification": None,
        "score_temporality": None,
    }
    payload.update(values)
    return payload


def _status_json_payload(
    state: StateModel,
    stats: dict,
    dim_scores: dict,
    scorecard_dims: list[dict],
    subjective_measures: list[dict],
    suppression: dict,
    *,
    strict_target: dict | None = None,
    certification: dict | None = None,
    plan: dict | None = None,
) -> dict:
    scores = measured_score_snapshot(state)
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    score_temporality = compute_score_temporality(state, scoped_issues(state), plan)
    open_scope = (
        open_scope_breakdown(issues, scan_path_of(state))
        if isinstance(issues, dict)
        else None
    )
    scan_count, last_scan = scan_totals(state)
    qualification = scope_qualification(state)
    return _status_envelope(
        overall_score=scores.overall,
        objective_score=scores.objective,
        strict_score=scores.strict,
        verified_strict_score=scores.verified,
        partial_scope=qualification is not None,
        scope_qualification=qualification,
        dimension_scores=dim_scores,
        score_breakdown=compute_health_breakdown(dim_scores) if dim_scores else None,
        score_evidence=build_score_evidence(
            coerce_mapping(state.get("potentials")),
            {
                lang: entry.get("declared_detectors")
                for lang, entry in scan_metadata_by_lang(state).items()
            },
        ),
        scorecard_dimensions=scorecard_dims,
        subjective_measures=subjective_measures,
        potentials=state.get("potentials"),
        codebase_metrics=state.get("codebase_metrics"),
        stats=stats,
        open_scope=open_scope,
        suppression=suppression,
        scan_count=scan_count,
        last_scan=last_scan,
        scan_metadata=coerce_mapping(state["scan_metadata"]),
        scan_coverage=coerce_optional_mapping(state.get("scan_coverage")),
        score_confidence=coerce_optional_mapping(state.get("score_confidence")),
        languages=[],
        aggregate=None,
        strict_target=strict_target,
        certification=certification,
        score_temporality=score_temporality,
    )


def _by_language_json_payload(
    rows: list[dict[str, object]],
    aggregate: dict[str, object] | None,
    *,
    strict_target: dict | None = None,
    certification: dict | None = None,
) -> dict[str, object]:
    """The per-language form of the one envelope.

    The score keys carry the whole-document aggregate, so
    ``overall_score`` means the same thing in both forms: the score of the
    one project state this command is about. The single-state detail keys
    are empty here because the per-language rows live under ``languages``
    and the aggregate beside them.

    ``stats`` carries the aggregate's open count (the doc's own stats
    total), so ``stats["open"]`` reads the same in both forms. Each
    ``languages`` row owns that language's record-derived aggregates and
    its ``scan_coverage`` slice; the envelope's copies of the coverage keys
    keep their empty defaults so both JSON forms stay one shape.
    """
    scores: dict[str, object] = aggregate or {}
    partial_scope = bool(scores.get("partial_scope", False))
    qualification = scores.get("scope_qualification")
    if aggregate is None:
        for row in rows:
            if isinstance(row, dict) and row.get("partial_scope"):
                partial_scope = True
                qualification = row.get("scope_qualification")
                break
    return _status_envelope(
        overall_score=scores.get("overall_score"),
        objective_score=scores.get("objective_score"),
        strict_score=scores.get("strict_score"),
        verified_strict_score=scores.get("verified_strict_score"),
        partial_scope=partial_scope,
        scope_qualification=qualification,
        stats={"open": scores.get("open")} if aggregate else {},
        languages=rows,
        aggregate=aggregate,
        strict_target=strict_target,
        certification=certification,
    )

__all__ = ["cmd_status"]
