"""Read-only inspection of self-reported review coverage.

Coverage is what reviewers *said* they read, persisted by the import door.
This command joins that self-report with the evidence list the prepare packet
handed out, and it never writes state, plan, or query artifacts.
"""

from __future__ import annotations

import argparse
import math
from typing import TYPE_CHECKING, Any

from amussis.base.exception_sets import CommandError, ScanRequiredError
from amussis.base.output.emit import emit_document, emit_line
from amussis.base.output.terminal import safe_display
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang
from amussis.state_scoring import placeholder_assessment

if TYPE_CHECKING:
    from amussis.languages.framework import LangConfig
    from amussis.state_io import StateModel
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_total,
)

_TITLE = "Review coverage (self-reported by reviewers; not proof of reading)"
_NO_DATA = "No coverage imports recorded yet."
_UNKNOWN = "—"
_COLUMNS = ("Dimension", "Expected", "Read", "Coverage", "Assessed", "Last import")


def _json_mode(args: argparse.Namespace) -> bool:
    """True when the caller asked for the machine document.

    ``--json`` is an alias for ``--format json``; the CLI normalizes the pair
    before dispatch, but the command is also driven directly (tests, library
    callers), so both spellings are read here.
    """
    return bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )


def _error_payload(exc: CommandError) -> dict[str, object]:
    """The single machine-readable refusal document, status-style."""
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _require_scan(state: StateModel, *, json_mode: bool) -> int:
    """Return the scan count, or refuse honestly when nothing was scanned.

    Both output forms share this gate: ``--coverage --format json`` cannot
    answer an unscanned project with exit ``0`` and an empty envelope, because
    a wrapper could not tell that from "scanned, imported nothing". In JSON
    mode the refusal is also the one error document on stdout; the exception
    carries ``document_emitted`` so the CLI funnel (which owns every other
    refusal of this mode) does not append a second envelope. The prose remedy
    still reaches stderr through the command-error funnel.
    """
    scan_count = scan_count_total(state)
    if (
        isinstance(scan_count, int)
        and not isinstance(scan_count, bool)
        and scan_count > 0
    ):
        return scan_count
    exc = ScanRequiredError(
        "No scans yet. Run: amussis scan", document_emitted=json_mode
    )
    if json_mode:
        emit_document(_error_payload(exc))
    raise exc


def _ordered_dimensions(coverage: dict[str, Any], lang_name: str) -> list[str]:
    """Coverage keys in scorecard order, then unknown extras alphabetically."""
    scored = scored_dimensions_for_lang(lang_name)
    known = [dim for dim in scored if dim in coverage]
    known_set = set(known)
    extras = sorted(dim for dim in coverage if dim not in known_set)
    return known + extras


def _expected_count(entry: object) -> int | None:
    """The persisted expected-file count, or ``None`` when unknown/corrupt.

    This is the count the import recorded (the packet's listed files plus its
    truncated tail), shown in the Expected column. A negative or non-int value
    is not a count; the load path drops such entries, and a raw payload reads
    as unknown rather than as a fabricated measurement.
    """
    if not isinstance(entry, dict):
        return None
    value = entry.get("files_expected")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _files_read(entry: object) -> list[str]:
    """The self-reported read list, defensively narrowed to strings."""
    if not isinstance(entry, dict):
        return []
    files = entry.get("files_read")
    if not isinstance(files, list):
        return []
    return [name for name in files if isinstance(name, str)]


def _coverage_numbers(entry: object) -> tuple[int | None, float | None]:
    """Percent and 0..1 ratio of read files that the packet actually listed.

    Shown only when the persisted expected count is a positive int and the
    frozen evidence list is a list. The ratio's denominator is that count,
    raised to the frozen list's length when a hand-edited or legacy state
    contradicts itself and declares fewer files than the packet actually
    listed: the list is direct evidence of the files that were handed out, so
    the denominator can never be smaller without reporting coverage above
    100%. A truncated packet still caps the achievable percentage below 100 —
    that is intentional, because the reviewer could not have read files the
    packet never listed. A positive count with an empty list is contradictory
    legacy state; it reads as 0%, not unknown.
    """
    if not isinstance(entry, dict):
        return None, None
    expected = _expected_count(entry)
    if expected is None or expected <= 0:
        return None, None
    evidence = entry.get("expected_evidence_files")
    if not isinstance(evidence, list):
        return None, None
    listed = set(item for item in evidence if isinstance(item, str))
    denominator = max(expected, len(listed))
    overlap = len(set(_files_read(entry)) & listed)
    return round(100 * overlap / denominator), round(overlap / denominator, 4)


def _assessed(assessments: object, dimension: str) -> bool:
    """Whether a real (non-placeholder) subjective assessment exists."""
    if not isinstance(assessments, dict):
        return False
    payload = assessments.get(dimension)
    return isinstance(payload, dict) and not placeholder_assessment(payload)


def _coverage_rows(
    state: StateModel,
    lang_name: str,
) -> list[dict[str, Any]]:
    """One display row per dimension the state has coverage for."""
    coverage = state.get("dimension_coverage")
    if not isinstance(coverage, dict):
        coverage = {}
    assessments = state.get("subjective_assessments")
    rows: list[dict[str, Any]] = []
    for dimension in _ordered_dimensions(coverage, lang_name):
        entry = coverage.get(dimension)
        percent, ratio = _coverage_numbers(entry)
        expected = _expected_count(entry)
        imported_at = entry.get("imported_at") if isinstance(entry, dict) else None
        assessed = _assessed(assessments, dimension)
        # Binding strength recorded at import (SEC-S5): absent means the
        # historical unbound default; unknown/corrupt values degrade to
        # "none" rather than echoing state verbatim into the document.
        _binding = entry.get("packet_binding") if isinstance(entry, dict) else None
        packet_binding = _binding if _binding in ("hmac", "sha_only") else "none"
        rows.append(
            {
                "dimension": dimension,
                "expected": expected,
                "read": len(_files_read(entry)),
                "percent": percent,
                "ratio": ratio,
                "assessed": assessed,
                "packet_binding": packet_binding,
                "imported_at": imported_at if isinstance(imported_at, str) else "",

            }
        )
    return rows


