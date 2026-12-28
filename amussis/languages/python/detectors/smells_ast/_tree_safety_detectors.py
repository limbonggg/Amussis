"""Safety/security oriented tree-level smell detectors."""

from __future__ import annotations

import ast
import re

from amussis.languages.python._ast_cache import walk_nodes
from amussis.languages.python._ast_literals import string_constant

from amussis.languages.python.detectors.smells_ast._helpers import _iter_nodes
from amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime import (
    _detect_import_time_boundary_mutations as _detect_import_time_boundary_mutations,
)
from amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime import (
    _detect_silent_except as _detect_silent_except,
)
from amussis.languages.python.detectors.smells_ast._tree_safety_detectors_runtime import (
    _detect_sys_exit_in_library as _detect_sys_exit_in_library,
)

__all__ = [
    "_detect_import_time_boundary_mutations",
    "_detect_naive_comment_strip",
    "_detect_regex_backtrack",
    "_detect_silent_except",
    "_detect_subprocess_no_timeout",
    "_detect_sys_exit_in_library",
    "_detect_unsafe_file_write",
]


def _subprocess_call_without_timeout(
    node: ast.Call, funcs: set[str]
) -> str | None:
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr in funcs
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
    ):
        return None
    if any(kw.arg == "timeout" for kw in node.keywords):
        return None
    return func.attr


