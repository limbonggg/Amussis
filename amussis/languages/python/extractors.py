"""Python extraction: function bodies, class structure, param patterns."""

from __future__ import annotations

import ast
import hashlib
import logging
import re
from collections.abc import Iterable
from pathlib import Path

from amussis.base.discovery.source import find_py_files
from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.detectors.passthrough import (
    classify_params,
    classify_passthrough_tier,
)
from amussis.languages.python.extractors_classes import extract_py_classes
from amussis.languages.python.extractors_shared import (
    extract_py_params,
    find_block_end,
    read_file,
)
from amussis.languages.python._ast_cache import parse_python_ast

logger = logging.getLogger(__name__)

_PRINT_LOGGING_RE = re.compile(r"(?:print\s*\(|(?:logging|logger|log)\.\w+\s*\()")
_FN_DEF_RE = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\(")


def _find_signature_end(lines: list[str], start: int) -> int | None:
    """Find the line where a function signature closes."""
    for j in range(start, len(lines)):
        lt = lines[j]
        if ")" in lt and ":" in lt[lt.rindex(")") + 1 :]:
            return j
        if j > start and lt.strip().endswith(":"):
            return j
    return None


def extract_py_functions(filepath: str) -> list[FunctionInfo]:
    """Extract function bodies from a Python file using indentation-based boundaries."""
    content = read_file(filepath)
    if content is None:
        return []
    lines = content.splitlines()
    functions = []
    i = 0
    while i < len(lines):
        m = _FN_DEF_RE.match(lines[i])
        if not m:
            i += 1
            continue
        fn_indent = len(m.group(1))
        name = m.group(2)
        start_line = i
        j = _find_signature_end(lines, i)
        if j is None:
            i += 1
            continue

        sig_text = "\n".join(lines[start_line : j + 1])
        if "(" not in sig_text or ")" not in sig_text:
            i += 1
            continue
        open_paren = sig_text.index("(")
        close_paren = sig_text.rindex(")")
        param_str = sig_text[open_paren + 1 : close_paren]
        params = extract_py_params(param_str)

        block_end = find_block_end(lines, j + 1, fn_indent)
        end_line = block_end
        while end_line > j + 1 and not lines[end_line - 1].strip():
            end_line -= 1
        body = "\n".join(lines[start_line:end_line])
        normalized = normalize_py_body(body)
        if len(normalized.splitlines()) >= 3:
            functions.append(
                FunctionInfo(
                    name=name,
                    file=filepath,
                    line=start_line + 1,
                    end_line=end_line,
                    loc=end_line - start_line,
                    body=body,
                    normalized=normalized,
                    body_hash=hashlib.md5(
                        normalized.encode(),
                        usedforsecurity=False,
                    ).hexdigest(),
                    params=params,
                )
            )
        i = end_line
    return functions


def normalize_py_body(body: str) -> str:
    """Normalize a Python function body: strip docstrings, comments, print/logging."""
    lines = body.splitlines()
    normalized = []
    in_docstring = False
    docstring_quote = None
    for line in lines:
        stripped = line.strip()
        if in_docstring:
            if docstring_quote and docstring_quote in stripped:
                in_docstring = False
            continue
        if stripped.startswith('"""') or stripped.startswith("'''"):
            docstring_quote = stripped[:3]
            if stripped.count(docstring_quote) >= 2:
                continue
            in_docstring = True
            continue
        if not stripped or stripped.startswith("#"):
            continue
        cp = stripped.find("  #")
        if cp > 0:
            stripped = stripped[:cp].rstrip()
        if _PRINT_LOGGING_RE.match(stripped):
            continue
        if stripped:
            normalized.append(stripped)
    return "\n".join(normalized)


def py_passthrough_pattern(name: str) -> str:
    """Match same-name keyword arg: param=param in a function call."""
    escaped = re.escape(name)
    return rf"\b{escaped}\s*=\s*{escaped}\b"


def _function_param_names(node: ast.FunctionDef) -> list[str]:
    """Return the explicit parameter names that count toward wrapper forwarding."""

    arguments = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ]
    if node.args.vararg is not None:
        arguments.append(node.args.vararg)
    if node.args.kwarg is not None:
        arguments.append(node.args.kwarg)
    return [
        argument.arg for argument in arguments if argument.arg not in {"self", "cls"}
    ]


def _is_docstring_expr(statement: ast.stmt) -> bool:
    """Return whether a statement is a function docstring expression."""

    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _is_direct_parameter_value(value: ast.expr, parameter_names: set[str]) -> bool:
    """Return whether a call argument directly forwards one function parameter."""

    if isinstance(value, ast.Name):
        return value.id in parameter_names
    return (
        isinstance(value, ast.Starred)
        and isinstance(value.value, ast.Name)
        and value.value.id in parameter_names
    )


