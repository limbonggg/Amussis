"""Issue generation pipeline (phase execution and normalization)."""

from __future__ import annotations

import concurrent.futures
import contextvars
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import colorize
from amussis.base.process_cancel import (
    ProcessCancelError,
    ProcessCancelToken,
    current_process_cancel_token,
    process_cancel_scope,
)
from amussis.engine.contracts.issues import Issue, suffix_occurrences
from amussis.engine.detectors.coverage_reports import FileCoverageMetrics
from amussis.engine.contracts.zones import (
    ZONE_POLICIES,
    FileZoneMap,
    Zone,
    should_skip_issue,
)
from amussis.engine.planning.helpers import is_subjective_phase
from amussis.languages.framework import (
    DetectorCoverageRecord,
    DetectorPhase,
    LangConfig,
    LangRun,
    PHASE_FAILURE_REASON,
    auto_detect_lang,
    capability_report,
    clear_review_phase_prefetch,
    get_lang,
    consume_cargo_prefetch_outcome,
    make_lang_run,
    prewarm_review_phase_detectors,
    record_phase_failure,
)


@dataclass
class PlanScanOptions:
    """Config object for scan execution behavior."""

    include_slow: bool = True
    zone_overrides: dict[str, str] | None = None
    profile: str = "full"
    coverage_metrics: dict[str, FileCoverageMetrics] | None = None


def _stderr(msg: str, color: str = "dim") -> None:
    print(colorize(msg, color), file=sys.stderr)

def _phase_failure_detail(exc: BaseException) -> str:
    """Render an exception as a single short line naming its type and message."""
    message = " ".join(str(exc).split())
    if len(message) > 200:
        message = message[:197] + "..."
    name = type(exc).__name__
    return f"{name}: {message}" if message else name

def _fallback_phase_failure(
    detector_key: object, payload: object
) -> tuple[str, DetectorCoverageRecord] | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("reason") != PHASE_FAILURE_REASON:
        return None
    record = dict(payload)
    detector = str(record.get("detector", "") or "").strip() or str(
        detector_key
    ).strip()
    record["detector"] = detector
    record = cast(DetectorCoverageRecord, record)
    return _phase_failure_group_key(record, detector), record


def _phase_failure_group_key(
    record: DetectorCoverageRecord, detector: str
) -> str:
    summary = str(record.get("summary", "") or "").strip()
    return summary or detector


def phase_failures(lang: LangRun | None) -> list[DetectorCoverageRecord]:
    """Return one human failure record per crashed detector phase.

    The ephemeral ``phase_failures`` ledger is authoritative when the runtime
    carries one: it holds one entry per crashed phase even when that phase
    declared several detector ids and published several coverage records.
    Runtimes that predate the ledger (older or partial ``LangRun`` shapes) fall
    back to the ``phase_error`` records in ``detector_coverage``, grouped by
    their shared summary so a multi-id phase still counts once.
    """
    if lang is None:
        return []

    ledger = getattr(lang, "phase_failures", None)
    if isinstance(ledger, list):
        return [dict(entry) for entry in ledger if isinstance(entry, dict)]

    coverage = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage, dict):
        return []

    grouped: dict[str, DetectorCoverageRecord] = {}
    for detector_key, payload in coverage.items():
        failure = _fallback_phase_failure(detector_key, payload)
        if failure is not None:
            grouped.setdefault(*failure)
    return list(grouped.values())


def _resolve_lang(
    lang: LangConfig | LangRun | None, project_root: Path
) -> LangConfig | LangRun:
    if lang is not None:
        return lang

    detected = auto_detect_lang(project_root)
    if detected is None:
        raise ValueError(
            f"could not detect a language under {project_root}: no source files "
            "of any supported language were found; pass an explicit lang"
        )
    return get_lang(detected)


