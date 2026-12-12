"""Helpers for per-language scan and status views."""

from __future__ import annotations

import logging
from pathlib import Path

from amussis.state_io import StateModel
from amussis.base.coercions import (
    coerce_confidence,
    coerce_count,
    coerce_mapping,
    coerce_optional_mapping,
    coerce_percent,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.rounding import display_score
from amussis.languages.framework import available_langs, get_lang
from amussis.state_scoring import measured_score_snapshot

logger = logging.getLogger(__name__)


def detect_present_languages(path: Path) -> list[str]:
    """Return registered languages that have source files under *path*."""
    detected: list[tuple[str, int]] = []
    for lang_name in available_langs():
        try:
            lang = get_lang(lang_name)
            finder = getattr(lang, "file_finder", None)
            count = len(finder(path)) if finder else 0
        except (OSError, ValueError, RuntimeError, AttributeError) as exc:
            log_best_effort_failure(
                logger,
                f"probe file finder for language '{lang_name}'",
                exc,
            )
            continue
        if count > 0:
            detected.append((lang_name, count))
    return [name for name, _count in sorted(detected, key=lambda item: (-item[1], item[0]))]


def language_state_path(lang_name: str) -> Path:
    return get_project_root() / ".amussis" / f"state-{lang_name}.json"


def language_score_row(lang_name: str, state: StateModel) -> dict[str, object]:
    scores = measured_score_snapshot(state)
    stats = coerce_mapping(state["stats"])
    return {
        "language": lang_name,
        "overall_score": scores.overall,
        "objective_score": scores.objective,
        "strict_score": scores.strict,
        "verified_strict_score": scores.verified,
        "open": coerce_count(stats.get("open")),
        "scan_count": coerce_count(state["scan_count"]),
        "last_scan": state["last_scan"],
        "scan_coverage": coerce_optional_mapping(state.get("scan_coverage")),
        "score_confidence": coerce_optional_mapping(state.get("score_confidence")),
        "state_file": str(language_state_path(lang_name)),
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
        for detector_id, record in detectors.items():
            detector = str(detector_id).strip()
            if (
                detector
                and detector not in reduced_ids
                and _coverage_record_is_reduced(record)
            ):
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

def aggregate_language_scores(rows: list[dict[str, object]]) -> dict[str, object] | None:
    """Return an equal-weight average over scanned language states.

    The lenient/strict/verified channels are nested
    (``verified <= strict <= overall`` per language), so they must average
    over one common subset: averaging each channel over only the languages
    where that channel is readable manufactures ``verified > strict`` at
    display time when a legacy language state lacks the verified channel
    (S5). A language missing any of the three ordered channels therefore
    contributes to none of them, while ``objective_score`` — which has no
    ordering against the others — still averages over every language that
    measured it. When no language carries the full ordered triple, the
    ordered channels fall back to each channel's own readable subset with
    the aggregate clamped to the channel below (``verified <= strict <=
    overall``), so a display can never invert even on mixed-era states.

    A language whose state has never produced a score contributes nothing
    rather than a fabricated ``0.0``: averaging a missing score as zero
    reports "the codebase is broken" when the truth is "nothing measured
    it", and one unscored language dragged every aggregate down with it.
    A key no language measured is ``None``, which the renderers show as
    ``n/a``.

    Counts follow the same rule: a total is only reported when every scanned
    language's count is readable, because a sum with an unknown addend is
    unknown rather than smaller.
    """
    scanned = [row for row in rows if _was_scanned(row)]
    if not scanned:
        return None

    ordered_keys = ("overall_score", "strict_score", "verified_strict_score")
    common = [
        row
        for row in scanned
        if all(coerce_percent(row.get(key)) is not None for key in ordered_keys)
    ]

    def avg(key: str, population: list[dict[str, object]]) -> float | None:
        values = [
            value
            for row in population
            if (value := coerce_percent(row.get(key))) is not None
        ]
        if not values:
            return None
        return display_score(sum(values) / len(values))

    if common:
        ordered = {key: avg(key, common) for key in ordered_keys}
    else:
        ordered = {key: avg(key, scanned) for key in ordered_keys}
        # No common subset: clamp down the ladder so the display ordering
        # holds even though each channel averaged a different subset.
        if ordered["strict_score"] is not None and ordered["overall_score"] is not None:
            ordered["strict_score"] = min(
                ordered["strict_score"], ordered["overall_score"]
            )
        if (
            ordered["verified_strict_score"] is not None
            and ordered["strict_score"] is not None
        ):
            ordered["verified_strict_score"] = min(
                ordered["verified_strict_score"], ordered["strict_score"]
            )

    open_counts = [coerce_count(row.get("open")) for row in scanned]
    open_total: int | None
    if any(count is None for count in open_counts):
        open_total = None
    else:
        open_total = sum(count for count in open_counts if count is not None)

    return {
        "method": "equal_weight_per_scanned_language",
        "language_count": len(scanned),
        "overall_score": ordered["overall_score"],
        "objective_score": avg("objective_score", scanned),
        "strict_score": ordered["strict_score"],
        "verified_strict_score": ordered["verified_strict_score"],
        "open": open_total,
    }


__all__ = [
    "aggregate_language_scores",
    "detect_present_languages",
    "language_score_row",
    "language_state_path",
    "reduced_coverage_entries",
    "reduced_coverage_message",
]
