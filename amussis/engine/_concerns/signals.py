"""Signal extraction helpers for concern generation."""

from __future__ import annotations

import re
from typing import Any

from amussis.base.coercions import coerce_mapping
from .constants import ELEVATED_LOC, ELEVATED_MAX_NESTING, ELEVATED_MAX_PARAMS
from .types import ConcernSignals
from .utils import _update_max_signal


def _metric_for_signal_name(name: str) -> str | None:
    """Map a structured complexity-signal name to the concern metric it feeds."""
    lowered = name.strip().lower()
    if "param" in lowered:
        return "max_params"
    if "nest" in lowered:
        return "max_nesting"
    return None


def _numeric_count(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _measurement_metric(measurement: object) -> tuple[str, float] | None:
    if not isinstance(measurement, dict):
        return None
    metric = _metric_for_signal_name(str(measurement.get("name", "")))
    count = _numeric_count(measurement.get("count"))
    if metric is None or count is None:
        return None
    return metric, count


def _apply_measurements(result: dict[str, float], raw_measurements: object) -> None:
    if not isinstance(raw_measurements, list):
        return
    for measurement in raw_measurements:
        parsed = _measurement_metric(measurement)
        if parsed is None:
            continue
        metric, count = parsed
        result[metric] = max(result.get(metric, 0.0), count)


def _apply_signal_strings(result: dict[str, float], raw_signals: object) -> None:
    if not isinstance(raw_signals, list):
        return
    for signal in raw_signals:
        if not isinstance(signal, str):
            continue
        params = re.search(r"(\d+)\s*params", signal)
        if params:
            result["max_params"] = max(
                result.get("max_params", 0),
                float(params.group(1)),
            )
        nesting = re.search(r"nesting depth\s*(\d+)", signal)
        if nesting:
            result["max_nesting"] = max(
                result.get("max_nesting", 0),
                float(nesting.group(1)),
            )


def _parse_complexity_signals(detail: dict[str, Any]) -> dict[str, float]:
    """Read params/nesting measurements from structural complexity signals.

    Structured ``complexity_measurements`` (``{name, count}`` emitted by the
    complexity detector) are authoritative; the label regexes remain as a
    fallback for issue payloads persisted before measurements existed.
    """
    result: dict[str, float] = {}
    _apply_measurements(result, detail.get("complexity_measurements", []))
    _apply_signal_strings(result, detail.get("complexity_signals", []))
    return result


def _update_structural_signals(signals: ConcernSignals, detail: dict[str, Any]) -> None:
    _update_max_signal(signals, "loc", detail.get("loc", 0))
    parsed = _parse_complexity_signals(detail)
    for key in ("max_params", "max_nesting"):
        if key in parsed:
            _update_max_signal(signals, key, parsed[key])


def _handle_smells_finding(
    signals: ConcernSignals,
    detail: dict[str, Any],
    monster_funcs: list[str],
) -> None:
    if detail.get("smell_id") != "monster_function":
        return
    _update_max_signal(signals, "monster_loc", detail.get("loc", 0))
    function_name = detail.get("function", "")
    if isinstance(function_name, str) and function_name:
        monster_funcs.append(function_name)


def _extract_signals(issues: list[dict[str, Any]]) -> ConcernSignals:
    """Extract key quantitative signals from a file's issues."""
    signals: ConcernSignals = {}
    monster_funcs: list[str] = []

    for finding in issues:
        detector = finding.get("detector", "")
        detail_raw = coerce_mapping(finding.get("detail"))
        detail = detail_raw if isinstance(detail_raw, dict) else {}

        if detector == "structural":
            _update_structural_signals(signals, detail)
        if detector == "smells":
            _handle_smells_finding(signals, detail, monster_funcs)

    if monster_funcs:
        signals["monster_funcs"] = monster_funcs
    return signals


def _has_elevated_signals(issues: list[dict[str, Any]]) -> bool:
    """Return whether any issue has strong enough signals to flag on its own."""
    for finding in issues:
        detector = finding.get("detector", "")
        detail_raw = coerce_mapping(finding.get("detail"))
        detail = detail_raw if isinstance(detail_raw, dict) else {}

        if detector == "structural":
            if detail.get("loc", 0) >= ELEVATED_LOC:
                return True
            parsed = _parse_complexity_signals(detail)
            if parsed.get("max_params", 0) >= ELEVATED_MAX_PARAMS:
                return True
            if parsed.get("max_nesting", 0) >= ELEVATED_MAX_NESTING:
                return True

        if detector == "smells" and detail.get("smell_id") == "monster_function":
            return True

        if detector in (
            "dupes",
            "boilerplate_duplication",
            "coupling",
            "responsibility_cohesion",
        ):
            return True

    return False


__all__ = ["_extract_signals", "_has_elevated_signals", "_parse_complexity_signals"]