def _is_direct_call_target(target: ast.expr) -> bool:
    """Return whether a call target is a direct non-constructor name chain.

    A forwarding call to a lower-case function can be redundant, while a
    Capitalized target conventionally constructs a value.  Constructor
    factories are meaningful transformations, even when every field is
    supplied from a same-named parameter.
    """

    names: list[str] = []
    while isinstance(target, ast.Attribute):
        names.append(target.attr)
        target = target.value
    if not isinstance(target, ast.Name):
        return False
    names.append(target.id)
    return not any(name[:1].isupper() for name in names)


def _passthrough_return_statement(
    node: ast.FunctionDef,
    parameter_names: list[str],
) -> ast.Return | None:
    """Return the sole direct-forwarding return statement for a pure wrapper.

    Decorated entrypoints and multi-step functions can forward many arguments
    while still constructing requests, making decisions, or retaining state.
    They are not the redundant wrappers this detector is meant to surface.
    """

    if node.decorator_list:
        return None
    statements = list(node.body)
    if statements and _is_docstring_expr(statements[0]):
        statements = statements[1:]
    if len(statements) != 1 or not isinstance(statements[0], ast.Return):
        return None
    statement = statements[0]
    if not isinstance(statement.value, ast.Call):
        return None
    if not _is_direct_call_target(statement.value.func):
        return None

    values = [
        *statement.value.args,
        *(keyword.value for keyword in statement.value.keywords),
    ]
    if not values:
        return None
    parameter_name_set = set(parameter_names)
    if not all(
        _is_direct_parameter_value(value, parameter_name_set) for value in values
    ):
        return None
    return statement


def detect_passthrough_functions_result(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> tuple[list[dict], int]:
    """Detect pure Python wrappers where most params are same-name forwarded.

    Returns ``(entries, candidates)``.  ``candidates`` counts every top-level
    function with at least four parameters in ``denominator_files`` (the
    zone-scored subset) before the wrapper/decorator/tier gates, so the
    denominator is independent of findings.
    """
    entries = []
    candidates = 0
    files = list(source_files) if source_files is not None else find_py_files(path)
    denominator_set = (
        set(denominator_files) if denominator_files is not None else None
    )
    for filepath in files:
        content = read_file(filepath)
        if content is None:
            continue
        try:
            tree = parse_python_ast(content, filename=filepath)
        except SyntaxError as exc:
            logger.debug(
                "Skipping unparseable python file %s in passthrough detector: %s",
                filepath,
                exc,
            )
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            name = node.name
            params = _function_param_names(node)
            if len(params) < 4:
                continue
            if denominator_set is None or filepath in denominator_set:
                candidates += 1
            return_statement = _passthrough_return_statement(node, params)
            if return_statement is None:
                continue
            body = ast.get_source_segment(content, return_statement)
            if body is None:
                continue
            call = return_statement.value
            if not isinstance(call, ast.Call):
                continue

            has_kwargs_spread = any(keyword.arg is None for keyword in call.keywords)
            pt, direct = classify_params(
                params, body, py_passthrough_pattern, occurrences_per_match=2
            )

            if len(pt) < 4 and not has_kwargs_spread:
                continue
            ratio = len(pt) / len(params)
            classification = classify_passthrough_tier(
                len(pt), ratio, has_spread=has_kwargs_spread
            )
            if classification is None:
                continue
            tier, confidence = classification

            entries.append(
                {
                    "file": filepath,
                    "function": name,
                    "total_params": len(params),
                    "passthrough": len(pt),
                    "direct": len(direct),
                    "ratio": round(ratio, 2),
                    "line": node.lineno,
                    "tier": tier,
                    "confidence": confidence,
                    "passthrough_params": sorted(pt),
                    "direct_params": sorted(direct),
                    "has_kwargs_spread": has_kwargs_spread,
                }
            )

    return (
        sorted(entries, key=lambda e: (-e["passthrough"], -e["ratio"])),
        candidates,
    )


def detect_passthrough_functions(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> list[dict]:
    """Detect pure Python wrappers where most params are same-name forwarded."""
    entries, _ = detect_passthrough_functions_result(
        path, source_files=source_files, denominator_files=denominator_files
    )
    return entries


__all__ = [
    "detect_passthrough_functions",
    "detect_passthrough_functions_result",
    "extract_py_classes",
    "extract_py_functions",
    "extract_py_params",
    "normalize_py_body",
    "py_passthrough_pattern",
]