def _build_zone_map(
    path: Path, lang: LangRun, zone_overrides: dict[str, str] | None
) -> None:
    if not (lang.zone_rules and lang.file_finder):
        return

    files = lang.file_finder(path)
    lang.zone_map = FileZoneMap(
        files, lang.zone_rules, rel_fn=rel_to_project, overrides=zone_overrides
    )
    counts = lang.zone_map.counts()
    zone_str = ", ".join(
        f"{zone}: {count}" for zone, count in sorted(counts.items()) if count > 0
    )
    _stderr(f"  Zones: {zone_str}")

    report = capability_report(lang)
    if report is not None:
        present, missing = report
        if present:
            _stderr(f"  Capabilities: {', '.join(present)}")
        if missing:
            _stderr(f"  Not available: {', '.join(missing)}")


def _select_phases(
    lang: LangRun, *, include_slow: bool, profile: str
) -> list[DetectorPhase]:
    active_profile = profile if profile in {"objective", "full", "ci"} else "full"
    phases = lang.phases
    if not include_slow or active_profile == "ci":
        phases = [phase for phase in phases if not phase.slow]
    if active_profile in {"objective", "ci"}:
        phases = [phase for phase in phases if not is_subjective_phase(phase)]
    return phases


_DEFAULT_MAX_SCAN_WORKERS = 4


def _gil_enabled() -> bool:
    """Whether this interpreter currently serializes bytecode with the GIL.

    Free-threaded builds can report ``False`` through
    ``sys._is_gil_enabled``; interpreters without that probe (Python < 3.13)
    always hold the GIL.
    """
    probe = getattr(sys, "_is_gil_enabled", None)
    return True if probe is None else bool(probe())


def _resolve_scan_workers() -> int:
    """Return max worker threads for parallel-safe detector waves.

    Controlled by ``AMUSSIS_SCAN_WORKERS`` (set to ``1`` to force sequential
    execution). Unset or non-integer values default to one worker while the
    interpreter holds the GIL: detector phases are CPU-bound, so threads only
    add contention and memory. A free-threaded interpreter defaults to
    ``min(4, max(1, os.cpu_count() or 1))``, and setting
    ``AMUSSIS_SCAN_WORKERS`` above one still overlaps phases that wait on
    external subprocesses under the GIL.
    """
    raw = os.environ.get("AMUSSIS_SCAN_WORKERS", "").strip()
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = None
        if parsed is not None:
            return max(1, parsed)
    if _gil_enabled():
        return 1
    return min(_DEFAULT_MAX_SCAN_WORKERS, max(1, os.cpu_count() or 1))


def _partition_phase_waves(
    phases: list[DetectorPhase],
) -> list[list[tuple[int, DetectorPhase]]]:
    """Group consecutive ``parallel_safe`` phases into concurrent waves.

    Any phase with ``parallel_safe=False`` acts as a sequential barrier: all
    prior waves finish before it starts, and it finishes before any subsequent
    wave starts.
    """
    waves: list[list[tuple[int, DetectorPhase]]] = []
    current_parallel: list[tuple[int, DetectorPhase]] = []
    for idx, phase in enumerate(phases, start=1):
        if getattr(phase, "parallel_safe", False) is True:
            current_parallel.append((idx, phase))
        else:
            if current_parallel:
                waves.append(current_parallel)
                current_parallel = []
            waves.append([(idx, phase)])
    if current_parallel:
        waves.append(current_parallel)
    return waves


def _execute_phase_isolated(
    path: Path, lang: LangRun, phase: DetectorPhase
) -> tuple[list[Issue], dict[str, int], Exception | None]:
    """Execute one detector phase and capture any exception without mutating failure ledgers."""
    try:
        # Prefetched cargo slots consume the background outcome
        # instead of re-running their tool; every other phase (and
        # any slot without a prefetched outcome) runs normally.
        prefetched = consume_cargo_prefetch_outcome(
            lang, phase.label, scan_root=path
        )
        if prefetched is not None:
            return prefetched.issues, prefetched.potentials, None
        phase_issues, phase_potentials = phase.run(path, lang)
        return phase_issues, phase_potentials, None
    except ProcessCancelError:
        raise
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        return [], {}, exc


