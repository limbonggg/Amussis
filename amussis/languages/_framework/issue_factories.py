"""Issue factory functions — normalize raw detector output into Issue dicts."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.enums import Confidence, Tier
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.engine.detectors.flat_dirs import format_flat_dir_summary
from amussis.languages._framework.base.smell_contracts import coerce_confidence


def make_unused_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Transform raw unused-detector entries into normalized issues.

    Shared by both Python and TypeScript unused phases.
    """
    results = []
    for e in entries:
        tier = 1 if e["category"] == "imports" else 2
        results.append(
            make_issue(
                "unused",
                e["file"],
                e["name"],
                tier=tier,
                confidence="high",
                summary=f"Unused {e['category']}: {e['name']}",
                detail={"line": e["line"], "category": e["category"]},
            )
        )
    stderr_fn(f"         {len(entries)} instances -> {len(results)} issues")
    return results


def _dupe_summary(
    e: Mapping[str, Any],
    a: Mapping[str, Any],
    b: Mapping[str, Any],
    kind_label: str,
    cluster_size: int,
) -> str:
    if cluster_size > 2:
        return (
            f"{kind_label} dupe cluster ({cluster_size} functions, "
            f"{e['similarity']:.0%} similar): "
            f"{a['name']} ({rel_to_project(a['file'])}:{a['line']}), "
            f"{b['name']} ({rel_to_project(b['file'])}:{b['line']}), ..."
        )
    return (
        f"{kind_label} dupe: "
        f"{a['name']} ({rel_to_project(a['file'])}:{a['line']}) <-> "
        f"{b['name']} ({rel_to_project(b['file'])}:{b['line']}) [{e['similarity']:.0%}]"
    )


def _dupe_issue(e: Mapping[str, Any]) -> Issue | None:
    a, b = e["fn_a"], e["fn_b"]
    if a["loc"] < 10 and b["loc"] < 10:
        return None
    cluster_size = e.get("cluster_size", 2)
    pair = sorted([(a["file"], a["name"]), (b["file"], b["name"])])
    name = f"{pair[0][1]}::{rel_to_project(pair[1][0])}::{pair[1][1]}"
    tier = 2 if e["kind"] == "exact" else 3
    conf = "high" if e["kind"] == "exact" else "low"
    kind_label = "Exact" if e["kind"] == "exact" else "Near"
    return make_issue(
        "dupes",
        pair[0][0],
        name,
        tier=tier,
        confidence=conf,
        summary=_dupe_summary(e, a, b, kind_label, cluster_size),
        detail={
            "fn_a": a,
            "fn_b": b,
            "similarity": e["similarity"],
            "kind": e["kind"],
            "cluster_size": cluster_size,
            "cluster": e.get("cluster", [a, b]),
        },
    )


def make_dupe_issues(
    entries: Sequence[Mapping[str, Any]], stderr_fn
) -> list[Issue]:
    """Transform clustered duplicate entries into normalized issues.

    Each entry represents a cluster of similar functions. One issue per cluster.
    """
    results = []
    for e in entries:
        issue = _dupe_issue(e)
        if issue is not None:
            results.append(issue)
    suppressed = sum(
        1 for e in entries if e["fn_a"]["loc"] < 10 and e["fn_b"]["loc"] < 10
    )
    stderr_fn(
        f"         {len(entries)} clusters, {suppressed} suppressed "
        "(both <10 LOC; near pass needs >=15 LOC)"
    )
    return results


def _entry_in_skip_dir(file_path: str, skip_dir_names: set[str] | None) -> bool:
    if not skip_dir_names:
        return False
    parts = Path(file_path).parts
    return any(p in skip_dir_names for p in parts)


def _is_colocated(e: dict, get_area, suppress_colocated: bool) -> bool:
    if not suppress_colocated or not get_area:
        return False
    src_area = get_area(rel_to_project(e["file"]))
    imp_area = get_area(e["sole_importer"])
    return src_area == imp_area


