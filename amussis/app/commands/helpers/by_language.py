"""Helpers for per-language scan and status views.

Every language lives in the one project state document, so a per-language
row is derived from that document: the language's own records and its
``scan_metadata[lang]`` evidence, never from a per-language file.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.state_io import StateModel, work_items_of
from amussis.base.coercions import (
    coerce_confidence,
    coerce_count,
    coerce_mapping,
    coerce_optional_mapping,
    coerce_percent,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.enums import Status
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.rounding import display_score
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_total,
    scan_metadata_by_lang,
)
from amussis.engine.state_api import partial_scope_qualification
from amussis.languages.framework import available_langs, get_lang
from amussis.state_score_snapshot import incomplete_scope_qualification
from amussis.state_scoring import (
    ScoreSnapshot,
    measured_score_snapshot,
    recompute_stats,
)

logger = logging.getLogger(__name__)


def detect_present_language_counts(
    path: Path,
) -> tuple[list[tuple[str, int]], dict[str, str]]:
    """Probe every registered language once, returning counts and failures.

    Returns ``(detected, finder_errors)``: each present language with its
    file count, and -- keyed by language -- a human-readable description of
    every finder failure. A language in ``finder_errors`` was *not* proved
    absent: loading its plugin or running its finder raised (permission-denied
    tree, symlink loop, broken plugin), which is a different fact from a
    finder that ran and found nothing, and callers that treat emptiness as
    evidence (the absent-language sweep) must not conflate the two.

    Any ``Exception`` is recorded against its language so one broken plugin
    cannot abort the probe; ``KeyboardInterrupt`` and ``SystemExit`` still
    propagate.
    """
    detected: list[tuple[str, int]] = []
    finder_errors: dict[str, str] = {}
    for lang_name in available_langs():
        try:
            lang = get_lang(lang_name)
            finder = getattr(lang, "file_finder", None)
            count = len(finder(path)) if finder else 0
        except Exception as exc:
            log_best_effort_failure(
                logger,
                f"probe file finder for language '{lang_name}'",
                exc,
            )
            finder_errors[lang_name] = str(exc) or type(exc).__name__
            continue
        if count > 0:
            detected.append((lang_name, count))
    return detected, finder_errors


def detect_present_languages_detailed(path: Path) -> tuple[list[str], dict[str, str]]:
    """Probe which registered languages have sources under *path*.

    Returns ``(present, finder_errors)``: the languages whose finder
    reported at least one file, and -- keyed by language -- a human-readable
    description of every finder failure. See
    :func:`detect_present_language_counts` for the failure-versus-absence
    distinction.
    """
    detected, finder_errors = detect_present_language_counts(path)
    present = [
        name for name, _count in sorted(detected, key=lambda item: (-item[1], item[0]))
    ]
    return present, finder_errors


def detect_present_languages(path: Path) -> list[str]:
    """Return registered languages that have source files under *path*.

    Finder failures read as absent here, matching the historical contract
    for presence-only callers; evidence-grade callers that must tell
    "found nothing" from "could not look" use
    :func:`detect_present_languages_detailed` instead.
    """
    present, _finder_errors = detect_present_languages_detailed(path)
    return present


def _state_items(state: Mapping[str, Any]) -> Mapping[str, Any]:
    """The doc's record inventory: canonical work items, legacy issues aside."""
    return work_items_of(state) or coerce_mapping(state.get("issues"))


def languages_in_state(state: Mapping[str, Any]) -> list[str]:
    """Every language the doc carries evidence for, sorted.

    The union comes from the records' lang stamps, the per-language maps
    (``potentials``/``codebase_metrics``/``scan_completeness``), per-language
    ``scan_metadata`` entries, and scan-history rows. A language with no
    trace in the doc has no row: rows describe what was scanned and
    recorded, not what the tree currently contains.
    """
    langs: set[str] = set()
    for record in _state_items(state).values():
        if isinstance(record, Mapping) and record.get("lang"):
            langs.add(str(record["lang"]))
    for key in ("potentials", "codebase_metrics", "scan_completeness"):
        langs.update(str(name) for name in coerce_mapping(state.get(key)))
    for name, entry in coerce_mapping(state.get("scan_metadata")).items():
        if isinstance(entry, Mapping):
            langs.add(str(name))
    history = state.get("scan_history")
    if isinstance(history, list):
        for row in history:
            if isinstance(row, Mapping) and row.get("lang"):
                langs.add(str(row["lang"]))
    return sorted(langs)


