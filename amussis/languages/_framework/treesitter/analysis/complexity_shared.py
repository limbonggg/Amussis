"""Shared parser/bootstrap helpers for tree-sitter complexity signals."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from .extractors import _get_parser, _make_query, _require_parser

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

logger = logging.getLogger(__name__)

ComputeFn = Callable[[str, list[str]], tuple[int, str] | None]
"""Signature for complexity signal compute functions.

Each factory returns a closure with this effective call shape:
``(content, lines, *, _filepath="") -> (count, label) | None``.
"""


def _ensure_parser(
    cache: dict[str, Any],
    spec: TreeSitterLangSpec,
    *,
    with_query: bool = False,
) -> None:
    """Lazily initialise parser (and optionally function query) into *cache*.

    Returns nothing; raises :class:`GrammarUnavailable` when the grammar cannot
    be initialised. There is deliberately no falsy return: a boolean "could not
    initialise" answer is what let callers turn a missing grammar into ``None``
    ("nothing to compute") and score unparsed files as clean. The exception is
    the only signal, so it cannot be ignored by accident.
    """
    if "parser" in cache:
        return
    parser, lang = _require_parser(spec.grammar, _get_parser)
    cache["parser"] = parser
    cache["language"] = lang
    if with_query:
        cache["query"] = _make_query(lang, spec.function_query)



__all__ = ["ComputeFn", "_ensure_parser"]