def make_single_use_issues(
    entries: list[dict],
    get_area,
    *,
    loc_range: tuple[int, int] = (50, 200),
    suppress_colocated: bool = True,
    skip_dir_names: set[str] | None = None,
    stderr_fn,
) -> list[Issue]:
    """Filter and normalize single-use entries into issues.

    Suppresses entries within the LOC range (they're appropriately-sized abstractions),
    entries co-located with their sole importer, and entries in skip_dir_names
    directories (e.g., commands/ -- CLI modules are single-use by design).
    """
    results = []
    colocated_suppressed = 0
    lo, hi = loc_range
    for e in entries:
        if lo <= e["loc"] <= hi:
            continue
        if _entry_in_skip_dir(e["file"], skip_dir_names):
            continue
        if _is_colocated(e, get_area, suppress_colocated):
            colocated_suppressed += 1
            continue
        results.append(
            make_issue(
                "single_use",
                e["file"],
                "",
                tier=3,
                confidence="medium",
                summary=f"Single-use ({e['loc']} LOC): only imported by {e['sole_importer']}",
                detail={"loc": e["loc"], "sole_importer": e["sole_importer"]},
            )
        )
    suppressed = len(entries) - len(results)
    coloc_note = f", {colocated_suppressed} co-located" if colocated_suppressed else ""
    stderr_fn(
        f"         single-use: {len(entries)} found, {suppressed} suppressed "
        f"({lo}-{hi} LOC{coloc_note})"
    )
    return results


def make_cycle_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Normalize import cycles into issues."""
    results = []
    for cy in entries:
        cycle_files = [rel_to_project(f) for f in cy["files"]]
        name = "::".join(cycle_files[:4])
        if len(cycle_files) > 4:
            name += f"::+{len(cycle_files) - 4}"
        tier = 3 if cy["length"] <= 3 else 4
        results.append(
            make_issue(
                "cycles",
                cy["files"][0],
                name,
                tier=tier,
                confidence="high",
                summary=f"Import cycle ({cy['length']} files): "
                + " -> ".join(cycle_files[:5])
                + (f" -> +{len(cycle_files) - 5}" if len(cycle_files) > 5 else ""),
                detail={"files": cycle_files, "length": cy["length"]},
            )
        )
    if entries:
        stderr_fn(f"         cycles: {len(entries)} import cycles")
    return results


def make_orphaned_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Normalize orphaned file entries into issues."""
    results = []
    for e in entries:
        results.append(
            make_issue(
                "orphaned",
                e["file"],
                "",
                tier=3,
                confidence="medium",
                summary=f"Orphaned file ({e['loc']} LOC): zero importers, not an entry point",
                detail={"loc": e["loc"]},
            )
        )
    if entries:
        stderr_fn(f"         orphaned: {len(entries)} files with zero importers")
    return results


SMELL_TIER_MAP = {
    Confidence.HIGH: Tier.QUICK_FIX,
    Confidence.MEDIUM: Tier.JUDGMENT,
    Confidence.LOW: Tier.JUDGMENT,
}


