"""Helper routines used by DictKeyVisitor."""

from __future__ import annotations

import ast
from typing import Any, NamedTuple

from amussis.languages.python.detectors.dict_keys import (
    _BULK_READ_METHODS,
    _CONFIG_NAMES,
    TrackedDict,
    _get_name,
    _get_str_key,
    _is_singular_plural,
    _levenshtein,
)


_SUBSCRIPT_OR_ATTRIBUTE_NODES: tuple[type[ast.AST], ...] = (
    ast.Subscript,
    ast.Attribute,
)


def _nested_expressions(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.Tuple):
        return list(node.elts)
    if isinstance(node, (ast.List, ast.Set)):
        return list(node.elts)
    if isinstance(node, ast.Dict):
        return [key for key in node.keys if key is not None] + list(node.values)
    return []


def mark_returned_or_passed(visitor, node: ast.expr) -> None:
    """Mark a tracked dict expression as escaped via return/call boundary."""
    children = _nested_expressions(node)
    if children:
        for child in children:
            mark_returned_or_passed(visitor, child)
        return
    name = _get_name(node)
    if not name:
        return
    tracked = visitor._get_tracked(name)
    if tracked:
        tracked.returned_or_passed = True


def mark_assignment_escape(visitor, targets: list[ast.expr], value: ast.expr) -> None:
    """Mark tracked dict as escaped when assigned into container/attribute slots."""
    name = _get_name(value)
    if not name:
        return
    tracked = visitor._get_tracked(name)
    if tracked is None:
        return
    for target in targets:
        if isinstance(target, _SUBSCRIPT_OR_ATTRIBUTE_NODES):
            tracked.returned_or_passed = True
            return


def _extend_provenance(
    visitor, value: ast.expr, known_keys: list[str]
) -> bool:
    """Merge *value*'s provenance into *known_keys*; return whether it is open."""
    provenance = dict_source_provenance(visitor, value)
    if provenance is None:
        return True
    source_keys, source_is_open = provenance
    known_keys.extend(source_keys)
    return source_is_open


def _dict_literal_provenance(
    visitor, value: ast.Dict
) -> tuple[list[str], bool]:
    known_keys: list[str] = []
    keyset_is_open = False
    for key_node, value_node in zip(value.keys, value.values, strict=True):
        if key_node is None:
            keyset_is_open = (
                _extend_provenance(visitor, value_node, known_keys) or keyset_is_open
            )
            continue
        key = _get_str_key(key_node)
        if key is None:
            keyset_is_open = True
        else:
            known_keys.append(key)
    return known_keys, keyset_is_open


def _dict_call_provenance(
    visitor, value: ast.Call
) -> tuple[list[str], bool]:
    known_keys: list[str] = []
    keyset_is_open = False
    for argument in value.args:
        keyset_is_open = (
            _extend_provenance(visitor, argument, known_keys) or keyset_is_open
        )
    for keyword in value.keywords:
        if keyword.arg is not None:
            known_keys.append(keyword.arg)
            continue
        keyset_is_open = (
            _extend_provenance(visitor, keyword.value, known_keys) or keyset_is_open
        )
    return known_keys, keyset_is_open


def _copy_call_provenance(
    visitor, value: ast.Call
) -> tuple[list[str], bool] | None:
    if not (
        isinstance(value.func, ast.Attribute)
        and value.func.attr == "copy"
        and not value.args
        and not value.keywords
    ):
        return None
    source_name = _get_name(value.func.value)
    if not source_name:
        return None
    tracked = visitor._get_tracked(source_name)
    if tracked is None:
        return None
    return list(tracked.writes), tracked.keyset_is_open


def dict_source_provenance(
    visitor,
    value: ast.expr,
) -> tuple[list[str], bool] | None:
    """Return known keys and whether a dict expression may contain other keys."""

    source_name = _get_name(value)
    if source_name:
        tracked = visitor._get_tracked(source_name)
        if tracked is None:
            return None
        return list(tracked.writes), tracked.keyset_is_open

    if isinstance(value, ast.Dict):
        return _dict_literal_provenance(visitor, value)

    if not isinstance(value, ast.Call):
        return None

    if isinstance(value.func, ast.Name) and value.func.id == "dict":
        return _dict_call_provenance(visitor, value)

    return _copy_call_provenance(visitor, value)


def _record_provenance_writes(
    tracked: TrackedDict,
    provenance: tuple[list[str], bool] | None,
    lineno: int,
) -> None:
    """Copy source-key writes into *tracked*; mark the keyset open on unknown."""
    if provenance is None:
        tracked.keyset_is_open = True
        return
    source_keys, source_is_open = provenance
    for key in source_keys:
        tracked.writes[key].append(lineno)
    tracked.keyset_is_open |= source_is_open


