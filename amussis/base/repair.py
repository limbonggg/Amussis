"""Repair-disclosure primitives shared by the persisted-state and plan layers.

Both ``engine/_state`` and ``engine/_plan`` repair documents on load. These
two pieces — the report and the shape descriptor — are the generic contract
between "a repair happened" and "the load path tells the user about it". They
live in ``base`` so either engine layer can import them without creating a
``_plan`` ↔ ``_state`` import cycle.
"""

from __future__ import annotations

from dataclasses import dataclass, field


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
    #: Whole collections replaced because they had the wrong shape. The value
    #: says what was found and how much of it went away, e.g.
    #: ``"list with 3 entries discarded"``. A shape repair that is not recorded
    #: here is a silent wipe: the load path quarantines only when this report
    #: says something changed.
    replaced: dict[str, str] = field(default_factory=dict)

    def changed(self) -> bool:
        return bool(self.rekeyed or self.fields_fixed or self.dropped or self.replaced)

    def merge(self, other: RepairReport) -> None:
        self.rekeyed.update(other.rekeyed)
        self.fields_fixed.extend(other.fields_fixed)
        self.dropped.update(other.dropped)
        self.replaced.update(other.replaced)

    def summary(self) -> str:
        parts = [
            f"{len(self.rekeyed)} rekeyed",
            f"{len(self.fields_fixed)} fields fixed",
            f"{len(self.dropped)} dropped",
            f"{len(self.replaced)} replaced",
        ]
        detail: list[str] = []
        if self.rekeyed:
            detail.append(
                "rekeyed: "
                + ", ".join(f"{old}->{new}" for old, new in sorted(self.rekeyed.items()))
            )
        if self.fields_fixed:
            detail.append(
                "fields: "
                + ", ".join(f"{item}.{name}" for item, name in self.fields_fixed)
            )
        if self.dropped:
            detail.append("dropped: " + ", ".join(sorted(self.dropped)))
        if self.replaced:
            detail.append(
                "replaced: "
                + ", ".join(
                    f"{key} ({description})"
                    for key, description in sorted(self.replaced.items())
                )
            )
        return "; ".join(parts + detail)


__all__ = ["RepairReport", "discarded_shape"]
