"""Text-scanning and callable-provider helpers for smells_runtime."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python.detectors.smells_ast._source_detectors import (
    _resolve_import_target,
)

_STRING_PREFIX_CHARS = frozenset("rbfuRBFU")
_TWO_CHAR_PREFIX_CHARS = frozenset("rbfRBF")
_QUOTE_CHARS = frozenset('"\'')
_TRIPLE_QUOTES = ('"""', "'''")


def _closes_multiline_fence(line: str, fence: str) -> bool:
    """Return whether ``line`` has an unescaped closing ``fence``."""
    pos = 0
    while True:
        idx = line.find(fence, pos)
        if idx == -1:
            return False
        backslashes = 0
        j = idx - 1
        while j >= 0 and line[j] == "\\":
            backslashes += 1
            j -= 1
        if backslashes % 2 == 0:
            return True
        pos = idx + len(fence)


def _consume_string_prefix(line: str, pos: int, ch: str) -> tuple[int, str]:
    """Advance past a string-literal prefix, returning the quote position."""
    if ch not in _STRING_PREFIX_CHARS or pos + 1 >= len(line):
        return pos, ch
    next_ch = line[pos + 1]
    if next_ch in _QUOTE_CHARS:
        return pos + 1, next_ch
    if (
        next_ch in _TWO_CHAR_PREFIX_CHARS
        and pos + 2 < len(line)
        and line[pos + 2] in _QUOTE_CHARS
    ):
        return pos + 2, line[pos + 2]
    return pos, ch


def _find_unescaped_quote(line: str, pos: int, quote: str) -> int:
    """Find the closing delimiter of a single-quoted string after ``pos``."""
    end = line.find(quote, pos + 1)
    while end != -1 and line[end - 1] == "\\":
        end = line.find(quote, end + 1)
    return end


def _scan_quoted_segment(
    line: str, pos: int, quote: str
) -> tuple[int, str | None]:
    """Advance across a quoted segment, returning index and any open fence."""
    triple = line[pos : pos + 3]
    if triple in _TRIPLE_QUOTES:
        close_idx = line.find(triple, pos + 3)
        if close_idx == -1:
            return pos, triple
        return close_idx + 3, None
    end = _find_unescaped_quote(line, pos, quote)
    return (end + 1) if end != -1 else len(line), None


def _open_multiline_fence(line: str) -> str | None:
    """Return the triple-quote fence left open at the end of ``line``."""
    pos = 0
    while pos < len(line):
        ch = line[pos]
        if ch == "#":
            return None
        pos, ch = _consume_string_prefix(line, pos, ch)
        if ch in _QUOTE_CHARS:
            pos, opened = _scan_quoted_segment(line, pos, ch)
            if opened is not None:
                return opened
            continue
        pos += 1
    return None


def _advance_outside_string(line: str, i: int) -> tuple[int, str | None]:
    """Consume one token outside a string, returning index and string state."""
    ch = line[i]
    triple = line[i : i + 3]
    if triple in _TRIPLE_QUOTES:
        return i + 3, triple
    if (
        ch in ("r", "b", "f")
        and i + 1 < len(line)
        and line[i + 1] in ('"', "'")
    ):
        i += 1
        ch = line[i]
    if ch in ('"', "'"):
        return i + 1, ch
    return i + 1, None


def _advance_inside_string(
    line: str, i: int, in_string: str
) -> tuple[int, str | None]:
    """Consume one token inside a string, returning index and string state."""
    ch = line[i]
    if ch == "\\" and i + 1 < len(line):
        return i + 2, in_string
    if in_string in _TRIPLE_QUOTES:
        if line[i : i + 3] == in_string:
            return i + 3, None
    elif ch == in_string:
        return i + 1, None
    return i + 1, in_string


