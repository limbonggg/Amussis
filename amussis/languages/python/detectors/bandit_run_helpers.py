"""Helpers for the Bandit adapter's command, report parsing and cleanup.

Split out of :mod:`amussis.languages.python.detectors.bandit_adapter` to keep
the adapter's run flow readable and the module under the size ratchet.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.engine.contracts.zones import FileZoneMap
from amussis.languages._framework.generic_parts.tool_runner import python_module_launcher
from amussis.languages.python.detectors.bandit_identity import assign_occurrence_suffixes
from amussis.languages.python.detectors.bandit_noqa import NoqaIndex

logger = logging.getLogger(__name__)

BanditRunState = Literal["ok", "missing_tool", "timeout", "error", "parse_error", "refused"]


def build_bandit_command(
    targets: list[Path],
    owned_ini: Path,
    *,
    exclude_dirs: list[str] | None,
    skip_tests: list[str] | None,
    recursive: bool,
    render_exclude: Callable[[list[str]], list[str]],
) -> list[str]:
    """Build the bandit argv for *targets* against the owned ini stub."""
    cmd = [
        *python_module_launcher("bandit"),
        "--ini",
        str(owned_ini),
        "-f",
        "json",
        "--quiet",
    ]
    if exclude_dirs:
        cmd.extend(["--exclude", ",".join(render_exclude(exclude_dirs))])
    if skip_tests:
        cmd.extend(["--skip", ",".join(skip_tests)])
    if recursive:
        cmd.extend(["-r", str(targets[0])])
    else:
        cmd.extend(str(target) for target in targets)
    return cmd


@dataclass(frozen=True)
class ParsedBanditReport:
    """Bandit JSON report fields after container-shape validation."""

    results: list[object]
    metrics: dict[str, object]
    errors: object
    files_scanned: int


def parse_bandit_report(stdout: str) -> tuple[ParsedBanditReport | None, str]:
    """Parse bandit JSON stdout; return ``(None, error)`` on decode failure."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return None, str(exc)

    raw_results = data.get("results", [])
    metrics = data.get("metrics", {})
    errors = data.get("errors", [])
    if not isinstance(raw_results, list):
        raw_results = []
    if not isinstance(metrics, dict):
        metrics = {}

    files_scanned = sum(
        1
        for key in metrics
        if key != "_totals" and not key.endswith("_totals")
    )
    return (
        ParsedBanditReport(
            results=raw_results,
            metrics=metrics,
            errors=errors,
            files_scanned=files_scanned,
        ),
        "",
    )


def collect_bandit_entries(
    raw_results: list[object],
    zone_map: FileZoneMap | None,
    noqa_index: NoqaIndex,
    entry_builder: Callable[[dict, FileZoneMap | None, NoqaIndex], dict | None],
) -> list[dict]:
    """Build, position-dedupe and occurrence-suffix bandit security entries."""
    entries: list[dict] = []
    seen_positions: set[tuple[str, str, int, int]] = set()

    for res in raw_results:
        if not isinstance(res, dict):
            continue
        entry = entry_builder(res, zone_map, noqa_index)
        if entry is None:
            continue
        raw_detail = entry.get("detail")
        detail = raw_detail if isinstance(raw_detail, dict) else {}
        # Column is part of the position: one line can hold two findings of
        # the same test (``exec(a); exec(b)`` -> two B102) and they must both
        # reach state. Same test, line and column is a duplicate.
        position = (
            str(entry.get("file", "")),
            str(entry.get("name", "")),
            int(detail.get("line") or 0),
            int(detail.get("col") or 0),
        )
        if position in seen_positions:
            continue
        seen_positions.add(position)
        entries.append(entry)
    assign_occurrence_suffixes(entries)
    return entries


def pack_target_batches(
    targets: list[str], *, target_bytes_per_batch: int
) -> list[list[str]]:
    """Pack target paths into byte-bounded batches without splitting order."""
    batches: list[list[str]] = []
    batch: list[str] = []
    size = 0
    for filename in targets:
        length = len(filename.encode()) + 1
        if batch and size + length > target_bytes_per_batch:
            batches.append(batch)
            batch, size = [], 0
        batch.append(filename)
        size += length
    if batch:
        batches.append(batch)
    return batches


def output_was_truncated(result: object) -> bool:
    """Whether the bounded runner capped any bandit output stream."""
    return (
        getattr(result, "output_truncated", False) is True
        or getattr(result, "stderr_truncated", False) is True
        or getattr(result, "truncated", False) is True
    )


def discard_owned_ini(path: Path) -> None:
    """Remove the per-run ini stub, logging only unlink OSErrors."""
    try:
        path.unlink()
    except OSError as exc:
        log_best_effort_failure(logger, "remove the bandit ini stub", exc)


def empty_output_status(
    *,
    returncode: object,
    fatal_returncode: bool,
    require_target_metrics: bool,
    target_count: int,
) -> tuple[BanditRunState, str]:
    """Classify a run that produced no stdout."""
    if fatal_returncode or returncode != 0:
        return "error", f"bandit exited with status {returncode}"
    if require_target_metrics:
        return "error", f"bandit produced no output for {target_count} target(s)"
    return "ok", ""


def _bandit_error_count(errors: object) -> int:
    return len(errors) if isinstance(errors, list) else 1


def _bandit_metric_paths(
    metrics: dict[str, object],
    project_root: Path,
) -> set[Path]:
    metric_paths: set[Path] = set()
    for path in metrics:
        if path == "_totals" or path.endswith("_totals"):
            continue
        metric_path = Path(path)
        if not metric_path.is_absolute():
            metric_path = project_root / path
        metric_paths.add(metric_path.resolve())
    return metric_paths


def _missing_bandit_targets(
    metrics: dict[str, object],
    targets: list[Path],
    get_root: Callable[[], Path],
) -> list[Path]:
    project_root = get_root()
    metric_paths = _bandit_metric_paths(metrics, project_root)
    return [target for target in targets if target.resolve() not in metric_paths]


def resolve_bandit_status(
    *,
    returncode: object,
    fatal_returncode: bool,
    errors: object,
    metrics: dict[str, object],
    targets: list[Path],
    require_target_metrics: bool,
    get_root: Callable[[], Path] = get_project_root,
) -> tuple[BanditRunState, str, bool]:
    """Classify a parsed bandit report as ok, fatal or partial."""
    if fatal_returncode:
        return "error", f"bandit exited with status {returncode}", True
    if errors:
        error_count = _bandit_error_count(errors)
        return "error", f"bandit reported {error_count} file error(s)", True
    if require_target_metrics:
        missing_targets = _missing_bandit_targets(metrics, targets, get_root)
        if missing_targets:
            return (
                "error",
                f"bandit omitted metrics for {len(missing_targets)} target(s)",
                True,
            )
    return "ok", "", False


__all__ = [
    "BanditRunState",
    "ParsedBanditReport",
    "build_bandit_command",
    "collect_bandit_entries",
    "discard_owned_ini",
    "empty_output_status",
    "output_was_truncated",
    "pack_target_batches",
    "parse_bandit_report",
    "resolve_bandit_status",
]