def _merge_phase_outcome(
    lang: LangRun,
    idx: int,
    total: int,
    phase: DetectorPhase,
    outcome: tuple[list[Issue], dict[str, int], Exception | None],
    issues: list[Issue],
    all_potentials: dict[str, int],
) -> None:
    """Merge one phase outcome onto main-thread accumulators in phase-index order."""
    phase_issues, phase_potentials, exc = outcome
    if exc is not None:
        record_phase_failure(lang, phase, exc)
        _stderr(
            f"  [{idx}/{total}] {phase.label} FAILED: "
            f"{_phase_failure_detail(exc)} — continuing with remaining phases.",
            "yellow",
        )
        return
    all_potentials.update(phase_potentials)
    issues.extend(phase_issues)


_PhaseOutcome = tuple[list[Issue], dict[str, int], Exception | None]
_PhaseFuture = tuple[int, DetectorPhase, concurrent.futures.Future[_PhaseOutcome]]


def _run_wave_sequential(
    path: Path, lang: LangRun, wave: list[tuple[int, DetectorPhase]], total: int,
    issues: list[Issue], all_potentials: dict[str, int],
) -> None:
    for idx, phase in wave:
        _stderr(f"  [{idx}/{total}] {phase.label}...")
        outcome = _execute_phase_isolated(path, lang, phase)
        _merge_phase_outcome(lang, idx, total, phase, outcome, issues, all_potentials)


def _announce_wave(wave: list[tuple[int, DetectorPhase]], total: int) -> None:
    for idx, phase in wave:
        _stderr(f"  [{idx}/{total}] {phase.label}...")


def _submit_wave(
    pool: concurrent.futures.ThreadPoolExecutor, path: Path, lang: LangRun,
    wave: list[tuple[int, DetectorPhase]], futures: list[_PhaseFuture],
) -> None:
    for idx, phase in wave:
        ctx = contextvars.copy_context()
        fut = pool.submit(ctx.run, _execute_phase_isolated, path, lang, phase)
        futures.append((idx, phase, fut))


def _collect_wave(
    lang: LangRun, total: int, futures: list[_PhaseFuture],
    issues: list[Issue], all_potentials: dict[str, int],
) -> None:
    # Collect and merge strictly in deterministic phase-index order.
    for idx, phase, fut in futures:
        outcome = fut.result()
        _merge_phase_outcome(lang, idx, total, phase, outcome, issues, all_potentials)


def _abort_pool(
    pool: concurrent.futures.ThreadPoolExecutor, futures: list[_PhaseFuture],
) -> None:
    token = current_process_cancel_token()
    if token is not None:
        token.cancel()
    for _, _, pending in futures:
        pending.cancel()
    pool.shutdown(wait=False, cancel_futures=True)


def _run_wave_parallel(
    path: Path, lang: LangRun, wave: list[tuple[int, DetectorPhase]], total: int,
    workers: int, issues: list[Issue], all_potentials: dict[str, int],
) -> None:
    max_workers = min(workers, len(wave))
    _announce_wave(wave, total)
    futures: list[_PhaseFuture] = []
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    try:
        _submit_wave(pool, path, lang, wave, futures)
        _collect_wave(lang, total, futures, issues, all_potentials)
    except BaseException:
        _abort_pool(pool, futures)
        raise
    else:
        pool.shutdown(wait=True)


def _run_phases(
    path: Path, lang: LangRun, phases: list[DetectorPhase]
) -> tuple[list[Issue], dict[str, int]]:
    issues: list[Issue] = []
    all_potentials: dict[str, int] = {}
    total = len(phases)
    workers = _resolve_scan_workers()
    waves = _partition_phase_waves(phases)
    for wave in waves:
        if workers <= 1 or len(wave) <= 1:
            _run_wave_sequential(path, lang, wave, total, issues, all_potentials)
            continue
        _run_wave_parallel(path, lang, wave, total, workers, issues, all_potentials)
    return issues, all_potentials


def _issue_zone(
    zone_map: FileZoneMap, file_path: str, detector: object
) -> Zone:
    if detector == "flat_dirs":
        return zone_map.get_directory(file_path)
    return zone_map.get(file_path)


