"""Signature variance detection — same function name, different signatures across modules."""

from __future__ import annotations

import re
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


_PARAM_MODIFIERS = frozenset({
    "const", "final", "in", "mut", "out", "params", "ref", "required", "var",
})


def _normalize_type_text(text: str) -> str:
    collapsed = " ".join(text.split())
    return re.sub(r"\s*([,\[\]()<>|&])\s*", r"\1", collapsed)


def _find_top_level(text: str, target: str) -> int:
    depth = 0
    for index, char in enumerate(text):
        if char in "([{<":
            depth += 1
            continue
        if char in ")]}>":
            depth = max(0, depth - 1)
            continue
        if char != target or depth != 0:
            continue
        if target == ":" and (
            (index > 0 and text[index - 1] == ":")
            or (index + 1 < len(text) and text[index + 1] == ":")
        ):
            continue
        if target == "=" and (
            (index > 0 and text[index - 1] in "=!<>")
            or (index + 1 < len(text) and text[index + 1] in "=>")
        ):
            continue
        return index
    return -1


def _normalize_param_shape(
    token: str,
) -> tuple[str, str | None, str | None, bool] | None:
    """Return one parameter's semantic shape, dropping its arbitrary name.

    Language extractors currently emit bare names, so for those inputs the
    shape reduces to arity after receiver filtering. Raw tokens carrying
    annotations/defaults/varargs retain type, default, optional, and
    keyword-only distinctions.
    """
    text = token.strip()
    if not text:
        return None
    if text in {"*", "**", "/"}:
        marker = {"*": "kwonly_sep", "**": "kwargs_sep", "/": "posonly_sep"}[text]
        return (marker, None, None, False)
    kind = "positional"
    if text.startswith("**"):
        kind = "kwargs"
        text = text[2:].strip()
    elif text.startswith("*"):
        kind = "vararg"
        text = text[1:].strip()
    elif text.startswith("..."):
        kind = "vararg"
        text = text[3:].strip()
    default: str | None = None
    equals_at = _find_top_level(text, "=")
    if equals_at != -1:
        default = " ".join(text[equals_at + 1 :].split())
        text = text[:equals_at].strip()
    colon_at = _find_top_level(text, ":")
    optional = False
    type_text: str | None
    if colon_at != -1:
        left = text[:colon_at].strip()
        type_text = _normalize_type_text(text[colon_at + 1 :]) or None
    else:
        left = text.strip()
        type_text = None
    parts = [part for part in left.split() if part not in _PARAM_MODIFIERS]
    name = parts[-1] if parts else ""
    if name.endswith("?"):
        optional = True
        name = name[:-1]
    if name in {"self", "cls"}:
        return None
    if type_text is None and len(parts) > 1:
        type_text = _normalize_type_text(" ".join(parts[:-1]))
    return (kind, type_text, default, optional)


def detect_signature_variance(
    functions: list[FunctionInfo],
    min_occurrences: int = 3,
) -> tuple[list[_SignatureEntry], int]:
    """Find function names appearing 3+ times across files with different signatures.

    Parameter variance compares normalized shapes (types, defaults, optional,
    varargs, keyword-only markers), not arbitrary parameter names. Extractors
    currently store bare parameter names in ``FunctionInfo.params``; for those
    inputs shape variance is filtered arity, while rich tokens retain their
    annotations. Raw ``params`` stay in each variant for detail.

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
        normalized_name = fn.name.lstrip("_")
        is_phase_pattern = normalized_name.startswith("phase_")
        if fn.name.startswith("_") and not fn.name.startswith("__") and not is_phase_pattern:
            continue
        if fn.name in _ALLOWLIST:
            continue
        if fn.name.startswith("test_"):
            continue
        for key in _signature_group_keys(fn.name):
            by_group[key].append(fn)

    entries: list[_SignatureEntry] = []
    for (group_type, group_name), fns in by_group.items():
        distinct_files = {f.file for f in fns}
        if len(distinct_files) < min_occurrences:
            continue

        variants: list[_SignatureVariant] = []
        param_signatures: set[
            tuple[tuple[str, str | None, str | None, bool], ...]
        ] = set()
        for fn in fns:
            params = [p for p in fn.params if p not in ("self", "cls")]
            shape: list[tuple[str, str | None, str | None, bool]] = []
            kwonly_mode = False
            for param in params:
                component = _normalize_param_shape(param)
                if component is None:
                    continue
                if component[0] == "kwonly_sep":
                    kwonly_mode = True
                elif component[0] == "vararg":
                    kwonly_mode = True
                elif component[0] == "positional" and kwonly_mode:
                    component = ("kwonly", component[1], component[2], component[3])
                shape.append(component)
            param_signatures.add(tuple(shape))
            variants.append(
                {
                    "file": fn.file,
                    "line": fn.line,
                    "params": params,
                    "param_count": len(params),
                    "return_annotation": fn.return_annotation,
                }
            )

        return_signatures: set[str] = set()
        for v in variants:
            annotation = v.get("return_annotation")
            if not annotation:
                continue
            normalized_annotation = _normalize_type_text(str(annotation))
            if normalized_annotation:
                return_signatures.add(normalized_annotation)
        has_param_variance = len(param_signatures) >= 2
        has_return_variance = len(return_signatures) >= 2

        if not has_param_variance and not has_return_variance:
            continue

        entries.append(
            {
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
        )

    entries.sort(
        key=lambda e: (
            -max(e["signature_count"], e["return_signature_count"]),
            -e["occurrences"],
            e["name"],
        )
    )
    return entries, len(functions)
