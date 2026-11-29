"""The AST cache sizes must stay coherent, and the cache must actually hit.

``walk_nodes`` is keyed on tree *identity*, while ``_parse_content`` is keyed on
source *content*. When the walk cache is larger than the parse cache, every
parse eviction leaves a walk entry behind that pins the evicted tree alive: the
entries beyond the parse capacity can never be looked up again, so they are
pure dead memory.

The shipped sizes were 1024 parses and 8192 walks, which produced both
symptoms at once on this repository (1598 distinct files): the parse cache
thrashed at a 25.4% hit rate and the walk cache filled all 8192 slots with
unreachable trees.
"""

from __future__ import annotations

import ast

from amussis.languages.python import _ast_cache


def test_walk_cache_is_never_larger_than_the_parse_cache() -> None:
    """A walk entry must not be able to outlive the tree it is keyed on."""
    parse_info = _ast_cache._parse_content.cache_info()
    walk_info = _ast_cache.walk_nodes.cache_info()
    assert walk_info.maxsize is not None
    assert parse_info.maxsize is not None
    assert walk_info.maxsize <= parse_info.maxsize, (
        "walk_nodes maxsize must not exceed _parse_content maxsize: a walk "
        "entry keyed on an evicted tree is unreachable dead memory"
    )


def test_repeated_parses_of_the_same_source_hit_the_cache() -> None:
    """Detectors parse the same file many times; that must not re-parse."""
    _ast_cache._parse_content.cache_clear()
    _ast_cache.walk_nodes.cache_clear()
    source = "def f():\n    return 1\n"
    first = _ast_cache.parse_python_ast(source)
    second = _ast_cache.parse_python_ast(source)
    assert first is second
    info = _ast_cache._parse_content.cache_info()
    assert info.misses == 1
    assert info.hits == 1


def test_walk_nodes_returns_the_same_nodes_as_ast_walk() -> None:
    """The cached traversal must stay a faithful ``ast.walk``."""
    tree = ast.parse("x = 1\ny = [n for n in range(3)]\n")
    assert _ast_cache.walk_nodes(tree) == tuple(ast.walk(tree))