def _row_cells(row: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    """Render one row as terminal-safe cells.

    The dimension name and the import timestamp come from persisted state,
    which a hand-edit or a crafted import payload can seed with control
    characters: echoed raw, one ESC or newline would forge extra table rows
    or rewrite the operator's screen. ``safe_display`` strips them to the
    single-line, capped form appropriate for one table row (column widths are
    measured after sanitizing, so alignment holds). Only the terminal cells
    are sanitized; the JSON document carries the exact persisted payload.
    """
    expected = row["expected"]
    percent = row["percent"]
    return (
        safe_display(row["dimension"]),
        _UNKNOWN if expected is None else str(expected),
        str(row["read"]),
        _UNKNOWN if percent is None else f"{percent}%",
        "yes" if row["assessed"] else "no",
        safe_display(row["imported_at"]),
    )


def _render_terminal_rows(rows: list[dict[str, Any]]) -> None:
    """Print the aligned table; widths derive from the content, not a guess."""
    table = [_COLUMNS] + [_row_cells(row) for row in rows]
    widths = [max(len(line[column]) for line in table) for column in range(6)]
    for line in table:
        cells = (
            line[0].ljust(widths[0]),
            line[1].rjust(widths[1]),
            line[2].rjust(widths[2]),
            line[3].rjust(widths[3]),
            line[4].ljust(widths[4]),
            line[5].ljust(widths[5]),
        )
        emit_line("  ".join(cells).rstrip())


_RUNNER_USAGE_TEXT_FIELDS = ("model", "imported_at")
_RUNNER_USAGE_COUNT_FIELDS = ("tokens_in", "tokens_out")


def _finite_non_negative_number(value: object) -> int | float | None:
    """A finite non-negative JSON number, or ``None`` for corrupt state."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return value if math.isfinite(value) and value >= 0 else None
    return None


def _runner_usage_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """Rebuild one batch entry as the declared finite JSON shape.

    ``runner_usage`` is machine-local metadata, not a measured score, and a
    hand-edited state can put a bool or a non-finite float in a numeric field.
    ``json.dumps`` writes ``NaN``/``Infinity`` by default even though JSON
    forbids them, so the coverage document drops every value it cannot state
    honestly instead of passing corruption through. Keys outside the declared
    batch shape are dropped with them.
    """
    clean: dict[str, Any] = {}
    for field in _RUNNER_USAGE_TEXT_FIELDS:
        value = entry.get(field)
        if isinstance(value, str):
            clean[field] = value
    for field in _RUNNER_USAGE_COUNT_FIELDS:
        value = entry.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            clean[field] = value
    wall_seconds = _finite_non_negative_number(entry.get("wall_seconds"))
    if wall_seconds is not None:
        clean["wall_seconds"] = wall_seconds
    return clean


def _runner_usage_payload(state: StateModel) -> dict[str, dict[str, Any]]:
    """The persisted batches rebuilt as finite, standard-JSON entries."""
    usage = state.get("runner_usage")
    if not isinstance(usage, dict):
        return {}
    return {
        batch: _runner_usage_entry(entry)
        for batch, entry in usage.items()
        if isinstance(batch, str) and isinstance(entry, dict)
    }


def _render_terminal(state: StateModel, rows: list[dict[str, Any]]) -> None:
    emit_line(_TITLE)
    if rows:
        _render_terminal_rows(rows)
    else:
        emit_line(_NO_DATA)
    usage = _runner_usage_payload(state)
    if usage:
        emit_line(
            f"runner usage: {len(usage)} batches reported (see --format json)"
        )


def _json_payload(
    state: StateModel,
    rows: list[dict[str, Any]],
    *,
    scan_count: int,
) -> dict[str, Any]:
    usage = _runner_usage_payload(state)
    last_scan = last_scan_for_lang(state) or None
    return {
        "command": "review-coverage",
        "dimensions": {
            row["dimension"]: {
                "expected": row["expected"],
                "read": row["read"],
                "coverage_ratio": row["ratio"],
                "assessed": row["assessed"],
                "packet_binding": row["packet_binding"],
                "imported_at": row["imported_at"],
                "self_reported": True,
            }
            for row in rows
        },
        "runner_usage": usage,
        "scan_metadata": {
            "scan_count": scan_count,
            "last_scan": last_scan if isinstance(last_scan, str) else None,
        },
    }


def cmd_review_coverage(
    args: argparse.Namespace,
    state: StateModel,
    lang: LangConfig,
) -> None:
    """Render the self-reported coverage table (terminal or JSON).

    Read-only by construction: the persisted state is only read. Exit ``3``
    when no scan exists yet; exit ``0`` otherwise, including the honest empty
    output when no review has imported coverage — absence of imports is data.
    """
    json_mode = _json_mode(args)
    scan_count = _require_scan(state, json_mode=json_mode)
    rows = _coverage_rows(state, getattr(lang, "name", ""))
    if json_mode:
        emit_document(_json_payload(state, rows, scan_count=scan_count))
        return
    _render_terminal(state, rows)


__all__ = ["cmd_review_coverage"]