def make_smell_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Group smell entries by file and assign tiers from severity.

    Input: list of smell dicts from detect_smells, each with id/label/severity/matches.
    Output: issues grouped per (file, smell_id).
    """
    results = []
    for e in entries:
        by_file: dict[str, list] = defaultdict(list)
        for m in e["matches"]:
            by_file[m["file"]].append(m)
        for file, matches in by_file.items():
            severity = coerce_confidence(e["severity"])
            conf = Confidence.MEDIUM if severity is not Confidence.LOW else Confidence.LOW
            tier = SMELL_TIER_MAP.get(severity, 3)
            results.append(
                make_issue(
                    "smells",
                    file,
                    e["id"],
                    tier=tier,
                    confidence=conf,
                    summary=f"{len(matches)}x {e['label']}",
                    detail={
                        "smell_id": e["id"],
                        "severity": e["severity"],
                        "count": len(matches),
                        "lines": [m["line"] for m in matches[:10]],
                    },
                )
            )
    stderr_fn(f"         -> {len(results)} smell issues")
    return results


def make_passthrough_issues(
    entries: list[dict],
    name_key: str,
    total_key: str,
    stderr_fn,
) -> list[Issue]:
    """Normalize passthrough detection results into issues."""
    results = []
    for e in entries:
        label = e[name_key]
        results.append(
            make_issue(
                "props",
                e["file"],
                f"passthrough::{label}",
                tier=e["tier"],
                confidence=e["confidence"],
                summary=f"Passthrough: {label} "
                f"({e['passthrough']}/{e[total_key]} forwarded, {e['ratio']:.0%})",
                detail={k: v for k, v in e.items() if k != "file"},
            )
        )
    if entries:
        stderr_fn(f"         passthrough: {len(entries)} issues")
    return results


def make_facade_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Normalize re-export facade entries into issues."""
    results = []
    for e in entries:
        kind = e["kind"]
        if kind == "directory":
            summary = (
                f"Facade directory ({e['loc']} LOC, {e.get('file_count', '?')} files): "
                f"all modules are re-exports ({e['importers']} importers)"
            )
        else:
            from_str = ", ".join(e["imports_from"][:3])
            if len(e["imports_from"]) > 3:
                from_str += f", +{len(e['imports_from']) - 3}"
            summary = (
                f"Re-export facade ({e['loc']} LOC): "
                f"imports from {from_str} ({e['importers']} importers)"
            )
        results.append(
            make_issue(
                "facade",
                e["file"],
                "",
                tier=2,
                confidence="high" if e["importers"] == 0 else "medium",
                summary=summary,
                detail={
                    "loc": e["loc"],
                    "importers": e["importers"],
                    "imports_from": e["imports_from"],
                    "kind": kind,
                },
            )
        )
    if entries:
        stderr_fn(f"         facades: {len(entries)} re-export facade issues")
    return results


def make_satd_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Normalize SATD marker entries into issues (one finding per file)."""
    results = []
    for entry in entries:
        markers = entry.get("markers", {})
        detail = ", ".join(
            f"{marker} x{count}" for marker, count in sorted(markers.items())
        )
        results.append(
            make_issue(
                "satd",
                entry["file"],
                "",
                tier=4,
                confidence="high",
                summary=f"Self-admitted technical debt: {detail} ({entry['count']} total)",
                detail={
                    "markers": dict(markers),
                    "count": entry["count"],
                    "line": entry["line"],
                },
            )
        )
    if entries:
        stderr_fn(f"         satd: {len(entries)} files with TODO/FIXME/HACK/XXX markers")
    return results


def make_flat_dir_issues(entries: list[dict], stderr_fn) -> list[Issue]:
    """Normalize flat-directory entries into issues."""
    results = []
    for entry in entries:
        results.append(
            make_issue(
                "flat_dirs",
                entry["directory"],
                "",
                tier=3,
                confidence="medium",
                summary=format_flat_dir_summary(entry),
                detail={
                    "file_count": entry["file_count"],
                    "child_dir_count": int(entry.get("child_dir_count", 0)),
                    "combined_score": int(
                        entry.get("combined_score", entry.get("file_count", 0))
                    ),
                    "kind": entry.get("kind", "overload"),
                    "parent_sibling_count": int(entry.get("parent_sibling_count", 0)),
                    "wrapper_item_count": int(entry.get("wrapper_item_count", 0)),
                    "sparse_child_count": int(entry.get("sparse_child_count", 0)),
                    "sparse_child_ratio": float(entry.get("sparse_child_ratio", 0.0)),
                    "sparse_child_file_threshold": int(
                        entry.get("sparse_child_file_threshold", 0)
                    ),
                },
            )
        )
    if entries:
        stderr_fn(
            f"         flat dirs: {len(entries)} overloaded directories "
            "(files/subdirs/combined)"
        )
    return results
