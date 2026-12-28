"""Typed boundary models for smell detector payload normalization."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, TypeAlias

from amussis.base.enums import Confidence

SmellSeverity: TypeAlias = Confidence
_VALID_SEVERITIES = frozenset(Confidence)


def coerce_confidence(
    value: object, *, default: Confidence = Confidence.MEDIUM
) -> Confidence:
    """Normalize a confidence token to the canonical enum.

    Unknown or malformed values fall back to *default* so callers that key
    scoring weights on the result never hold an unvalidated string.
    """
    try:
        return Confidence(str(value).strip().lower())
    except ValueError:
        return default


@dataclass(frozen=True)
class SmellMatch:
    """Normalized one-line smell evidence item."""

    file: str
    line: int
    content: str = ""

    def to_mapping(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "line": self.line,
            "content": self.content,
        }


@dataclass(frozen=True)
class SmellEntry:
    """Normalized smell entry with explicit severity and typed matches."""

    smell_id: str
    label: str
    severity: SmellSeverity
    matches: tuple[SmellMatch, ...]

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.smell_id,
            "label": self.label,
            "severity": self.severity,
            "matches": [match.to_mapping() for match in self.matches],
        }


def _normalize_match_line(raw: Mapping[str, Any]) -> int:
    line_value = raw.get("line")
    if isinstance(line_value, bool):
        raise ValueError("smell match line must be an integer")
    if isinstance(line_value, int):
        return line_value
    if line_value is None:
        raise ValueError("smell match line must be an integer")
    try:
        return int(line_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("smell match line must be an integer") from exc


def _normalize_match_content(
    raw: Mapping[str, Any],
    *,
    content_key: str,
    default_content: str,
) -> str:
    content_value = raw.get(content_key, default_content)
    if content_value is None:
        content_value = default_content
    if not isinstance(content_value, str):
        return str(content_value)
    return content_value


def normalize_smell_matches(
    raw_matches: Iterable[Mapping[str, Any]],
    *,
    content_key: str = "content",
    default_content: str = "",
) -> list[SmellMatch]:
    """Normalize detector match rows into SmellMatch models."""
    normalized: list[SmellMatch] = []
    for raw in raw_matches:
        file_value = raw.get("file")
        if not isinstance(file_value, str) or not file_value:
            raise ValueError("smell match missing string file")
        normalized.append(
            SmellMatch(
                file=file_value,
                line=_normalize_match_line(raw),
                content=_normalize_match_content(
                    raw,
                    content_key=content_key,
                    default_content=default_content,
                ),
            )
        )
    return normalized


def _smell_entry_id(raw: Mapping[str, Any]) -> str:
    smell_id = raw.get("id")
    if not isinstance(smell_id, str) or not smell_id:
        raise ValueError("smell entry missing string id")
    return smell_id


def _smell_entry_label(raw: Mapping[str, Any], smell_id: str) -> str:
    label = raw.get("label")
    if not isinstance(label, str) or not label:
        raise ValueError(f"smell entry {smell_id!r} missing string label")
    return label


def _smell_entry_severity(raw: Mapping[str, Any], smell_id: str) -> SmellSeverity:
    severity_raw = raw.get("severity")
    if not isinstance(severity_raw, str) or severity_raw not in _VALID_SEVERITIES:
        raise ValueError(f"smell entry {smell_id!r} has invalid severity")
    return Confidence(severity_raw)


def _smell_entry_matches(
    raw: Mapping[str, Any], smell_id: str
) -> tuple[SmellMatch, ...]:
    matches_raw = raw.get("matches", [])
    if not isinstance(matches_raw, list):
        raise ValueError(f"smell entry {smell_id!r} matches must be a list")
    return tuple(normalize_smell_matches(matches_raw))


def normalize_smell_entries(raw_entries: Iterable[Mapping[str, Any]]) -> list[SmellEntry]:
    """Normalize smell detector entries and validate required contract keys."""
    normalized: list[SmellEntry] = []
    for raw in raw_entries:
        smell_id = _smell_entry_id(raw)
        label = _smell_entry_label(raw, smell_id)
        severity = _smell_entry_severity(raw, smell_id)
        matches = _smell_entry_matches(raw, smell_id)
        normalized.append(
            SmellEntry(
                smell_id=smell_id,
                label=label,
                severity=severity,
                matches=matches,
            )
        )
    return normalized


__all__ = [
    "SmellEntry",
    "coerce_confidence",
    "SmellMatch",
    "SmellSeverity",
    "normalize_smell_entries",
    "normalize_smell_matches",
]