def _detect_subprocess_no_timeout(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag synchronous subprocess helpers without timeout=."""
    subprocess_funcs = {"run", "call", "check_call", "check_output"}
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        attr = _subprocess_call_without_timeout(node, subprocess_funcs)
        if attr is not None:
            results.append(
                {
                    "file": filepath,
                    "line": node.lineno,
                    "content": f"subprocess.{attr}() without timeout",
                }
            )
    return results


_OPEN_WRITE_MODE_CHARS = frozenset("wx")


def _open_write_mode(call: ast.Call) -> str | None:
    """Return the write-mode string of an ``open()`` call, or None when reading/unknown."""
    mode_node: ast.expr | None = None
    if len(call.args) >= 2:
        mode_node = call.args[1]
    else:
        for keyword in call.keywords:
            if keyword.arg == "mode":
                mode_node = keyword.value
                break
    if not isinstance(mode_node, ast.Constant) or not isinstance(mode_node.value, str):
        return None
    mode = mode_node.value
    if any(char in _OPEN_WRITE_MODE_CHARS for char in mode):
        return mode
    return None


def _module_aliases(tree: ast.Module) -> set[str]:
    aliases: set[str] = set()
    for statement in tree.body:
        if not isinstance(statement, ast.Import):
            continue
        for alias in statement.names:
            aliases.add(alias.asname or alias.name.split(".", 1)[0])
    return aliases


def _is_atomic_call(func: ast.expr) -> bool:
    if not isinstance(func, ast.Attribute):
        return False
    if not isinstance(func.value, ast.Name):
        return False
    if func.attr in ("replace", "rename"):
        return func.value.id == "os"
    if func.attr == "move":
        return func.value.id == "shutil"
    return False


def _path_write_attr(func: ast.expr, module_aliases: set[str]) -> str | None:
    """Return the write method name when *func* writes through a path object."""
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr not in ("write_text", "write_bytes"):
        return None
    if isinstance(func.value, ast.Name) and func.value.id in module_aliases:
        return None
    return func.attr


def _write_call_label(call: ast.Call, module_aliases: set[str]) -> str | None:
    func = call.func
    attr = _path_write_attr(func, module_aliases)
    if attr is not None:
        return f".{attr}()"
    if isinstance(func, ast.Name) and func.id == "open":
        mode = _open_write_mode(call)
        if mode is not None:
            return f"open(..., {mode!r})"
    return None


def _append_write_findings(
    results: list[dict],
    filepath: str,
    func_name: str,
    write_calls: list[tuple[ast.Call, str]],
) -> None:
    for call, label in write_calls:
        results.append(
            {
                "file": filepath,
                "line": call.lineno,
                "content": f"{label} in {func_name}() without atomic write pattern",
            }
        )


def _detect_unsafe_file_write(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag Path.write_text/write_bytes and open(..., 'w') without atomic pattern.

    Looks for .write_text() or .write_bytes() calls that aren't preceded by
    a nearby os.replace() or os.rename() call in the same function.
    Also flags open(file, 'w') without evidence of temp+rename.
    """
    results: list[dict] = []
    aliases = _module_aliases(tree)
    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        has_atomic_pattern = False
        write_calls: list[tuple[ast.Call, str]] = []

        for child in walk_nodes(node):
            if not isinstance(child, ast.Call):
                continue
            if _is_atomic_call(child.func):
                has_atomic_pattern = True
            label = _write_call_label(child, aliases)
            if label is not None:
                write_calls.append((child, label))

        if not has_atomic_pattern:
            _append_write_findings(results, filepath, node.name, write_calls)
    return results


def _is_regex_call(func: ast.expr, re_funcs: set[str]) -> bool:
    if isinstance(func, ast.Attribute):
        return (
            func.attr in re_funcs
            and isinstance(func.value, ast.Name)
            and func.value.id == "re"
        )
    return isinstance(func, ast.Name) and func.id in re_funcs


def _regex_pattern_arg(node: ast.Call) -> str | None:
    if not node.args:
        return None
    pat_node = node.args[0]
    if not isinstance(pat_node, ast.Constant) or not isinstance(pat_node.value, str):
        return None
    return pat_node.value


def _is_backtracking_pattern(
    pattern: str, nested_quant: re.Pattern[str]
) -> bool:
    m_bt = nested_quant.search(pattern)
    if not m_bt:
        return False
    frag = m_bt.group(0)
    if re.search(r"\[\^[^\]]+\][+*]", frag):
        return False
    if re.search(r"\\.\w*[+*]", frag):
        return False
    return True


def _detect_regex_backtrack(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag regex patterns vulnerable to catastrophic backtracking (ReDoS).

    Detects nested quantifiers like (a+)+, (a*)*b, ([^)]*|.)*,
    and overlapping alternation inside quantifiers.
    """
    re_funcs = {
        "compile",
        "search",
        "match",
        "fullmatch",
        "findall",
        "finditer",
        "sub",
        "subn",
        "split",
    }
    nested_quant = re.compile(
        r"\([^)]*[+*][^)]*\)[+*]"
        r"|"
        r"\(\?:[^)]*[+*][^)]*\)[+*]"
    )

    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        if not _is_regex_call(node.func, re_funcs):
            continue
        pattern = _regex_pattern_arg(node)
        if pattern is None:
            continue
        if not _is_backtracking_pattern(pattern, nested_quant):
            continue
        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"pattern: {pattern[:80]}",
            }
        )
    return results


def _is_re_sub_call(func: ast.expr) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "sub"
        and isinstance(func.value, ast.Name)
        and func.value.id == "re"
    )


def _comment_strip_pattern(
    node: ast.Call, comment_patterns: tuple[str, ...]
) -> str | None:
    if len(node.args) < 2:
        return None
    pattern = string_constant(node.args[0])
    if pattern is None:
        return None
    if not any(sig in pattern for sig in comment_patterns):
        return None
    replacement = string_constant(node.args[1])
    if replacement is None or replacement.strip() != "":
        return None
    return pattern


def _detect_naive_comment_strip(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag re.sub() calls that strip comments without string awareness.

    Detects patterns like re.sub(r"//[^\\n]*", "") or re.sub(r"/\\*.*?\\*/", "")
    which corrupt URLs and other legitimate // or /* sequences inside strings.
    """
    comment_patterns = (
        r"//",
        r"/\*",
        r"#[^\n]",
    )

    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        if not _is_re_sub_call(node.func):
            continue
        pattern = _comment_strip_pattern(node, comment_patterns)
        if pattern is None:
            continue
        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f're.sub(r"{pattern[:60]}", "") — not string-aware',
            }
        )
    return results