def _lang_scan_evidence(
    state: Mapping[str, Any], lang_name: str, all_langs: list[str]
) -> tuple[dict[str, Any], bool]:
    """``(metadata, was_scanned)`` for one language in the doc.

    ``scan_metadata[lang]`` (read through the contracts reader, which knows
    the reserved project-level keys) is the primary channel. History rows
    still prove a language was scanned when no entry survives. The scalar
    fallback covers only pre-v5 documents: v5 folded the top-level
    ``scan_count``/``last_scan`` scalars into the per-language entries, so
    on a v5 doc those keys are absent and must never be resurrected.
    """
    entry = scan_metadata_by_lang(state).get(lang_name)
    if entry is not None:
        return dict(entry), True
    history = [
        row
        for row in (state.get("scan_history") or [])
        if isinstance(row, Mapping) and row.get("lang") == lang_name
    ]
    if history:
        # History is capped and scan evidence only: its row count is a lower
        # bound, never the language's scan count, so the count stays unknown.
        stamps = [str(row.get("timestamp")) for row in history if row.get("timestamp")]
        return {"last_scan": max(stamps) if stamps else None}, True
    version = state.get("version")
    if len(all_langs) == 1 and (not isinstance(version, int) or version < 5):
        scanned = bool(state.get("last_scan")) or bool(
            coerce_count(state.get("scan_count"))
        )
        return {
            "scan_count": state.get("scan_count"),
            "last_scan": state.get("last_scan"),
        }, scanned
    return {}, False


def scan_totals(state: Mapping[str, Any]) -> tuple[int | None, str | None]:
    """Whole-document scan count and last-scan stamp from per-language entries.

    Schema v5 has no top-level scalars: the project total is the sum of the
    per-language counts and the headline stamp is their maximum. No entry
    (or any unreadable entry count) makes the total unknown -- ``None``,
    never a fabricated ``0``; a pre-v5 document's scalars remain its total.
    The derivation lives in contracts.state_reads (``scan_count_total`` /
    ``last_scan_for_lang``) — this is the app-facing pair.
    """
    count = scan_count_total(state)
    if count is None:
        return None, None
    return count, (last_scan_for_lang(state) or None)


def _lang_records(
    state: Mapping[str, Any], lang_name: str
) -> dict[str, Any]:
    """Deep-copied records stamped with *lang_name* (lang-less stay out)."""
    return {
        issue_id: copy.deepcopy(record)
        for issue_id, record in _state_items(state).items()
        if isinstance(record, Mapping) and record.get("lang") == lang_name
    }


def _lang_score_snapshot(
    state: StateModel, lang_name: str, records: dict[str, Any]
) -> tuple[ScoreSnapshot | None, dict[str, Any] | None]:
    """Score one language's slice, returning ``(scores, subset)``.

    The subset copy carries only this language's records, potentials, and
    history rows, with prior whole-document dimension scores cleared so no
    other language's carried dimension leaks into the row. A slice with no
    denominator publishes nothing measured, which reads back as ``None``
    scores here rather than the whole-document headline -- gated up front,
    because an empty subset can otherwise publish a fabricated perfect
    score for a language nobody measured. The recomputed subset rides
    along so the row's scope qualification reads the same slice the
    scores came from.
    """
    potentials = coerce_mapping(state.get("potentials"))
    if lang_name not in potentials and not records:
        return None, None
    # Deep copy: recompute normalizes nested maps (scan_metadata above all)
    # in place, and a row derivation must never rewrite the loaded doc --
    # the same dict feeds every later row and both output forms.
    subset: dict[str, Any] = copy.deepcopy(state)
    subset["work_items"] = records
    if "issues" in subset:
        subset["issues"] = records
    subset["scan_history"] = [
        row
        for row in (subset.get("scan_history") or [])
        if isinstance(row, Mapping) and row.get("lang") == lang_name
    ]
    subset["potentials"] = (
        {lang_name: copy.deepcopy(potentials[lang_name])}
        if lang_name in potentials
        else {}
    )
    subset["dimension_scores"] = {}
    # Assessments carry no language stamp, so no subset can own them:
    # copying the whole-document pool into every language would charge the
    # same subjective shortfall against each row.
    subset["subjective_assessments"] = {}
    try:
        recompute_stats(subset)  # type: ignore[arg-type]
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        log_best_effort_failure(
            logger, f"derive per-language score for '{lang_name}'", exc
        )
        return None, subset
    # The measured snapshot, not the raw stored tuple: a language slice
    # measured only by incomplete potentials recomputes to no dimension
    # rows and the copied whole-document aggregates, and reading those
    # back would publish the whole-document (or seeded) numbers as this
    # language's row. The measured snapshot abstains there instead.
    return measured_score_snapshot(subset), subset


