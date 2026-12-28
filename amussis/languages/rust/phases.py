"""Rust detector phase runners and external tool definitions."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.issues import Issue
from amussis.engine.detectors.base import ComplexitySignal
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.languages._framework.base.plugin_phases import make_structural_phase
from amussis.languages._framework.base.shared_phases_structural import (
    _CouplingScan,
    _collect_orphaned_coupling,
    _collect_single_use_coupling,
)
from amussis.languages._framework.base.types import (
    DetectorPhase,
    LangRuntimeContract,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    _record_tool_failure_coverage,
    tool_entry_name,
)
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.rust.detectors import (
    detect_async_locking,
    detect_doctest_hygiene,
    detect_drop_safety,
    detect_error_boundaries,
    detect_feature_hygiene,
    detect_future_proofing,
    detect_import_hygiene,
    detect_public_api_conventions,
    detect_thread_safety_contracts,
    detect_unsafe_api_usage,
)
from amussis.languages.rust.detectors.deps import build_dep_graph
from amussis.languages.rust.tools import (
    CARGO_ERROR_CMD as RUST_CHECK_CMD,
)
from amussis.languages.rust.tools import (
    CLIPPY_WARNING_CMD as RUST_CLIPPY_CMD,
)
from amussis.languages.rust.tools import (
    RUSTDOC_WARNING_CMD as RUST_RUSTDOC_CMD,
)
from amussis.languages.rust.tools import (
    CARGO_ERROR_DEFAULT_FEATURES_CMD,
    CLIPPY_BACKLOG_CMD,
    parse_cargo_errors,
    parse_clippy_backlog_messages,
    parse_clippy_messages,
    run_cargo_result,
    run_rustdoc_result,
)

RUST_CLIPPY_LABEL = "cargo clippy"
RUST_CLIPPY_BACKLOG_LABEL = "cargo clippy (pedantic backlog)"
RUST_CHECK_LABEL = "cargo check"
RUST_RUSTDOC_LABEL = "cargo rustdoc"
RUST_POLICY_LABEL = "Rust API + cargo policy"
RUST_SIGNATURE_LABEL = "Signature analysis"

_RUST_POLICY_DETECTORS = (
    ("rust_import_hygiene", detect_import_hygiene),
    ("rust_feature_hygiene", detect_feature_hygiene),
    ("rust_doctest", detect_doctest_hygiene),
    ("rust_api_convention", detect_public_api_conventions),
    ("rust_error_boundary", detect_error_boundaries),
    ("rust_future_proofing", detect_future_proofing),
    ("rust_thread_safety", detect_thread_safety_contracts),
    ("rust_async_locking", detect_async_locking),
    ("rust_drop_safety", detect_drop_safety),
    ("rust_unsafe_api", detect_unsafe_api_usage),
)

RUST_POLICY_DETECTOR_IDS = tuple(
    detector for detector, _ in _RUST_POLICY_DETECTORS
)

RUST_SIGNATURE_ALLOWLIST = {
    "new",
    "default",
    "from",
    "try_from",
    "from_str",
    "fmt",
    "clone",
    "eq",
    "cmp",
    "partial_cmp",
    "hash",
    "serialize",
    "deserialize",
    "visit_str",
    "visit_seq",
    "visit_map",
    "visit_enum",
    "visit_i64",
    "visit_u64",
    "visit_bool",
    "visit_string",
    "get_value",
}

RUST_COMPLEXITY_SIGNALS = [
    ComplexitySignal(
        "control flow",
        r"\b(?:if|else\s+if|match|for|while|loop)\b",
        weight=1,
        threshold=25,
    ),
    ComplexitySignal(
        "error branching",
        r"\b(?:unwrap(?:_err)?|expect(?:_err)?)\s*\(|\b(?:panic|todo|unimplemented)!",
        weight=2,
        threshold=4,
    ),
    ComplexitySignal(
        "trait/impl blocks",
        r"(?m)^\s*(?:impl|trait)\b",
        weight=2,
        threshold=8,
    ),
    ComplexitySignal(
        "async/concurrency",
        r"\b(?:async|await|spawn|join!|select!)\b",
        weight=1,
        threshold=10,
    ),
    ComplexitySignal(
        "TODOs",
        r"(?m)//\s*(?:TODO|FIXME|HACK|XXX)",
        weight=2,
        threshold=0,
    ),
]


phase_structural = make_structural_phase(
    complexity_signals=RUST_COMPLEXITY_SIGNALS,
    log_fn=log,
)


def phase_coupling(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run coupling-oriented detectors against the Rust import graph."""
    graph = build_dep_graph(path)
    lang.dep_graph = graph
    zone_map = lang.zone_map
    scan = _CouplingScan(path, graph, lang, log)
    single_issues, single_candidates = _collect_single_use_coupling(scan)
    orphan_issues, total_graph_files = _collect_orphaned_coupling(scan)
    results = [*single_issues, *orphan_issues]

    log(f"         -> {len(results)} coupling/structural issues total")
    return results, {
        "single_use": adjust_potential(zone_map, single_candidates),
        "cycles": 0,
        "orphaned": adjust_potential(zone_map, total_graph_files),
    }