def _track_read_key_call(
    tracked: TrackedDict, node: ast.Call, *, record_write: bool = False
) -> None:
    """Record a read (and optionally a write) for a string-key method call."""
    if not node.args:
        return
    key = _get_str_key(node.args[0])
    if not key:
        tracked.has_dynamic_key = True
        if record_write:
            tracked.keyset_is_open = True
        return
    tracked.reads[key].append(node.lineno)
    if record_write:
        tracked.writes[key].append(node.lineno)


def _track_update_call(visitor, tracked: TrackedDict, node: ast.Call) -> None:
    """Record writes from ``d.update(...)`` positional and keyword arguments."""
    if node.args:
        _record_provenance_writes(
            tracked, dict_source_provenance(visitor, node.args[0]), node.lineno
        )
    for kw in node.keywords:
        if kw.arg:
            tracked.writes[kw.arg].append(node.lineno)
        else:
            _record_provenance_writes(
                tracked, dict_source_provenance(visitor, kw.value), node.lineno
            )


def _track_method_call(
    visitor, tracked: TrackedDict, method: str, node: ast.Call
) -> None:
    if method in ("get", "pop", "__getitem__", "__contains__"):
        _track_read_key_call(tracked, node)
    elif method == "setdefault":
        _track_read_key_call(tracked, node, record_write=True)
    elif method == "update":
        _track_update_call(visitor, tracked, node)
    elif method in _BULK_READ_METHODS:
        tracked.bulk_read = True


def _track_attribute_call(visitor, node: ast.Call) -> None:
    if not isinstance(node.func, ast.Attribute):
        return
    name = _get_name(node.func.value)
    if name:
        tracked = visitor._get_tracked(name)
        if tracked:
            _track_method_call(visitor, tracked, node.func.attr, node)


def _mark_star_unpack(visitor, value: ast.expr) -> None:
    name = _get_name(value)
    if not name:
        return
    tracked = visitor._get_tracked(name)
    if tracked:
        tracked.has_star_unpack = True


def _mark_keyword_escapes(visitor, keywords: list[ast.keyword]) -> None:
    for kw in keywords:
        if kw.arg is None:
            _mark_star_unpack(visitor, kw.value)
        else:
            mark_returned_or_passed(visitor, kw.value)


def record_call_interactions(visitor, node: ast.Call) -> None:
    """Update tracked dict read/write metadata from a call expression."""
    _track_attribute_call(visitor, node)
    for arg in node.args:
        mark_returned_or_passed(visitor, arg)
    _mark_keyword_escapes(visitor, node.keywords)


def _is_config_name(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(config) or lowered == config for config in _CONFIG_NAMES)


def _should_suppress_dead(
    tracked: TrackedDict, func_name: str, *, is_class: bool
) -> bool:
    if tracked.returned_or_passed or tracked.has_dynamic_key:
        return True
    if tracked.has_star_unpack or tracked.bulk_read:
        return True
    if _is_config_name(tracked.name):
        return True
    if not is_class and func_name in ("__init__", "setUp", "setup"):
        return True
    return sum(len(lines) for lines in tracked.writes.values()) < 3


class _IssueContext(NamedTuple):
    """Shared analysis context for building dict-key issue payloads."""

    visitor: Any
    tracked: TrackedDict
    func_name: str


def _dead_write_issue(ctx: _IssueContext, key: str) -> dict:
    line = ctx.tracked.writes[key][0]
    return {
        "file": ctx.visitor.filepath,
        "kind": "dead_write",
        "variable": ctx.tracked.name,
        "key": key,
        "line": line,
        "func": ctx.func_name,
        "tier": 3,
        "confidence": "medium",
        "summary": (
            f'Dict key "{key}" written to `{ctx.tracked.name}` '
            f"at line {line} but never read"
        ),
        "detail": f"in {ctx.func_name}()",
    }


def _phantom_read_issue(ctx: _IssueContext, key: str) -> dict:
    line = ctx.tracked.reads[key][0]
    return {
        "file": ctx.visitor.filepath,
        "kind": "phantom_read",
        "variable": ctx.tracked.name,
        "key": key,
        "line": line,
        "func": ctx.func_name,
        "tier": 2,
        "confidence": "high",
        "summary": (
            f'Dict key "{key}" read at line {line} '
            f"but never written to `{ctx.tracked.name}`"
        ),
        "detail": (
            f"Created at line {ctx.tracked.created_line} in "
            f"{ctx.func_name}() — will raise KeyError or "
            f"return None via .get()"
        ),
    }


