"""Selection helpers for the active scan coverage record."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.engine.contracts.coverage_types import ScanCoverageRecord
from amussis.engine.contracts.state_types import StateModel


def _coverage_sort_key(payload: dict) -> tuple[int, int | str] | None:
    sequence = payload.get("coverage_seq")
    if isinstance(sequence, int) and not isinstance(sequence, bool):
        return (1, sequence)
    stamp = payload.get("updated_at")
    if not isinstance(stamp, str) or not stamp:
        return None
    return (0, stamp)


def _latest_coverage_entry(
    scan_coverage: Mapping[str, Any],
) -> ScanCoverageRecord | None:
    latest_name: str | None = None
    latest_key: tuple[int, int | str] | None = None
    for name, payload in scan_coverage.items():
        if not isinstance(payload, dict):
            continue
        key = _coverage_sort_key(payload)
        if key is None:
            continue
        if latest_key is None or key > latest_key:
            latest_name, latest_key = str(name), key
    if latest_name is None:
        return None
    payload = scan_coverage[latest_name]
    return cast(ScanCoverageRecord, payload) if isinstance(payload, dict) else {}


def _latest_history_lang(state: StateModel) -> str | None:
    history = state.get("scan_history")
    if not isinstance(history, list) or not history:
        return None
    latest: object = history[-1]
    if not isinstance(latest, dict):
        return None
    lang_name = latest.get("lang")
    if not isinstance(lang_name, str) or not lang_name:
        return None
    return lang_name


def _coverage_for_history_lang(
    state: StateModel, scan_coverage: Mapping[str, Any]
) -> ScanCoverageRecord | None:
    lang_name = _latest_history_lang(state)
    if lang_name is None:
        return None
    payload = scan_coverage.get(lang_name)
    if isinstance(payload, dict):
        return cast(ScanCoverageRecord, payload)
    return None


def _single_coverage_entry(
    scan_coverage: Mapping[str, Any],
) -> ScanCoverageRecord | None:
    if len(scan_coverage) != 1:
        return None
    only = next(iter(scan_coverage.values()))
    return cast(ScanCoverageRecord, only) if isinstance(only, dict) else {}