def language_score_row(
    lang_name: str,
    state: StateModel,
    *,
    state_file: Path | None = None,
    all_langs: list[str] | None = None,
) -> dict[str, object]:
    """One per-language row derived from the single project doc.

    Scores come from recomputing this language's record slice; without
    scan evidence for the language they stay ``None`` (``n/a``), never a
    fabricated zero. ``open`` tallies this language's open records.
    ``scan_coverage`` is the language's own slice of the doc's map;
    ``score_confidence`` is a whole-document measurement, so every row
    carries the doc's copy unchanged.
    """
    langs = all_langs if all_langs is not None else languages_in_state(state)
    metadata, was_scanned = _lang_scan_evidence(state, lang_name, langs)
    records = _lang_records(state, lang_name)
    scores, subset = (
        _lang_score_snapshot(state, lang_name, records)
        if was_scanned
        else (None, None)
    )
    coverage = coerce_optional_mapping(state.get("scan_coverage")) or {}
    lang_coverage = coverage.get(lang_name)
    # Machine-readable scope honesty, read off this language's own slice:
    # a scanned slice qualifies exactly as the whole-document aggregate
    # would over that slice (never another language's incomplete state);
    # an unscanned row keeps the incomplete-only note for its potentials.
    lang_potentials = coerce_mapping(
        coerce_mapping(state.get("potentials")).get(lang_name)
    )
    qualification = (
        scope_qualification(subset)
        if subset is not None
        else incomplete_scope_qualification(
            {"potentials": {lang_name: lang_potentials}}  # type: ignore[arg-type]
        )
    )
    return {
        "language": lang_name,
        "overall_score": scores.overall if scores else None,
        "objective_score": scores.objective if scores else None,
        "strict_score": scores.strict if scores else None,
        "verified_strict_score": scores.verified if scores else None,
        "partial_scope": qualification is not None,
        "scope_qualification": qualification,
        "open": sum(
            1 for record in records.values() if record.get("status") == Status.OPEN
        ),
        "scan_count": coerce_count(metadata.get("scan_count")),
        "last_scan": metadata.get("last_scan"),
        "scan_coverage": {lang_name: lang_coverage} if lang_coverage else {},
        "score_confidence": coerce_optional_mapping(state.get("score_confidence")),
        "state_file": str(
            state_file or get_project_root() / ".amussis" / "state.json"
        ),
    }


def language_score_rows(
    state: StateModel, *, state_file: Path | None = None
) -> list[dict[str, object]]:
    """Every per-language row the doc supports, in language order."""
    langs = languages_in_state(state)
    return [
        language_score_row(lang, state, state_file=state_file, all_langs=langs)
        for lang in langs
    ]


def scope_qualification(state: Mapping[str, Any]) -> str | None:
    """The visible scope note for a whole-document headline, or ``None``.

    An incomplete-only measurement names its recorded scopes (or states
    that no complete measurement exists); a mixed measurement names the
    dimensions fed by incomplete potentials. ``None`` means the headline
    rests on complete measurements alone. This is the one logic behind
    every surface that publishes the whole-document score, so the JSON
    envelope, the aggregate row and a frozen baseline cannot disagree
    about whether a number is partial. A carried-forward row keeps the
    partial mark it copied from its originating scan and still feeds the
    aggregate at its recorded weight, so it counts here too: the headline
    rests partly on that partial measurement even when every fresh
    dimension is complete. A dimension whose only detector abstained
    clean leaves no row at all, so the mixed note also reads the
    incomplete potential records themselves (via the state-api helper).
    """
    qualification = incomplete_scope_qualification(state)  # type: ignore[arg-type]
    if qualification is not None:
        return qualification
    return partial_scope_qualification(state)


def whole_document_aggregate(
    state: Mapping[str, Any], rows: list[dict[str, object]]
) -> dict[str, object] | None:
    """The project headline over the one doc, beside its language rows.

    The envelope score is the whole-document measurement -- the same
    number the single-state form publishes -- never an average of the
    per-language rows. ``language_count`` counts only languages with scan
    evidence, and ``open`` is the doc's own stats total: unknown when that
    total is unreadable, even though each row's record tally stays exact.
    """
    langs = languages_in_state(state)
    scanned = sum(
        1
        for lang in langs
        if _lang_scan_evidence(state, lang, langs)[1]
    )
    if not scanned:
        return None
    scores = measured_score_snapshot(state)  # type: ignore[arg-type]
    stats = coerce_mapping(state.get("stats"))
    qualification = scope_qualification(state)
    return {
        "method": "whole_document",
        "language_count": scanned,
        "overall_score": scores.overall,
        "objective_score": scores.objective,
        "strict_score": scores.strict,
        "verified_strict_score": scores.verified,
        "partial_scope": qualification is not None,
        "scope_qualification": qualification,
        "open": coerce_count(stats.get("open")),
    }


