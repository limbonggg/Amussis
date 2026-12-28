"""Python extraction: function bodies, class structure, param patterns."""

from __future__ import annotations

import ast
import hashlib
import logging
import re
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


def _parse_function_header(
    lines: list[str], start: int
) -> tuple[str, int, int, list[str]] | None:
    """Return ``(name, indent, signature_end, params)`` for a def line."""
    match = _FN_DEF_RE.match(lines[start])
    if not match:
        return None
    signature_end = _find_signature_end(lines, start)
    if signature_end is None:
        return None
    sig_text = "\n".join(lines[start : signature_end + 1])
    if "(" not in sig_text or ")" not in sig_text:
        return None
    open_paren = sig_text.index("(")
    close_paren = sig_text.rindex(")")
    params = extract_py_params(sig_text[open_paren + 1 : close_paren])
    return match.group(2), len(match.group(1)), signature_end, params


def _function_end_line(lines: list[str], signature_end: int, fn_indent: int) -> int:
    end_line = find_block_end(lines, signature_end + 1, fn_indent)
    while end_line > signature_end + 1 and not lines[end_line - 1].strip():
        end_line -= 1
    return end_line


def extract_py_functions(filepath: str) -> list[FunctionInfo]:
    """Extract function bodies from a Python file using indentation-based boundaries."""
    content = read_file(filepath)
    if content is None:
        return []
    lines = content.splitlines()
    functions = []
    i = 0
    while i < len(lines):
        header = _parse_function_header(lines, i)
        if header is None:
            i += 1
            continue
        name, fn_indent, signature_end, params = header
        start_line = i
        end_line = _function_end_line(lines, signature_end, fn_indent)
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


def _strip_docstrings(lines: list[str]) -> list[str]:
    result: list[str] = []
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
            in_docstring = stripped.count(docstring_quote) < 2
            continue
        result.append(line)
    return result


def _clean_body_line(line: str) -> str:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return ""
    comment_at = stripped.find("  #")
    if comment_at > 0:
        stripped = stripped[:comment_at].rstrip()
    if _PRINT_LOGGING_RE.match(stripped):
        return ""
    return stripped


def normalize_py_body(body: str) -> str:
    """Normalize a Python function body: strip docstrings, comments, print/logging."""
    lines = _strip_docstrings(body.splitlines())
    normalized = [_clean_body_line(line) for line in lines]
    return "\n".join(line for line in normalized if line)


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


def _sole_summary_statement(node: ast.FunctionDef) -> ast.stmt | None:
    statements = list(node.body)
    if statements and _is_docstring_expr(statements[0]):
        statements = statements[1:]
    if len(statements) != 1:
        return None
    return statements[0]


def _is_forwarding_call(call: ast.Call, parameter_names: set[str]) -> bool:
    if not _is_direct_call_target(call.func):
        return False
    values = [*call.args, *(keyword.value for keyword in call.keywords)]
    if not values:
        return False
    return all(
        _is_direct_parameter_value(value, parameter_names) for value in values
    )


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
    statement = _sole_summary_statement(node)
    if not isinstance(statement, ast.Return):
        return None
    if not isinstance(statement.value, ast.Call):
        return None
    if not _is_forwarding_call(statement.value, set(parameter_names)):
        return None
    return statement


def _passthrough_call_source(
    node: ast.FunctionDef,
    params: list[str],
    content: str,
) -> tuple[ast.Call, str] | None:
    return_statement = _passthrough_return_statement(node, params)
    if return_statement is None:
        return None
    body = ast.get_source_segment(content, return_statement)
    if body is None:
        return None
    call = return_statement.value
    if not isinstance(call, ast.Call):
        return None
    return call, body


def _classify_passthrough_call(
    params: list[str],
    body: str,
    call: ast.Call,
) -> tuple[list[str], list[str], float, str, float, bool] | None:
    has_kwargs_spread = any(keyword.arg is None for keyword in call.keywords)
    pt, direct = classify_params(
        params, body, py_passthrough_pattern, occurrences_per_match=2
    )
    if len(pt) < 4 and not has_kwargs_spread:
        return None
    ratio = len(pt) / len(params)
    classification = classify_passthrough_tier(
        len(pt), ratio, has_spread=has_kwargs_spread
    )
    if classification is None:
        return None
    tier, confidence = classification
    return pt, direct, ratio, tier, confidence, has_kwargs_spread


def _passthrough_entry_for_node(
    node: ast.FunctionDef,
    content: str,
    filepath: str,
) -> dict | None:
    params = _function_param_names(node)
    if len(params) < 4:
        return None
    call_source = _passthrough_call_source(node, params, content)
    if call_source is None:
        return None
    call, body = call_source
    classified = _classify_passthrough_call(params, body, call)
    if classified is None:
        return None
    pt, direct, ratio, tier, confidence, has_kwargs_spread = classified
    return {
        "file": filepath,
        "function": node.name,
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


def detect_passthrough_functions(path: Path) -> list[dict]:
    """Detect pure Python wrappers where most params are same-name forwarded."""
    entries = []
    for filepath in find_py_files(path):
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
            entry = _passthrough_entry_for_node(node, content, filepath)
            if entry is not None:
                entries.append(entry)

    return sorted(entries, key=lambda e: (-e["passthrough"], -e["ratio"]))


__all__ = [
    "detect_passthrough_functions",
    "extract_py_classes",
    "extract_py_functions",
    "extract_py_params",
    "normalize_py_body",
    "py_passthrough_pattern",
]
