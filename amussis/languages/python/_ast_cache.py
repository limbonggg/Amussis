"""Shared AST parse cache for Python detectors.

Every Python detector loops over the same corpus of files and historically
called ``ast.parse`` independently, so a single scan parsed each file once
per detector (~16x per file). The trees produced by ``ast.parse`` are
treated as immutable throughout this codebase (no ``ast.NodeTransformer``,
no ``setattr`` on nodes, no ``fix_missing_locations``/``copy_location``),
so a single parsed ``ast.Module`` can safely be shared by all detectors.

Caching on ``content`` alone deduplicates parses across detectors: the parsed
tree never stores ``filename`` (it only affects ``SyntaxError`` text), so
identical source shares one tree regardless of the caller's path spelling.
``SyntaxError`` is not cached; ``parse_python_ast`` re-raises it with the
caller's ``filename`` so each detector keeps accurate error reporting. A
companion ``walk_nodes`` cache shares one ``ast.walk`` BFS traversal per tree.

Capacity invariant
------------------
``_parse_content`` is keyed on source content; ``walk_nodes`` is keyed on tree
*identity*. ``walk_nodes`` must therefore never be able to hold more entries
than ``_parse_content``, or a walk entry outlives the tree it is keyed on: once
the parse cache evicts a tree, nothing can ever look that walk entry up again,
so it is unreachable dead memory pinning a dead tree. ``test_ast_cache_sizes``
asserts ``walk_nodes.maxsize <= _parse_content.maxsize``.

Both caches are 4096. The previous 1024/8192 split broke that invariant and was
also too small for a real corpus: on this repository (1598 distinct files) the
parse cache thrashed at a 25.4% hit rate while the walk cache filled all 8192
slots with unreachable trees. Correcting it took a full Python scan from 75s to
50s and peak RSS from 1634 MB to 607 MB, with identical findings.

The ceiling is a memory budget, not a file count: a parsed tree costs roughly
34x its source bytes (~184 KB for a 5.6 KB file), so 4096 entries is about
750 MB of trees at worst. Do not raise it further without moving to a
byte-budgeted cache; a 10k-file repository would need ~1.8 GB at that density.
"""

from __future__ import annotations

import ast
from functools import lru_cache

# Kept equal on purpose -- see "Capacity invariant" above.
_CACHE_MAXSIZE = 4096

# Shared node-group tuples for ``isinstance`` checks inside AST walks.
#
# Writing the union inline (``isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)``)
# rebuilds a ``types.UnionType`` on *every* evaluation: ~1.1 us versus ~25 ns for a
# tuple, a 45x difference measured on CPython 3.14. These checks run once per AST
# node per detector, so a real corpus evaluates them millions of times. Hoisting
# each group to one module-level tuple keeps every check at tuple speed and gives
# the groups a single definition, so the member sets cannot drift between modules.
FUNCTION_NODES: tuple[type[ast.AST], ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
FUNCTION_OR_CLASS_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
)
FUNCTION_OR_LAMBDA_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
)
SCOPE_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
)
IMPORT_NODES: tuple[type[ast.AST], ...] = (ast.Import, ast.ImportFrom)


@lru_cache(maxsize=_CACHE_MAXSIZE)
def _parse_content(content: str) -> ast.Module:
    """Parse source with a neutral filename; the tree never stores it."""
    return ast.parse(content, filename="<cached>")


def parse_python_ast(content: str, *, filename: str = "<unknown>") -> ast.Module:
    """Parse Python source into an AST, cached per ``content``.

    The returned tree is identical for identical source regardless of
    ``filename`` (filename only affects ``SyntaxError`` reporting, never the
    tree), so caching on content lets every detector share one parse per file.
    ``SyntaxError`` is not cached; it is re-raised with the caller's filename.
    """
    try:
        return _parse_content(content)
    except SyntaxError as exc:
        exc.filename = filename
        raise


@lru_cache(maxsize=_CACHE_MAXSIZE)
def walk_nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Return the breadth-first node sequence for ``tree``, cached per tree.

    Detectors historically called ``ast.walk(tree)`` independently. Because the
    parse cache now shares one tree per file, caching the walk lets every
    detector reuse a single traversal. Order matches ``ast.walk`` (BFS).
    """
    return tuple(ast.walk(tree))
