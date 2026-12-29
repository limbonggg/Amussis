"""Complexity signal detection: configurable per-language complexity signals."""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.exception_sets import GrammarUnavailable

logger = logging.getLogger(__name__)


def _call_compute_signal(sig, content, lines, filepath):
    accepts_filepath = "_filepath" in inspect.signature(sig.compute).parameters
    if accepts_filepath:
        return sig.compute(content, lines, _filepath=filepath)
    return sig.compute(content, lines)


def _measure_compute_signal(sig, content, lines, filepath):
    result = _call_compute_signal(sig, content, lines, filepath)
    if not result:
        return None
    count, label = result
    excess = max(0, count - sig.threshold) if sig.threshold else count
    return label, {"name": sig.name, "count": count}, excess * sig.weight


def _measure_pattern_signal(sig, content):
    count = len(re.findall(sig.pattern, content, re.MULTILINE))
    if count <= sig.threshold:
        return None
    return (
        f"{count} {sig.name}",
        {"name": sig.name, "count": count},
        (count - sig.threshold) * sig.weight,
    )


def _measure_signal(sig, content, lines, filepath):
    if sig.compute:
        return _measure_compute_signal(sig, content, lines, filepath)
    if sig.pattern:
        return _measure_pattern_signal(sig, content)
    return None


def _report_unavailable(sig, error, on_grammar_unavailable) -> None:
    if on_grammar_unavailable is not None:
        on_grammar_unavailable(error)
        return
    logger.warning("complexity signal %r skipped: %s", sig.name, error)


def _collect_signals(
    signals,
    content,
    lines,
    filepath,
    unavailable: dict[str, GrammarUnavailable],
    on_grammar_unavailable,
) -> tuple[list[str], list[dict[str, object]], int]:
    file_signals: list[str] = []
    signal_measurements: list[dict[str, object]] = []
    score = 0
    for sig in signals:
        if sig.name in unavailable:
            continue
        try:
            outcome = _measure_signal(sig, content, lines, filepath)
        except GrammarUnavailable as error:
            unavailable[sig.name] = error
            _report_unavailable(sig, error, on_grammar_unavailable)
            continue
        except (TypeError, ValueError, KeyError, AttributeError, re.error) as exc:
            log_best_effort_failure(
                logger,
                f"compute complexity signal '{sig.name}' for {filepath}",
                exc,
            )
            continue
        if outcome is None:
            continue
        label, measurement, score_delta = outcome
        file_signals.append(label)
        signal_measurements.append(measurement)
        score += score_delta
    return file_signals, signal_measurements, score


def _complexity_entry(
    path: Path,
    filepath,
    signals,
    unavailable: dict[str, GrammarUnavailable],
    threshold: int,
    min_loc: int,
    on_grammar_unavailable,
) -> dict | None:
    p = resolve_scan_file(filepath, scan_root=path)
    content = p.read_text(encoding="utf-8")
    lines = content.splitlines()
    loc = len(lines)
    if loc < min_loc:
        return None
    file_signals, signal_measurements, score = _collect_signals(
        signals,
        content,
        lines,
        filepath,
        unavailable,
        on_grammar_unavailable,
    )
    if not (file_signals and score >= threshold):
        return None
    return {
        "file": filepath,
        "loc": loc,
        "score": score,
        "signals": file_signals,
        "signal_measurements": signal_measurements,
    }


def detect_complexity(
    path: Path,
    signals,
    file_finder,
    threshold: int = 15,
    min_loc: int = 50,
    *,
    on_grammar_unavailable=None,
) -> tuple[list[dict], int]:
    """Detect files with complexity signals.

    A signal whose grammar cannot be initialised is dropped for the rest of the
    scan instead of raising: this detector is a public contract, so a caller
    must not have to remember to wrap it to avoid aborting a scan, and the
    remaining signals (native/regex ones need no grammar) still contribute.

    ``on_grammar_unavailable`` receives the :class:`GrammarUnavailable` so the
    caller can record reduced coverage; without it the failure is logged as a
    warning naming the grammar, so it is never silent.
    """
    files = file_finder(path)
    entries = []
    unavailable: dict[str, GrammarUnavailable] = {}
    for filepath in files:
        try:
            entry = _complexity_entry(
                path,
                filepath,
                signals,
                unavailable,
                threshold,
                min_loc,
                on_grammar_unavailable,
            )
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger,
                f"read complexity detector candidate {filepath}",
                exc,
            )
            continue
        if entry is not None:
            entries.append(entry)
    return sorted(entries, key=lambda e: (-e["score"], e["file"])), len(files)


__all__ = ["detect_complexity"]
