"""Go dependency graph builder — module-relative import resolution.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.

An intra-module import such as ``import "example.com/app/core"`` resolves to
*every* ``.go`` file in the target package directory, because a Go package
compiles as a single unit — resolving to one representative file would leave
the other files of an imported package looking orphaned. Stdlib, cgo
(``"C"``), ``unsafe``, and external-module imports have no file-level target
inside the module and are skipped.

Scope limits (deliberate):
- ``go.mod`` must sit at the scan root and supply the module path; without it
  no import can be classified as intra-module, so the graph is empty.
- Only the root module's imports are resolved. A nested module's internal
  imports (spelled with that submodule's own module path) do not start with
  the root module path and are conservatively skipped — missed edges, never
  wrong edges.
- Build-tag file selection is not applied; every ``.go`` file counts as a
  package member.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import read_file_text
from amussis.engine.detectors.graph import finalize_graph
from amussis.languages._framework.treesitter.imports.resolver_cache import (
    read_go_module_path,
)
from amussis.languages.go.extractors import find_go_files

_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")

def _skip_quoted_string(content: str, start: int) -> int:
    """Return the index just past the quoted string opening at ``start``."""
    i = start + 1
    length = len(content)
    while i < length:
        ch = content[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            return i + 1
        i += 1
    return length

def _skip_raw_string(content: str, start: int) -> int:
    """Return the index just past the raw string opening at ``start``."""
    end = content.find("`", start + 1)
    return len(content) if end == -1 else end + 1

def _skip_line_comment(content: str, start: int) -> int:
    """Return the index of the newline ending the comment at ``start``."""
    end = content.find("\n", start)
    return len(content) if end == -1 else end

def _skip_block_comment(content: str, start: int) -> int:
    """Return the index just past the block comment opening at ``start``."""
    end = content.find("*/", start + 2)
    return len(content) if end == -1 else end + 2

def _skip_trivia(content: str, i: int) -> int:
    """Advance past whitespace and comments (newlines included)."""
    length = len(content)
    while i < length:
        ch = content[i]
        if ch in " \t\r\n":
            i += 1
        elif content[i : i + 2] == "//":
            i = _skip_line_comment(content, i)
        elif content[i : i + 2] == "/*":
            i = _skip_block_comment(content, i)
        else:
            break
    return i

def _skip_inline_trivia(content: str, i: int) -> int:
    """Advance past spaces, tabs, and comments without crossing a newline.

    A block comment may still span lines; the position after it is returned
    whatever it holds.
    """
    length = len(content)
    while i < length:
        ch = content[i]
        if ch in " \t":
            i += 1
        elif content[i : i + 2] == "//":
            return _skip_line_comment(content, i)
        elif content[i : i + 2] == "/*":
            i = _skip_block_comment(content, i)
        else:
            break
    return i

def _is_keyword_at(content: str, start: int, word: str) -> bool:
    """Whether the bare keyword ``word`` starts at ``start``."""
    end = start + len(word)
    if content[start:end] != word:
        return False
    before = content[start - 1] if start > 0 else ""
    after = content[end] if end < len(content) else ""
    if before and (before.isalnum() or before == "_"):
        return False
    if after and (after.isalnum() or after == "_"):
        return False
    return True

def _read_quoted_path(content: str, start: int, quote: str) -> tuple[str, int] | None:
    """Read the import path inside the string opening at ``start``.

    ``quote`` is the opening delimiter: an interpreted string (``"``)
    processes backslash escapes so ``\\"`` does not terminate it; a raw string
    (backquote) processes no escapes and ends at the matching backquote.
    """
    i = start + 1
    length = len(content)
    while i < length:
        ch = content[i]
        if quote == '"' and ch == "\\":
            i += 2
            continue
        if ch == quote:
            return content[start + 1 : i], i + 1
        i += 1
    return None

def _read_import_declaration(content: str, i: int, imports: list[str]) -> int:
    """Parse one import declaration; return the resume index.

    Handles both ``import "path"`` (interpreted or raw/backquoted string) and
    grouped ``import ( ... )`` forms with name/``_``/``.`` aliases; every
    spec's path is appended to ``imports``.
    """
    length = len(content)
    i = _skip_trivia(content, i)
    if i >= length:
        return i

    if content[i] == "(":
        i += 1
        while i < length:
            ch = content[i]
            if ch == ")":
                return i + 1
            if ch in '"`':
                spec = _read_quoted_path(content, i, ch)
                if spec is None:
                    return length
                imports.append(spec[0])
                i = spec[1]
                continue
            if ch in " \t\r\n":
                i += 1
            elif content[i : i + 2] == "//":
                i = _skip_line_comment(content, i)
            elif content[i : i + 2] == "/*":
                i = _skip_block_comment(content, i)
            else:
                i += 1
        return i

    # Single form: optional alias then the path, on one line.
    i = _skip_inline_trivia(content, i)
    if i < length and content[i] not in '"`':
        # Alias (identifier, ``.``, or ``_``) precedes the quoted path.
        while i < length and (content[i].isalnum() or content[i] in "._"):
            i += 1
        i = _skip_inline_trivia(content, i)
    if i < length and content[i] in '"`':
        spec = _read_quoted_path(content, i, content[i])
        if spec is None:
            return length
        imports.append(spec[0])
        return spec[1]
    return i

def extract_go_imports(content: str) -> list[str]:
    """Return import paths declared in a Go source file.

    Single and grouped declarations with name/``_``/``.`` aliases all
    contribute their paths, spelled as interpreted (``"``) or raw
    (backquoted) strings — raw strings carry no escape processing. Comments
    and string literals are skipped, so an ``import`` mention inside either
    contributes nothing.
    """
    imports: list[str] = []
    i = 0
    length = len(content)
    while i < length:
        ch = content[i]
        if ch == "/" and content[i + 1 : i + 2] == "/":
            i = _skip_line_comment(content, i)
        elif ch == "/" and content[i + 1 : i + 2] == "*":
            i = _skip_block_comment(content, i)
        elif ch == '"':
            i = _skip_quoted_string(content, i)
        elif ch == "`":
            i = _skip_raw_string(content, i)
        elif ch == "i" and _is_keyword_at(content, i, "import"):
            i = _read_import_declaration(content, i + len("import"), imports)
        else:
            i += 1
    return imports

def _go_package_name(content: str) -> str:
    """Return the declared package name (first ``package`` keyword outside
    comments and strings)."""
    i = 0
    length = len(content)
    while i < length:
        ch = content[i]
        if ch == "/" and content[i + 1 : i + 2] == "/":
            i = _skip_line_comment(content, i)
        elif ch == "/" and content[i + 1 : i + 2] == "*":
            i = _skip_block_comment(content, i)
        elif ch == '"':
            i = _skip_quoted_string(content, i)
        elif ch == "`":
            i = _skip_raw_string(content, i)
        elif ch == "p" and _is_keyword_at(content, i, "package"):
            j = _skip_inline_trivia(content, i + len("package"))
            match = _IDENTIFIER_RE.match(content, j)
            return match.group(0) if match else ""
        else:
            i += 1
    return ""

def build_dep_graph(
    path: Path,
) -> dict[str, dict[str, Any]]:
    """Build a file-level dependency graph for a Go module.

    Every discovered ``.go`` file is a node. An import under the ``go.mod``
    module path resolves to all ``.go`` files of the target package
    directory (a Go package is one compilation unit, so each of its files is
    a real dependency of the importer); other imports are stdlib/external
    and are skipped. Nodes for ``package main`` files and ``_test.go`` files
    carry ``is_entry_point=True`` — ``go build`` and ``go test`` compile them
    as roots, so they are never orphans.

    Edges out of ``_test.go`` files are additionally recorded in
    ``deferred_imports``. The shared cycle detector skips deferred edges, and
    a cycle through a ``_test.go`` node can only close via an edge out of
    that node — real Go code never imports a test file, so any such cycle is
    a fan-out resolution artifact (one import mapping to every file of the
    target package, its test files included), never a production cycle. The
    ``imports``/``importers`` sets keep every edge, leaving orphaned
    detection, coupling, and single-use metrics unchanged.

    Returns an empty graph when no ``.go`` files exist or ``go.mod`` is
    missing/unreadable at the scan root: without the module path no import
    can be classified, and an all-isolated-node graph would make every file
    look orphaned.
    """
    go_files = find_go_files(path)
    if not go_files:
        return {}

    project_root = Path(get_project_root())
    scan_root = Path(path)
    if not scan_root.is_absolute():
        scan_root = project_root / scan_root
    module_path = read_go_module_path(str(scan_root / "go.mod"))
    if not module_path:
        return {}

    module_prefix = module_path + "/"
    # Graph keys are absolute: downstream consumers (orphaned detection's
    # count_lines, move helpers) open them directly, so a CWD-relative key
    # would silently read the wrong tree.
    discovered: list[tuple[str, str]] = []
    files_by_dir: dict[str, list[str]] = {}
    for filepath in go_files:
        file_path = Path(filepath)
        abs_file = file_path if file_path.is_absolute() else project_root / file_path
        discovered.append((filepath, str(abs_file)))
        files_by_dir.setdefault(os.path.normpath(str(abs_file.parent)), []).append(
            str(abs_file)
        )

    graph: dict[str, dict[str, Any]] = {
        abs_key: {"imports": set(), "importers": set(), "deferred_imports": set()}
        for _, abs_key in discovered
    }
    for filepath, abs_key in discovered:
        content = read_file_text(filepath)
        if content is None:
            continue
        is_test_file = abs_key.endswith("_test.go")
        if _go_package_name(content) == "main" or is_test_file:
            graph[abs_key]["is_entry_point"] = True

        for import_path in extract_go_imports(content):
            if import_path != module_path and not import_path.startswith(module_prefix):
                continue
            rel_dir = import_path[len(module_path) :].lstrip("/")
            targets = files_by_dir.get(os.path.normpath(str(scan_root / rel_dir)), ())
            for target in targets:
                if target == abs_key:
                    continue
                graph[abs_key]["imports"].add(target)
                graph[target]["importers"].add(abs_key)
                if is_test_file:
                    graph[abs_key]["deferred_imports"].add(target)

    return finalize_graph(graph)

__all__ = ["build_dep_graph", "extract_go_imports"]
