"""Shared helpers for per-dimension evidence ranking scorers.

Leaf module: imported by both ``prepare_batches_ranking`` and
``prepare_batches_ranking_scores``; imports neither, so the scorer split
stays acyclic.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.intelligence.review._context.models import HolisticContext


def _num(value: object) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _items(section: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    raw = section.get(key, [])
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, Mapping)]


def _paths(section: Mapping[str, Any], key: str) -> list[str]:
    raw = section.get(key, [])
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, str)]




def _complexity_scores(ctx: HolisticContext) -> dict[str, float]:
    scores: dict[str, float] = {}
    for section in (ctx.abstractions, ctx.scan_evidence):
        for entry in _items(section, "complexity_hotspots"):
            path = str(entry.get("file", ""))
            if not path or path in scores:
                continue
            scores[path] = (
                _num(entry.get("loc")) / 100.0
                + _num(entry.get("complexity_score"))
                + _num(entry.get("component_count")) * 3.0
                + _num(entry.get("monster_functions")) * 10.0
            )
    return scores


def _signal_density(ctx: HolisticContext) -> dict[str, float]:
    density: dict[str, float] = {}
    for entry in _items(ctx.scan_evidence, "signal_density"):
        path = str(entry.get("file", ""))
        if path:
            density[path] = (
                _num(entry.get("detector_count"))
                + _num(entry.get("issue_count")) * 0.1
                + _num(entry.get("count", entry.get("density", entry.get("signals"))))
            )
    return density


def _exclusivity(ctx: HolisticContext, path: str) -> float:
    """How many *other* dimensions' primary signals name this file.

    A file carrying another dimension's primary signal but not this
    dimension's own is evidence the other reviewer needs more; discounting
    it here is what keeps sibling lists from collapsing onto one shared
    core. Penalty is small relative to primary-signal weights (8-20) so a
    file with its own strong signal always outranks a discounted one.
    """
    hits = 0
    for block in (
        (ctx.abstractions, "typed_dict_violations"),
        (ctx.abstractions, "pass_through_wrappers"),
        (ctx.abstractions, "facade_modules"),
        (ctx.dependencies, "deferred_import_density"),
        (ctx.coupling, "boundary_violations"),
        (ctx.errors, "exception_hotspots"),
        (ctx.testing, "critical_untested"),
        (ctx.coupling, "module_level_io"),
        (ctx.scan_evidence, "mutable_globals"),
        (ctx.abstractions, "wide_param_bags"),
        (ctx.scan_evidence, "dead_code"),
    ):
        section, key = block
        for entry in _items(section, key):
            if entry.get("file") == path:
                hits += 1
                break
    return float(hits)






# --- per-dimension scorers -------------------------------------------------
# Each scorer reads only pool membership totalled over its own signal: a file
# with no matching signal scores 0 and keeps its collector position, so
# ranking reorders the pool but never invents evidence.