def _near_miss_issue(
    ctx: _IssueContext,
    dead_key: str,
    phantom_key: str,
    distance: int,
) -> dict:
    write_line = ctx.tracked.writes[dead_key][0]
    read_line = ctx.tracked.reads[phantom_key][0]
    return {
        "file": ctx.visitor.filepath,
        "kind": "near_miss",
        "variable": ctx.tracked.name,
        "key": f"{dead_key}~{phantom_key}",
        "line": write_line,
        "func": ctx.func_name,
        "tier": 2,
        "confidence": "high",
        "summary": (
            f'Possible key typo: "{dead_key}" vs "{phantom_key}" '
            f"on dict `{ctx.tracked.name}` in {ctx.func_name}()"
        ),
        "detail": (
            f'Written: "{dead_key}" at line {write_line}, '
            f'Read: "{phantom_key}" at line {read_line} '
            f"— edit distance {distance}"
        ),
    }


def _overwritten_key_issue(
    ctx: _IssueContext,
    key: str,
    first: int,
    second: int,
) -> dict:
    return {
        "file": ctx.visitor.filepath,
        "kind": "overwritten_key",
        "variable": ctx.tracked.name,
        "key": key,
        "line": second,
        "func": ctx.func_name,
        "tier": 3,
        "confidence": "medium",
        "summary": (
            f'Dict key "{key}" overwritten on `{ctx.tracked.name}` '
            f"at line {second} (previously set at line {first}, "
            "never read between)"
        ),
        "detail": f"in {ctx.func_name}()",
    }


def _append_dead_write_issues(
    issues: list[dict],
    ctx: _IssueContext,
    dead_keys: set[str],
) -> None:
    for key in sorted(dead_keys):
        issues.append(_dead_write_issue(ctx, key))


def _append_phantom_read_issues(
    issues: list[dict],
    ctx: _IssueContext,
    phantom_keys: set[str],
) -> None:
    for key in sorted(phantom_keys):
        issues.append(_phantom_read_issue(ctx, key))


def _append_near_miss_issues(
    issues: list[dict],
    ctx: _IssueContext,
    dead_keys: set[str],
    phantom_keys: set[str],
) -> None:
    for dead_key in sorted(dead_keys):
        for phantom_key in sorted(phantom_keys):
            distance = _levenshtein(dead_key, phantom_key)
            is_plural_miss = _is_singular_plural(dead_key, phantom_key)
            if distance <= 2 or is_plural_miss:
                issues.append(_near_miss_issue(ctx, dead_key, phantom_key, distance))


def _append_overwritten_key_issues(
    issues: list[dict],
    ctx: _IssueContext,
) -> None:
    for key, write_lines in ctx.tracked.writes.items():
        if len(write_lines) < 2:
            continue
        read_lines = ctx.tracked.reads.get(key, [])
        for idx in range(len(write_lines) - 1):
            first, second = write_lines[idx], write_lines[idx + 1]
            has_read_between = any(first < read <= second for read in read_lines)
            if not has_read_between:
                issues.append(_overwritten_key_issue(ctx, key, first, second))


def _analyze_tracked(
    issues: list[dict],
    visitor,
    tracked: TrackedDict,
    func_name: str,
    *,
    is_class: bool,
) -> None:
    if not tracked.locally_created:
        return
    ctx = _IssueContext(visitor, tracked, func_name)
    suppress_dead = _should_suppress_dead(tracked, func_name, is_class=is_class)
    written_keys = set(tracked.writes.keys())
    read_keys = set(tracked.reads.keys())
    dead_keys = written_keys - read_keys
    if not suppress_dead:
        _append_dead_write_issues(issues, ctx, dead_keys)
    phantom_keys = set() if tracked.keyset_is_open else read_keys - written_keys
    _append_phantom_read_issues(issues, ctx, phantom_keys)
    _append_near_miss_issues(issues, ctx, dead_keys, phantom_keys)
    _append_overwritten_key_issues(issues, ctx)


def analyze_scope_issues(
    visitor,
    scope: dict[str, TrackedDict],
    func_name: str,
    *,
    is_class: bool = False,
) -> list[dict]:
    """Analyze a completed scope and return dict-key issues."""
    issues: list[dict] = []
    seen_tracked: set[int] = set()
    for tracked in scope.values():
        tracked_identity = id(tracked)
        if tracked_identity in seen_tracked:
            continue
        seen_tracked.add(tracked_identity)
        _analyze_tracked(
            issues, visitor, tracked, func_name, is_class=is_class
        )
    return issues
