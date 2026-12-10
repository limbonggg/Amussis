"""Shared helpers for mechanical evidence cluster builders."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from amussis.base.coercions import coerce_mapping


def _get_detail(issue: Mapping[str, Any], key: str, default: Any = None) -> Any:
    detail = coerce_mapping(issue.get("detail"))
    return detail.get(key, default)


def _get_signals(issue: Mapping[str, Any]) -> dict:
    detail = coerce_mapping(issue.get("detail"))
    signals = detail.get("signals")
    if isinstance(signals, dict):
        return signals
    return detail


def _safe_num(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return float(value)
    return default


__all__ = ["_get_detail", "_get_signals", "_safe_num"]
