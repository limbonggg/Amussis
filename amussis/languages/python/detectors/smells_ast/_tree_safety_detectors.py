"""Safety/security oriented tree-level smell detectors."""

from __future__ import annotations

import ast
import re

from amussis.languages.python._ast_cache import walk_nodes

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


def _detect_subprocess_no_timeout(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag synchronous subprocess helpers without timeout=."""
    _SUBPROCESS_FUNCS = {"run", "call", "check_call", "check_output"}
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _SUBPROCESS_FUNCS:
            if isinstance(func.value, ast.Name) and func.value.id == "subprocess":
                has_timeout = any(kw.arg == "timeout" for kw in node.keywords)
                if not has_timeout:
                    results.append(
                        {
                            "file": filepath,
                            "line": node.lineno,
                            "content": f"subprocess.{func.attr}() without timeout",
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
    module_aliases = {
        alias.asname or alias.name.split(".", 1)[0]
        for statement in tree.body
        if isinstance(statement, ast.Import)
        for alias in statement.names
    }
    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        has_atomic_pattern = False
        write_calls: list[tuple[ast.Call, str]] = []

        for child in walk_nodes(node):
            if not isinstance(child, ast.Call):
                continue
            func = child.func

            if isinstance(func, ast.Attribute) and func.attr in ("replace", "rename"):
                if isinstance(func.value, ast.Name) and func.value.id == "os":
                    has_atomic_pattern = True

            if isinstance(func, ast.Attribute) and func.attr == "move":
                if isinstance(func.value, ast.Name) and func.value.id == "shutil":
                    has_atomic_pattern = True

            if isinstance(func, ast.Attribute) and func.attr in (
                "write_text",
                "write_bytes",
            ):
                if isinstance(func.value, ast.Name) and func.value.id in module_aliases:
                    continue
                write_calls.append((child, f".{func.attr}()"))

            if isinstance(func, ast.Name) and func.id == "open":
                mode = _open_write_mode(child)
                if mode is not None:
                    write_calls.append((child, f"open(..., {mode!r})"))

        if not has_atomic_pattern:
            for call, label in write_calls:
                results.append(
                    {
                        "file": filepath,
                        "line": call.lineno,
                        "content": f"{label} in {node.name}() without atomic write pattern",
                    }
                )
    return results


def _detect_regex_backtrack(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag regex patterns vulnerable to catastrophic backtracking (ReDoS).

    Detects nested quantifiers like (a+)+, (a*)*b, ([^)]*|.)*,
    and overlapping alternation inside quantifiers.
    """
    _RE_FUNCS = {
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
    _NESTED_QUANT = re.compile(
        r"\([^)]*[+*][^)]*\)[+*]"
        r"|"
        r"\(\?:[^)]*[+*][^)]*\)[+*]"
    )

    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _RE_FUNCS:
            if isinstance(func.value, ast.Name) and func.value.id == "re":
                pass
            else:
                continue
        elif isinstance(func, ast.Name) and func.id in _RE_FUNCS:
            pass
        else:
            continue

        if not node.args:
            continue
        pat_node = node.args[0]
        if not isinstance(pat_node, ast.Constant) or not isinstance(
            pat_node.value, str
        ):
            continue
        pattern = pat_node.value

        m_bt = _NESTED_QUANT.search(pattern)
        if not m_bt:
            continue

        frag = m_bt.group(0)

        if re.search(r"\[\^[^\]]+\][+*]", frag):
            continue

        if re.search(r"\\.\w*[+*]", frag):
            continue

        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"pattern: {pattern[:80]}",
            }
        )
    return results


def _detect_naive_comment_strip(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag re.sub() calls that strip comments without string awareness.

    Detects patterns like re.sub(r"//[^\\n]*", "") or re.sub(r"/\\*.*?\\*/", "")
    which corrupt URLs and other legitimate // or /* sequences inside strings.
    """
    _COMMENT_PATTERNS = (
        r"//",
        r"/\*",
        r"#[^\n]",
    )

    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "sub"
            and isinstance(func.value, ast.Name)
            and func.value.id == "re"
        ):
            continue

        if len(node.args) < 2:
            continue
        pat_node = node.args[0]
        if not isinstance(pat_node, ast.Constant) or not isinstance(
            pat_node.value, str
        ):
            continue
        pattern = pat_node.value

        for comment_sig in _COMMENT_PATTERNS:
            if comment_sig in pattern:
                repl_node = node.args[1]
                if isinstance(repl_node, ast.Constant) and isinstance(
                    repl_node.value, str
                ):
                    if repl_node.value.strip() == "":
                        results.append(
                            {
                                "file": filepath,
                                "line": node.lineno,
                                "content": f're.sub(r"{pattern[:60]}", "") — not string-aware',
                            }
                        )
                        break
    return results