def phase_custom_policy(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Run Rust-specific API, manifest, and docs policy detectors."""
    results: list[Issue] = []
    counts: dict[str, int] = {}
    for detector, fn in _RUST_POLICY_DETECTORS:
        entries, total = fn(path)
        entries = filter_entries(lang.zone_map, entries, detector)
        counts[detector] = adjust_potential(lang.zone_map, total)
        if entries:
            log(f"         {detector}: {len(entries)} issues")
        for entry in entries:
            results.append(
                make_issue(
                    detector,
                    entry["file"],
                    entry["name"],
                    tier=entry["tier"],
                    confidence=entry["confidence"],
                    summary=entry["summary"],
                    detail=entry.get("detail"),
                )
            )
    return results, counts


ToolResultRunner = Callable[[Path], ToolRunResult]


def _empty_rust_tool_outcome(
    result: ToolRunResult, detector: str
) -> tuple[list[dict], dict[str, int]]:
    # A completed run — clean or with findings — keeps the detector's
    # denominator. Only a failed run publishes no potential. Rustdoc's
    # no-library-packages skip also publishes none here; the merge may
    # still retire stale items from its previous-inventory evidence,
    # which is sound because a bin-only scope cannot emit rustdoc
    # findings at all. The zero-weight backlog detector publishes
    # no potential at all (excluded from the score pool).
    meta = result.meta if isinstance(result.meta, dict) else {}
    if result.status == "error" or meta.get("skipped"):
        return [], {}
    if detector == "clippy_pedantic":
        return [], {}
    return [], {detector: 0}


def _rust_tool_issue(entry: dict, detector: str, tier: int) -> Issue:
    detail = (
        entry.get("detail") if isinstance(entry.get("detail"), dict) else None
    )
    entry_tier = (
        4 if detail is not None and detail.get("feature_union_only") else tier
    )
    return make_issue(
        detector,
        entry["file"],
        tool_entry_name(entry, detector),
        tier=entry_tier,
        confidence="medium",
        summary=entry["message"],
        detail=detail,
    )


def _make_rust_tool_phase(label: str, runner: ToolResultRunner, detector: str, tier: int):
    def run(path: Path, lang) -> tuple[list[dict], dict[str, int]]:
        result = runner(path)
        if result.status == "error":
            _record_tool_failure_coverage(
                lang,
                detector=detector,
                label=label,
                result=result,
            )
        if not result.entries:
            return _empty_rust_tool_outcome(result, detector)
        issues = [
            _rust_tool_issue(entry, detector, tier)
            for entry in result.entries
        ]
        if detector == "clippy_pedantic":
            return issues, {}
        return issues, {detector: len(result.entries)}

    return DetectorPhase(label, run, detector_ids=(detector,))


def _entry_union_key(entry: dict) -> tuple[object, object]:
    return entry.get("file"), entry.get("line")


def _mark_entry_union_only(entry: dict) -> None:
    detail = entry.get("detail")
    if isinstance(detail, dict):
        detail["feature_union_only"] = True


def _mark_primary_union_only(primary, default_keys: set | None) -> None:
    for entry in primary.entries:
        if default_keys is None or _entry_union_key(entry) not in default_keys:
            _mark_entry_union_only(entry)


def _run_cargo_check_classified(path: Path) -> ToolResultRunner | object:
    """All-features check + default-features classification (§6).

    Returns a ``ToolResultRunner``-shaped callable. Entries that vanish
    without ``--all-features`` carry ``detail.feature_union_only`` and
    file at tier 4; the second run only classifies, never suppresses.
    Failures of the classification run are ignored (primary result wins).
    """
    primary = run_cargo_result(RUST_CHECK_CMD, path, parse_cargo_errors)
    if not primary.entries:
        return primary
    try:
        second = run_cargo_result(
            CARGO_ERROR_DEFAULT_FEATURES_CMD, path, parse_cargo_errors
        )
    except Exception:  # noqa: BLE001 - classification must never break the primary phase
        return primary
    # A failed/empty default run cannot prove union-only status for
    # any entry (an empty success proves all entries are union-only
    # only when the run succeeded; an error proves nothing). Treat
    # empty-success as all-union-only.
    if second.status == "error":
        return primary
    if not second.entries:
        _mark_primary_union_only(primary, None)
        return primary
    default_keys = {_entry_union_key(entry) for entry in second.entries}
    _mark_primary_union_only(primary, default_keys)
    return primary


def tool_phase_clippy():
    return _make_rust_tool_phase(
        RUST_CLIPPY_LABEL,
        lambda path: run_cargo_result(
            RUST_CLIPPY_CMD, path, parse_clippy_messages
        ),
        "clippy_warning",
        tier=2,
    )


def tool_phase_clippy_pedantic():
    """Zero-weight backlog phase: forced groups, tier 4, no potential."""
    return _make_rust_tool_phase(
        RUST_CLIPPY_BACKLOG_LABEL,
        lambda path: run_cargo_result(
            CLIPPY_BACKLOG_CMD, path, parse_clippy_backlog_messages
        ),
        "clippy_pedantic",
        tier=4,
    )


def tool_phase_check():
    return _make_rust_tool_phase(
        RUST_CHECK_LABEL,
        _run_cargo_check_classified,
        "cargo_error",
        tier=2,
    )


def tool_phase_rustdoc():
    return _make_rust_tool_phase(
        RUST_RUSTDOC_LABEL,
        run_rustdoc_result,
        "rustdoc_warning",
        tier=2,
    )


__all__ = [
    "RUST_CHECK_CMD",
    "RUST_CHECK_LABEL",
    "RUST_CLIPPY_BACKLOG_LABEL",
    "RUST_CLIPPY_CMD",
    "RUST_CLIPPY_LABEL",
    "RUST_COMPLEXITY_SIGNALS",
    "RUST_POLICY_DETECTOR_IDS",
    "RUST_POLICY_LABEL",
    "RUST_RUSTDOC_CMD",
    "RUST_RUSTDOC_LABEL",
    "RUST_SIGNATURE_LABEL",
    "phase_coupling",
    "phase_custom_policy",
    "phase_structural",
    "tool_phase_check",
    "tool_phase_clippy",
    "tool_phase_clippy_pedantic",
    "tool_phase_rustdoc",
]
