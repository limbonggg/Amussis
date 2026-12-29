"""Repair-disclosure primitives shared by the persisted-state and plan layers.

Both ``engine/_state`` and ``engine/_plan`` repair documents on load. These
pieces — the report, the shape descriptor, and the shared operator
disclosure — are the generic contract between "a repair happened" and "the
load path tells the user about it". They live in ``base`` so either engine
layer can import them without creating a ``_plan`` ↔ ``_state`` import cycle.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


def discarded_shape(value: object) -> str:
    """Describe a malformed collection by its shape and size, for the report."""
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        count = len(value)
        noun = "entry" if count == 1 else "entries"
        return f"{type(value).__name__} with {count} {noun} discarded"
    return f"{type(value).__name__} discarded"


@dataclass
class RepairReport:
    """What a load-path repair changed, so it can be reported.

    Total loss and silent mutation are both failures of the same missing
    concept: a repair step that says what it repaired.
    """

    rekeyed: dict[str, str] = field(default_factory=dict)
    fields_fixed: list[tuple[str, str]] = field(default_factory=list)
    dropped: dict[str, list[str]] = field(default_factory=dict)
    replaced: dict[str, str] = field(default_factory=dict)

    def changed(self) -> bool:
        return bool(self.rekeyed or self.fields_fixed or self.dropped or self.replaced)

    def merge(self, other: RepairReport) -> None:
        self.rekeyed.update(other.rekeyed)
        self.fields_fixed.extend(other.fields_fixed)
        self.dropped.update(other.dropped)
        self.replaced.update(other.replaced)

    def summary(self) -> str:
        """Counts only -- never keys, ids, or field names from the document.

        Repair reports are rendered to stderr and the log at WARNING, and
        their detail entries are keyed by document-controlled strings
        (work-item ids, dimension names, metric keys). Echoing them would
        reproduce scanned-tree content in operator logs, so the summary
        carries counts alone; the repaired document itself remains on disk
        for inspection.
        """
        return "; ".join(
            [
                f"{len(self.rekeyed)} rekeyed",
                f"{len(self.fields_fixed)} fields fixed",
                f"{len(self.dropped)} dropped",
                f"{len(self.replaced)} replaced",
            ]
        )


def report_repair(
    report: RepairReport,
    path: Path,
    quarantine: Path | None,
    *,
    label: str,
    noun: str,
    stderr: Callable[[str], None],
    log: Callable[[int, str], None],
) -> None:
    """Tell the operator that a load-path repair happened.

    Both persistence layers emit the same disclosure: a stderr line for the
    person at the terminal and a WARNING log record. The repair detail itself
    carries counts only (see :meth:`RepairReport.summary`); the document path
    and quarantine location are appended. *label* names the document in the
    stderr line ("Plan"/"State"); *noun* names it in the log line
    ("plan"/"state").

    Both injected sinks are called sequentially and must be exception-safe:
    the callers pass the best-effort wrappers, and an exception from one sink
    would skip the other and could fail the load path.
    """
    preserved = f"; original preserved at {quarantine}" if quarantine else ""
    summary = report.summary()
    stderr(f"  ⚠ {label} file repaired ({summary}){preserved}.")
    log(logging.WARNING, f"Repaired {noun} {path} ({summary}){preserved}")


__all__ = ["RepairReport", "discarded_shape", "report_repair"]
