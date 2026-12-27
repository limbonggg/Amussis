"""Pure report clustering helpers for the jscpd adapter.

Extracted from :mod:`amussis.engine.detectors.jscpd_adapter` for
module-size headroom. Path resolution and skip predicates are passed
in by the adapter so its monkeypatch seams stay authoritative.
"""

import hashlib
from collections.abc import Callable
from pathlib import Path


def _fragment_key(fragment: str) -> str:
    return hashlib.sha256(
        fragment.strip()[:200].encode("utf-8", errors="replace")
    ).hexdigest()[:16]


def _cluster_duplicate(
    clusters: dict[str, dict],
    dup: dict,
    path_resolved: Path,
    *,
    to_scan_relative: Callable[[Path, str], str | None],
    is_skipped_pair: Callable[[str, str], bool],
) -> None:
    fragment = dup.get("fragment", "")
    fragment_key = _fragment_key(fragment)

    first = dup.get("firstFile", {})
    second = dup.get("secondFile", {})
    first_rel = to_scan_relative(path_resolved, first.get("name", ""))
    second_rel = to_scan_relative(path_resolved, second.get("name", ""))
    if first_rel is None or second_rel is None:
        return
    if is_skipped_pair(first_rel, second_rel):
        return

    lines = dup.get("lines", 0)
    if fragment_key not in clusters:
        clusters[fragment_key] = {
            "id": fragment_key,
            "lines": lines,
            "fragment": fragment,
            "files": {},
        }

    cluster = clusters[fragment_key]
    for name, info in [(first_rel, first), (second_rel, second)]:
        if name not in cluster["files"]:
            cluster["files"][name] = info.get("start", 0)


def _cluster_entry(cluster: dict) -> dict | None:
    files = cluster["files"]
    if len(files) < 2:
        return None
    locations = [
        {"file": f, "line": line}
        for f, line in sorted(files.items(), key=lambda kv: kv[0])
    ]
    return {
        "id": cluster["id"],
        "distinct_files": len(files),
        "window_size": cluster["lines"],
        "locations": locations,
        "sample": cluster["fragment"].splitlines()[:4],
    }
