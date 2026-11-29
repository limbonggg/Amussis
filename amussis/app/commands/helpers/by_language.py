"""Helpers for per-language scan and status views."""

from __future__ import annotations

from pathlib import Path

from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.discovery.paths import get_project_root
from amussis.base.rounding import display_score
from amussis.languages.framework import available_langs, get_lang
from amussis.state_scoring import measured_score_snapshot


def detect_present_languages(path: Path) -> list[str]:
    """Return registered languages that have source files under *path*."""
    detected: list[tuple[str, int]] = []
    for lang_name in available_langs():
        try:
            lang = get_lang(lang_name)
            finder = getattr(lang, "file_finder", None)
            count = len(finder(path)) if finder else 0
        except (OSError, ValueError, RuntimeError, AttributeError):
            continue
        if count > 0:
            detected.append((lang_name, count))
    return [name for name, _count in sorted(detected, key=lambda item: (-item[1], item[0]))]


def language_state_path(lang_name: str) -> Path:
    return get_project_root() / ".amussis" / f"state-{lang_name}.json"


def language_score_row(lang_name: str, state: dict) -> dict[str, object]:
    # ``measured_score_snapshot``, not ``score_snapshot``: a language state that
    # has never completed a scan carries the empty-state defaults of ``0.0``,
    # which read as "scanned and scored zero". The single-language dashboard
    # already answers ``null`` for that state; the per-language view said
    # ``0.0`` for the same document.
    scores = measured_score_snapshot(state)
    stats = coerce_mapping(state.get("stats")) if isinstance(state.get("stats"), dict) else {}
    return {
        "language": lang_name,
        "overall_score": scores.overall,
        "objective_score": scores.objective,
        "strict_score": scores.strict,
        "verified_strict_score": scores.verified,
        # ``coerce_count``: a persisted ``"abc"``/``null`` count is unreadable,
        # not zero, and ``int(... or 0)`` raised ValueError out of the renderer
        # for it. ``None`` prints as ``n/a``.
        "open": coerce_count(stats.get("open")),
        "scan_count": coerce_count(state.get("scan_count")),
        "last_scan": state.get("last_scan"),
        "state_file": str(language_state_path(lang_name)),
    }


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

    Each score averages only the languages that actually have that
    measurement. A language whose state has never produced a score contributes
    nothing rather than a fabricated ``0.0``: averaging a missing score as zero
    reports "the codebase is broken" when the truth is "nothing measured it",
    and one unscored language dragged every aggregate down with it. A key no
    language measured is ``None``, which the renderers show as ``n/a``.

    Counts follow the same rule: a total is only reported when every scanned
    language's count is readable, because a sum with an unknown addend is
    unknown rather than smaller.
    """
    scanned = [row for row in rows if _was_scanned(row)]
    if not scanned:
        return None

    def avg(key: str) -> float | None:
        values = [
            value
            for row in scanned
            if (value := coerce_percent(row.get(key))) is not None
        ]
        if not values:
            return None
        return display_score(sum(values) / len(values))

    open_counts = [coerce_count(row.get("open")) for row in scanned]
    open_total: int | None
    if any(count is None for count in open_counts):
        open_total = None
    else:
        open_total = sum(count for count in open_counts if count is not None)

    return {
        "method": "equal_weight_per_scanned_language",
        "language_count": len(scanned),
        "overall_score": avg("overall_score"),
        "objective_score": avg("objective_score"),
        "strict_score": avg("strict_score"),
        "verified_strict_score": avg("verified_strict_score"),
        "open": open_total,
    }


__all__ = [
    "aggregate_language_scores",
    "detect_present_languages",
    "language_score_row",
    "language_state_path",
]