def _apply_issue_zone(issue: Issue, lang: LangRun) -> None:
    if lang.zone_map is None:
        return
    file_path = issue.get("file", "")
    detector = issue.get("detector")
    zone = _issue_zone(lang.zone_map, file_path, detector)
    issue["zone"] = zone.value
    policy = ZONE_POLICIES.get(zone)
    if policy and detector in policy.downgrade_detectors:
        issue["confidence"] = "low"


def _stamp_issue_context(issues: list[Issue], lang: LangRun) -> None:
    if not issues:
        return

    for issue in issues:
        issue["lang"] = lang.name
        _apply_issue_zone(issue, lang)


def _filter_zone_skipped_issues(issues: list[Issue], lang: LangRun) -> list[Issue]:
    """Apply zone policy once to every normalized phase result.

    Individual phases often filter their raw entries, but raw entry shapes
    differ (for example, smell findings group matches across files).  A final
    normalized-issue gate prevents a phase omission from admitting generated,
    vendor, or otherwise policy-skipped findings into persistent state.
    """
    if lang.zone_map is None:
        return issues

    filtered: list[Issue] = []
    for issue in issues:
        filepath = issue.get("file")
        detector = issue.get("detector")
        if (
            isinstance(filepath, str)
            and isinstance(detector, str)
            and should_skip_issue(lang.zone_map, filepath, detector)
        ):
            continue
        filtered.append(issue)
    return filtered


def _generate_issues_from_lang(
    path: Path,
    lang: LangRun,
    *,
    include_slow: bool = True,
    zone_overrides: dict[str, str] | None = None,
    profile: str = "full",
    coverage_metrics: dict[str, FileCoverageMetrics] | None = None,
) -> tuple[list[Issue], dict[str, int]]:
    """Run detector phases from a LangRun."""
    if coverage_metrics is not None:
        lang.runtime_cache["coverage_report_metrics"] = coverage_metrics
    _build_zone_map(path, lang, zone_overrides)
    phases = _select_phases(lang, include_slow=include_slow, profile=profile)
    cancel_token = ProcessCancelToken(
        parent=current_process_cancel_token(), name="scan"
    )
    try:
        with process_cancel_scope(cancel_token):
            try:
                prewarm_review_phase_detectors(path, lang, phases)
            except Exception as exc:  # noqa: BLE001 - prefetch is an optimization
                _stderr(
                    f"  Phase prefetch unavailable: {_phase_failure_detail(exc)}",
                    "yellow",
                )
            issues, all_potentials = _run_phases(path, lang, phases)
    finally:
        cancel_token.cancel()
        try:
            clear_review_phase_prefetch(lang)
        except Exception as exc:  # noqa: BLE001 - cleanup must not lose results
            _stderr(
                f"  Phase cleanup failed: {_phase_failure_detail(exc)}", "yellow"
            )
    issues = _filter_zone_skipped_issues(issues, lang)
    suffix_occurrences(issues)
    _stamp_issue_context(issues, lang)
    _stderr(f"\n  Total: {len(issues)} issues")
    failures = phase_failures(lang)
    if failures:
        labels = ", ".join(str(entry.get("detector", "?")) for entry in failures)
        _stderr(
            f"  Incomplete scan: {len(failures)} phase(s) failed ({labels}).",
            "yellow",
        )
    return issues, all_potentials


def generate_issues(
    path: Path,
    lang: LangConfig | LangRun | None = None,
    *,
    options: PlanScanOptions | None = None,
) -> tuple[list[Issue], dict[str, int]]:
    """Run all detectors and convert results to normalized issues."""
    resolved_options = options or PlanScanOptions()

    resolved_lang = _resolve_lang(lang, get_project_root())
    runtime_lang = make_lang_run(resolved_lang)
    return _generate_issues_from_lang(
        path,
        runtime_lang,
        include_slow=resolved_options.include_slow,
        zone_overrides=resolved_options.zone_overrides,
        profile=resolved_options.profile,
        coverage_metrics=resolved_options.coverage_metrics,
    )
