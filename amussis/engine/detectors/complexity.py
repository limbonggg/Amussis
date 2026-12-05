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
            p = resolve_scan_file(filepath, scan_root=path)
            content = p.read_text(encoding="utf-8")
            lines = content.splitlines()
            loc = len(lines)
            if loc < min_loc:
                continue

            file_signals = []
            signal_measurements: list[dict[str, object]] = []
            score = 0

            for sig in signals:
                if sig.name in unavailable:
                    continue
                try:
                    if sig.compute:
                        accepts_filepath = "_filepath" in inspect.signature(
                            sig.compute
                        ).parameters
                        if accepts_filepath:
                            result = sig.compute(content, lines, _filepath=filepath)
                        else:
                            result = sig.compute(content, lines)
                        if result:
                            count, label = result
                            file_signals.append(label)
                            signal_measurements.append(
                                {"name": sig.name, "count": count}
                            )
                            excess = (
                                max(0, count - sig.threshold) if sig.threshold else count
                            )
                            score += excess * sig.weight
                    elif sig.pattern:
                        count = len(re.findall(sig.pattern, content, re.MULTILINE))
                        if count > sig.threshold:
                            file_signals.append(f"{count} {sig.name}")
                            signal_measurements.append(
                                {"name": sig.name, "count": count}
                            )
                            score += (count - sig.threshold) * sig.weight
                except GrammarUnavailable as error:
                    unavailable[sig.name] = error
                    if on_grammar_unavailable is not None:
                        on_grammar_unavailable(error)
                    else:
                        logger.warning(
                            "complexity signal %r skipped: %s", sig.name, error
                        )
                    continue
                except (TypeError, ValueError, KeyError, AttributeError, re.error) as exc:
                    log_best_effort_failure(
                        logger,
                        f"compute complexity signal '{sig.name}' for {filepath}",
                        exc,
                    )
                    continue

            if file_signals and score >= threshold:
                entries.append(
                    {
                        "file": filepath,
                        "loc": loc,
                        "score": score,
                        "signals": file_signals,
                        "signal_measurements": signal_measurements,
                    }
                )
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger,
                f"read complexity detector candidate {filepath}",
                exc,
            )
            continue
    return sorted(entries, key=lambda e: (-e["score"], e["file"])), len(files)


__all__ = ["detect_complexity"]