def _star_import_target(
    node: ast.AST, file_dir: Path, scan_root: Path
) -> str | None:
    """Resolve one AST node to the target of its star import, if any."""
    if not isinstance(node, ast.ImportFrom):
        return None
    if not any(alias.name == "*" for alias in node.names):
        return None
    target = _resolve_import_target(
        node.module or "", node.level, file_dir, scan_root
    )
    return str(target) if target is not None else None


def _star_import_targets_for_file(filepath: str, scan_root: Path) -> set[str]:
    """Return in-project star-import targets referenced by one file."""
    content = read_python_source(filepath)
    if content is None or re.search(r"import\s*\(?\s*\*", content) is None:
        return set()
    try:
        tree = parse_python_ast(content, filename=filepath)
    except SyntaxError:
        return set()
    file_dir = Path(filepath).parent
    targets: set[str] = set()
    for node in walk_nodes(tree):
        target = _star_import_target(node, file_dir, scan_root)
        if target is not None:
            targets.add(target)
    return targets


def _is_dataclass_decorator(decorator: ast.expr) -> bool:
    """Return whether a decorator invokes or refers to ``dataclass``."""
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return (isinstance(target, ast.Name) and target.id == "dataclass") or (
        isinstance(target, ast.Attribute) and target.attr == "dataclass"
    )


def _is_callable_annotation(annotation: ast.expr) -> bool:
    """Return whether an annotation directly names ``Callable``."""
    target = annotation.value if isinstance(annotation, ast.Subscript) else annotation
    return (isinstance(target, ast.Name) and target.id == "Callable") or (
        isinstance(target, ast.Attribute) and target.attr == "Callable"
    )


def _top_level_function_names(tree: ast.Module) -> set[str]:
    """Return function names that can be directly imported from a module."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, FUNCTION_NODES)
    }


def _imported_provider_target_filepath(
    node: ast.ImportFrom,
    *,
    source_path: Path,
    scan_root: Path,
    source_filepaths: dict[Path, str],
) -> str | None:
    """Resolve one import statement to a local-project defining file."""
    target = _resolve_import_target(
        node.module or "",
        node.level,
        source_path.parent,
        scan_root,
    )
    if target is None:
        return None
    return source_filepaths.get(target.resolve())


def _record_imported_provider_bindings(
    names: list[ast.alias],
    target_filepath: str,
    target_function_names: set[str],
    bindings: dict[str, tuple[str, str]],
) -> None:
    """Record imported functions that exist in the target module."""
    for alias in names:
        if alias.name == "*" or alias.name not in target_function_names:
            continue
        bindings[alias.asname or alias.name] = (target_filepath, alias.name)


def _callable_default_provider(
    field: ast.stmt,
    filepath: str,
    local_function_names: set[str],
    imported_bindings: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    """Resolve a typed callable dataclass field default to its provider."""
    if not (
        isinstance(field, ast.AnnAssign)
        and isinstance(field.value, ast.Name)
        and _is_callable_annotation(field.annotation)
    ):
        return None
    provider_name = field.value.id
    if provider_name in imported_bindings:
        return imported_bindings[provider_name]
    if provider_name in local_function_names:
        return (filepath, provider_name)
    return None


def _module_dataclass_callable_providers(
    filepath: str,
    tree: ast.Module,
    function_names_by_file: dict[str, set[str]],
    imported_bindings_by_file: dict[str, dict[str, tuple[str, str]]],
) -> set[tuple[str, str]]:
    """Collect callable-default providers declared by one module's dataclasses."""
    local_function_names = function_names_by_file[filepath]
    imported_bindings = imported_bindings_by_file[filepath]
    providers: set[tuple[str, str]] = set()
    for class_node in tree.body:
        if not isinstance(class_node, ast.ClassDef) or not any(
            _is_dataclass_decorator(decorator)
            for decorator in class_node.decorator_list
        ):
            continue
        for field in class_node.body:
            provider = _callable_default_provider(
                field, filepath, local_function_names, imported_bindings
            )
            if provider is not None:
                providers.add(provider)
    return providers