def _coverage_record_is_reduced(record: object) -> bool:
    """Whether one persisted coverage record reports a reduction.

    The rule is the one ``normalize_coverage_warning`` applies when a record is
    written: an explicit ``reduced`` status, or a confidence below ``1.0``
    (persistence normalizes that to ``reduced``). One predicate reads both the
    language roll-up and every detector record, so the terminal caveat cannot
    disclose a reduced language while hiding the detector that caused it. A
    record with no readable status or confidence reads as full: status reports
    the gaps it can prove, never one invented from corrupt input.

    Only ``scan_coverage`` records are read through this; the
    ``score_confidence.detectors`` list is a different shape (entries derived
    from this same data, not a language -> detector map) and must not be
    handed here.
    """
    payload = coerce_mapping(record)
    status = str(payload.get("status") or "full").strip().lower()
    if status == "reduced":
        return True
    return coerce_confidence(payload.get("confidence"), default=1.0) < 1.0


def reduced_coverage_entries(scan_coverage: object) -> dict[str, tuple[str, ...]]:
    """Reduced languages and the detector ids that reduced them.

    *scan_coverage* is a persisted ``state["scan_coverage"]`` mapping:
    ``language -> {status, confidence, detectors: {detector_id: record}}``.
    ``detectors`` is the canonical channel (``warnings`` is a projection a
    legacy state can leave stale), so ids come from its keys. A language is
    reported when its roll-up is reduced or when any detector record is; a
    reduced language whose detector map is missing or empty is still disclosed,
    without ids, rather than hidden. An absent, full or corrupt mapping answers
    ``{}``, which is what keeps a fully covered scan quiet.
    """
    coverage = coerce_optional_mapping(scan_coverage)
    if not coverage:
        return {}

    reduced: dict[str, tuple[str, ...]] = {}
    for lang_name, raw_entry in coverage.items():
        entry = coerce_mapping(raw_entry)
        detectors = coerce_mapping(entry.get("detectors"))
        reduced_ids: list[str] = []
        seen_ids: set[str] = set()
        for detector_id, record in detectors.items():
            detector = str(detector_id).strip()
            if (
                detector
                and detector not in seen_ids
                and _coverage_record_is_reduced(record)
            ):
                seen_ids.add(detector)
                reduced_ids.append(detector)
        if reduced_ids or _coverage_record_is_reduced(entry):
            reduced[str(lang_name)] = tuple(reduced_ids)
    return reduced


def reduced_coverage_message(scan_coverage: object) -> str | None:
    """One human caveat naming reduced languages and detectors, or ``None``.

    Callers print this only when a gap exists; ``None`` for a fully covered (or
    absent/unreadable) mapping keeps a clean scan quiet. Detector ids are named
    because a reduced score is qualified only if the reader can see which
    detectors did not run fully.
    """
    entries = reduced_coverage_entries(scan_coverage)
    if not entries:
        return None
    details = "; ".join(
        f"{lang}: {', '.join(detectors)}" if detectors else lang
        for lang, detectors in entries.items()
    )
    return (
        f"Reduced coverage ({details}) — "
        "scores may be optimistic where coverage is incomplete"
    )


_SCORE_KEYS = ("overall_score", "objective_score", "strict_score", "verified_strict_score")

def _was_scanned(row: dict[str, object]) -> bool:
    """Whether a per-language row came from a real scan.

    An unreadable ``scan_count`` cannot veto a language that carries a measured
    score -- a score only ever comes from a scan -- so it falls back to the
    presence of a measurement instead of being read as zero.
    """
    count = coerce_count(row.get("scan_count"))
    if count is not None:
        return count > 0
    return any(coerce_percent(row.get(key)) is not None for key in _SCORE_KEYS)

__all__ = [
    "detect_present_language_counts",
    "detect_present_languages",
    "detect_present_languages_detailed",
    "language_score_row",
    "language_score_rows",
    "languages_in_state",
    "reduced_coverage_entries",
    "reduced_coverage_message",
    "scan_totals",
    "scope_qualification",
    "whole_document_aggregate",
]
