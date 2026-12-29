"""Signature variance detection — same function name, different signatures across modules."""

from __future__ import annotations

from collections import defaultdict
from typing import TypedDict

from amussis.engine.detectors.base import FunctionInfo

_ALLOWLIST = {
    "__init__",
    "__repr__",
    "__str__",
    "__eq__",
    "__hash__",
    "__lt__",
    "__le__",
    "__gt__",
    "__ge__",
    "__len__",
    "__iter__",
    "__next__",
    "__enter__",
    "__exit__",
    "__call__",
    "__getattr__",
    "__setattr__",
    "__getitem__",
    "__setitem__",
    "__delitem__",
    "__contains__",
    "main",
    "setup",
    "teardown",
    "configure",
    "run",
    "handle",
    "setUp",
    "tearDown",
    "setUpClass",
    "tearDownClass",
    "get",
    "post",
    "put",
    "delete",
    "patch",
    "__construct",
    "__destruct",
    "__get",
    "__set",
    "__isset",
    "__unset",
    "__toString",
    "__invoke",
    "__clone",
    "__debugInfo",
    "__serialize",
    "__unserialize",
    "boot",
    "register",
    "render",
    "toArray",
    "rules",
    "authorize",
}


class _SignatureVariant(TypedDict):
    """One function's signature inside a variance group."""

    file: str
    line: int
    params: list[str]
    param_count: int
    return_annotation: str | None


class _SignatureEntry(TypedDict):
    """One reported name group whose signatures differ."""

    name: str
    group_type: str
    occurrences: int
    files: list[str]
    file_count: int
    variants: list[_SignatureVariant]
    signature_count: int
    return_signature_count: int
    has_param_variance: bool
    has_return_variance: bool


def _signature_group_keys(name: str) -> list[tuple[str, str]]:
    """Return grouping keys: exact name and selected naming-pattern buckets."""
    keys = [("name", name)]
    normalized = name.lstrip("_")
    if normalized.startswith("phase_") and len(normalized) > len("phase_"):
        keys.append(("pattern", "phase_*"))
    return keys


def _is_variance_candidate(fn: FunctionInfo) -> bool:
    if fn.name in _ALLOWLIST or fn.name.startswith("test_"):
        return False
    if not fn.name.startswith("_"):
        return True
    if fn.name.startswith("__"):
        return True
    return fn.name.lstrip("_").startswith("phase_")


def _variant_for(fn: FunctionInfo) -> _SignatureVariant:
    params = [p for p in fn.params if p not in ("self", "cls")]
    return {
        "file": fn.file,
        "line": fn.line,
        "params": params,
        "param_count": len(params),
        "return_annotation": fn.return_annotation,
    }


def _build_variance_entry(
    group_type: str,
    group_name: str,
    fns: list[FunctionInfo],
    min_occurrences: int,
) -> _SignatureEntry | None:
    distinct_files = {f.file for f in fns}
    if len(distinct_files) < min_occurrences:
        return None

    variants = [_variant_for(fn) for fn in fns]
    param_signatures = {tuple(v["params"]) for v in variants}
    return_signatures = {
        str(v["return_annotation"]).strip()
        for v in variants
        if v.get("return_annotation")
    }
    has_param_variance = len(param_signatures) >= 2
    has_return_variance = len(return_signatures) >= 2
    if not has_param_variance and not has_return_variance:
        return None

    return {
        "name": group_name,
        "group_type": group_type,
        "occurrences": len(fns),
        "files": sorted(distinct_files),
        "file_count": len(distinct_files),
        "variants": variants,
        "signature_count": len(param_signatures),
        "return_signature_count": len(return_signatures),
        "has_param_variance": has_param_variance,
        "has_return_variance": has_return_variance,
    }


def detect_signature_variance(
    functions: list[FunctionInfo],
    min_occurrences: int = 3,
) -> tuple[list[_SignatureEntry], int]:
    """Find function names appearing 3+ times across files with different signatures.

    Returns (entries, total_functions_checked).

    Each entry represents a function name group where signatures differ:
    {
        "name": str,           # function name
        "occurrences": int,    # how many definitions
        "files": list[str],    # distinct files
        "variants": list[dict] # [{file, line, params, param_count}]
    }
    """
    by_group: dict[tuple[str, str], list[FunctionInfo]] = defaultdict(list)
    for fn in functions:
        if not _is_variance_candidate(fn):
            continue
        for key in _signature_group_keys(fn.name):
            by_group[key].append(fn)

    entries: list[_SignatureEntry] = []
    for (group_type, group_name), fns in by_group.items():
        entry = _build_variance_entry(group_type, group_name, fns, min_occurrences)
        if entry is not None:
            entries.append(entry)

    entries.sort(
        key=lambda e: (
            -max(e["signature_count"], e["return_signature_count"]),
            -e["occurrences"],
            e["name"],
        )
    )
    return entries, len(functions)
