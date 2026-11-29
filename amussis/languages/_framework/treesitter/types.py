"""Shared tree-sitter spec types."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from amussis.base.exception_sets import GrammarUnavailable

# ``GrammarUnavailable`` is defined at the base layer (see its docstring) so the
# engine's detectors can import it downward; it is re-exported here because
# tree-sitter is the concept it belongs to.


@dataclass(frozen=True)
class TreeSitterLangSpec:
    """Per-language tree-sitter configuration."""

    grammar: str
    function_query: str
    comment_node_types: frozenset[str]
    string_node_types: frozenset[str] = frozenset()

    import_query: str = ""
    resolve_import: Callable[[str, str, str], str | None] | None = None

    # Imports that a language resolves by *convention* rather than by name, so the
    # imported symbol never appears in the file body. Each entry is a
    # ``(name_pattern, body_pattern)`` pair: when an import's simple name matches
    # ``name_pattern`` and ``body_pattern`` is found in the file body, the import is
    # treated as used. Example: Kotlin's ``import ...getValue`` is required by
    # ``var x by remember { ... }`` but "getValue" is never written out.
    implicit_import_uses: tuple[tuple[str, str], ...] = ()

    # Returns the binding an import node introduces (name plus the statement
    # that declares it), or None when it binds nothing. Set it for languages
    # where an import is an ordinary expression that may be assigned to any
    # name, so unused-import detection reads the binding rather than guessing
    # from the module path.
    import_binding: Callable[[Any], Any | None] | None = None

    # Extra spellings to search for a *path-derived* import name. The analyzer
    # guesses the identifier an import introduces from the module path; when a
    # language's convention transforms it — Ruby's ``require "helper"`` loading
    # a file that defines ``Helper`` — the guessed name never reappears in the
    # body, so a single case-sensitive search reports a used import as unused.
    # A spec maps the guessed name to every spelling it could appear as, and the
    # import counts as used when any is referenced. Consulted only when the name
    # came from the path, never for an explicit binding or alias, which are
    # already the exact identifier.
    import_name_variants: Callable[[str], list[str]] | None = None

    class_query: str = ""

    # Legacy set form of the above: names treated as implicitly used without a
    # body pattern. Kept for backward compatibility with spec definitions that
    # predate the (name_pattern, body_pattern) form.
    implicit_import_names: frozenset[str] = frozenset()

    log_patterns: tuple[str, ...] = (
        r"^\s*(?:fmt\.Print|log\.)",
        r"^\s*(?:println!|eprintln!|dbg!)",
        r"^\s*(?:puts |p |pp )",
        r"^\s*(?:print\(|NSLog)",
        r"^\s*(?:System\.out\.|Logger\.)",
        r"^\s*console\.",
    )


__all__ = ["GrammarUnavailable", "TreeSitterLangSpec"]
