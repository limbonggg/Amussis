"""Structural signal helpers shared across language phase implementations."""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.file_paths import count_lines
from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.issues import Issue


def add_structural_signal(structural: dict, file: str, signal: str, detail: dict):
    """Add a complexity signal to the per-file structural dict.

    Accumulates signals per file so they can be merged into tiered issues.
    """
    f = resolve_path(file)
    structural.setdefault(f, {"signals": [], "detail": {}})
    structural[f]["signals"].append(signal)
    structural[f]["detail"].update(detail)


def _ensure_structural_loc(filepath: str, detail: dict) -> None:
    if "loc" in detail:
        return
    try:
        path = (
            Path(filepath)
            if Path(filepath).is_absolute()
            else get_project_root() / filepath
        )
        detail["loc"] = count_lines(path)
    except (OSError, UnicodeDecodeError):
        detail["loc"] = 0


def _structural_issue(
    filepath: str, data: dict, *, complexity_only_min: int
) -> Issue | None:
    signals = data["signals"]
    is_complexity_only = all(s.startswith("complexity") for s in signals)
    if is_complexity_only and data["detail"].get("complexity_score", 0) < complexity_only_min:
        return None
    signal_count = len(signals)
    tier = 4 if signal_count >= 3 else 3
    confidence = "high" if signal_count >= 3 else "medium"
    summary = "Large file: " + " / ".join(signals)
    return make_issue(
        "structural",
        filepath,
        "",
        tier=tier,
        confidence=confidence,
        summary=summary,
        detail=data["detail"],
    )


def merge_structural_signals(
    structural: dict,
    stderr_fn,
    *,
    complexity_only_min: int = 50,
) -> list[Issue]:
    """Convert per-file structural signals into tiered issues.

    3+ signals -> T4/high (needs decomposition).
    1-2 signals -> T3/medium.
    Complexity-only files (no large/god signals) need score >= complexity_only_min
    to be flagged — lower complexity in small files is normal, not decomposition-worthy.
    """
    results: list[Issue] = []
    suppressed = 0
    for filepath, data in structural.items():
        _ensure_structural_loc(filepath, data["detail"])
        issue = _structural_issue(
            filepath, data, complexity_only_min=complexity_only_min
        )
        if issue is None:
            suppressed += 1
            continue
        results.append(issue)
    if suppressed:
        stderr_fn(
            "         "
            f"{suppressed} complexity-only files below threshold (< {complexity_only_min})"
        )
    stderr_fn(f"         -> {len(results)} structural issues")
    return results


__all__ = ["add_structural_signal", "merge_structural_signals"]
