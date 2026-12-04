"""Payload builders for show command query/output serialization."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ShowPayloadMeta:
    total_matches: int | None = None
    hidden_by_detector: dict[str, int] | None = None
    noise_budget: int | None = None
    global_noise_budget: int | None = None


def build_show_payload(
    matches: list[dict[str, Any]],
    pattern: str,
    status_filter: str,
    meta: ShowPayloadMeta | None = None,
) -> dict[str, Any]:
    """Build the structured JSON payload shared by query file and --output."""
    resolved_meta = meta or ShowPayloadMeta()

    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_detector: dict[str, int] = defaultdict(int)
    by_tier: dict[int, int] = defaultdict(int)
    for issue in matches:
        by_file[issue["file"]].append(issue)
        by_detector[issue["detector"]] += 1
        by_tier[issue["tier"]] += 1

    hidden_by_detector = dict(resolved_meta.hidden_by_detector or {})
    payload = {
        "query": pattern,
        "status_filter": status_filter,
        "total": len(matches),
        "total_matching": (
            resolved_meta.total_matches
            if resolved_meta.total_matches is not None
            else len(matches)
        ),
        "summary": {
            "by_tier": {f"T{tier}": count for tier, count in sorted(by_tier.items())},
            "by_detector": dict(sorted(by_detector.items(), key=lambda item: -item[1])),
            "files": len(by_file),
        },
        "by_file": {
            fp: [
                {
                    "id": f["id"],
                    "tier": f["tier"],
                    "confidence": f["confidence"],
                    "summary": f["summary"],
                    "detail": f.get("detail", {}),
                }
                for f in fs
            ]
            for fp, fs in sorted(by_file.items(), key=lambda x: -len(x[1]))
        },
        "hidden": {
            "by_detector": hidden_by_detector,
            "total": sum(hidden_by_detector.values()),
        },
        "noise_budget": resolved_meta.noise_budget or 0,
        "noise_global_budget": resolved_meta.global_noise_budget or 0,
    }
    return payload


def build_show_document(
    matches: list[dict[str, Any]],
    pattern: str,
    status_filter: str,
    *,
    narrative: dict[str, Any],
    meta: ShowPayloadMeta | None = None,
) -> dict[str, Any]:
    """Build the single artifact written to both query.json and ``--output``.

    Zero-match and match invocations must produce the same key set: a machine
    consumer reading ``summary``/``by_file`` hit ``KeyError`` exactly when the
    result set was empty, because the zero-match path used to serialize a
    different shape (``total``/``issues``). One writer, one schema.
    """
    return {
        "command": "show",
        **build_show_payload(matches, pattern, status_filter, meta),
        "narrative": narrative,
    }


__all__ = ["ShowPayloadMeta", "build_show_document", "build_show_payload"]
