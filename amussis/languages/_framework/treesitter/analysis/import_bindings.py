"""Binding extraction for languages whose imports rename freely.

Path-derived import names hold for languages where the statement dictates the
binding (Python's ``import foo``, Go's import block). They break for languages
where an import is an ordinary expression assigned to an ordinary variable:
``local TeamClass = require("Tools/Team")`` binds ``TeamClass``, not ``Team``,
and ``{ require("Entities/awp"), ... }`` binds nothing at all.

A spec supplies one of these hooks to have the unused-import detector work from
the binding it can see rather than from the module path. A hook that returns an
``ImportBinding`` whose ``name`` is None says "this import binds nothing, but
still exclude this statement" — the detector then falls back to the module path
without letting the import match itself. Returning None for the whole binding
says "there is nothing to report here", and the import is skipped.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple


class ImportBinding(NamedTuple):
    """The name an import binds, and the statement that binds it.

    ``statement`` is the range the detector must exclude when searching for
    references. The captured import node covers only the call expression, so
    excluding it alone would leave the binding's own declaration in the
    searched text, where it would match itself and never look unused.

    ``name`` is None when the import introduces no name of its own — a bare
    ``require "x"`` loads a file but binds nothing. The caller then falls back
    to the module path while still excluding ``statement`` from the search, so
    the path cannot match its own require.
    """

    name: str | None
    statement: Any


def _named_children(node: Any) -> list[Any]:
    """Return a node's named children, skipping punctuation tokens."""
    return [child for child in node.children if child.is_named]


def _identifier_text(node: Any) -> str | None:
    """Return the text of an identifier node, or None for any other node."""
    if node is None or node.type != "identifier":
        return None
    raw = node.text
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    return text or None


def luau_import_binding(import_node: Any) -> ImportBinding | None:
    """Return the local name a Luau/Lua ``require`` call is bound to.

    Returns None when the call is not assigned to a plain identifier — an
    inline element of a table, an argument to another call, a field
    assignment. Such a require has no name that could go unreferenced, so the
    caller skips it rather than inventing one from the module path.
    """
    expression_list = import_node.parent
    if expression_list is None or expression_list.type != "expression_list":
        return None

    assignment = expression_list.parent
    if assignment is None or assignment.type != "assignment_statement":
        return None

    targets = next(
        (child for child in assignment.children if child.type == "variable_list"),
        None,
    )
    if targets is None:
        return None

    # `local a, b = require(x), require(y)` pairs targets with values by
    # position, so the binding for this call is the target at its own index.
    values = _named_children(expression_list)
    index = next(
        (i for i, value in enumerate(values) if value.id == import_node.id), None
    )
    if index is None:
        return None

    names = [child for child in _named_children(targets) if child.type == "identifier"]
    if index >= len(names):
        return None

    name = _identifier_text(names[index])
    if name is None:
        return None

    # A leading underscore is the Lua convention for a binding kept on purpose
    # and knowingly not referenced — selene's unused_variable rule reads it the
    # same way — so reporting one would contradict a deliberate annotation.
    if name.startswith("_"):
        return None

    # `local x = require(...)` wraps the assignment in a variable_declaration;
    # a plain reassignment does not. Exclude the outermost of the two.
    statement = assignment
    if (
        assignment.parent is not None
        and assignment.parent.type == "variable_declaration"
    ):
        statement = assignment.parent

    return ImportBinding(name, statement)


# Lua/Luau statement containers. A call sitting directly in one of these is a
# call *statement*; anywhere else its value is handed to something else.
_LUA_STATEMENT_CONTAINERS = frozenset({"chunk", "block"})


def lua_import_binding(import_node: Any) -> ImportBinding | None:
    """Return the binding a Lua ``require`` call introduces.

    Lua has two idiomatic forms and they bind differently:

        local helper = require("helper")   -- binds ``helper``
        require("helper")                  -- loads for its effect, binds nothing

    The first is answered by :func:`luau_import_binding` — the Lua and Luau
    grammars use the same node names for the assignment — so the detector works
    from the binding instead of the module path. The second binds no name, so the
    binding carries ``None``: the detector falls back to the path, and the call
    is still excluded from the body search, otherwise the module name matches its
    own require and every bare require looks used.

    A require in an expression position — ``foo(require("x"))``, a table
    constructor, ``return require("x")`` — passes its value on, so there is no
    unreferenced binding to report and None is returned.
    """
    binding = luau_import_binding(import_node)
    if binding is not None:
        return binding
    parent = import_node.parent
    if parent is not None and parent.type in _LUA_STATEMENT_CONTAINERS:
        return ImportBinding(None, import_node)
    return None


# Node types a Ruby ``require`` can bind to. Only word-character names: the
# detector searches ``\bname\b``, which can never match an ``@ivar`` or
# ``$gvar`` (a leading ``@``/``$`` is a non-word character, so the boundary
# assertion fails), and reporting a binding the search cannot see would be a
# guaranteed false "unused". Such assignments fall back to the module path.
_RUBY_BINDING_TARGET_TYPES = frozenset({"identifier", "constant"})


def _contains_node_type(node: Any, type_name: str) -> bool:
    """Return True when ``type_name`` appears anywhere below ``node``."""
    for child in node.children:
        if child.type == type_name or _contains_node_type(child, type_name):
            return True
    return False


def ruby_import_binding(import_node: Any) -> ImportBinding | None:
    """Return the binding a Ruby ``require`` call introduces.

    ``require`` returns true/false rather than the loaded module, so the
    idiomatic form binds nothing and the file's definitions land in the global
    namespace:

        require "helper"              -- binds nothing; the detector falls back
                                         to the module path
        HELPER = require("helper")    -- binds HELPER

    Neither form may be answered by excluding only the call: with the
    assignment left in the searched text, ``HELPER`` matches its own
    declaration and never looks unused, so the whole assignment is returned as
    the statement to exclude. A require in an expression position
    (``foo(require "w")``, an array element) is still checked against the module
    path — its return value is a boolean, so nothing consumes the module.

    Returns None for an unbound require whose path is built at runtime —
    ``require "mods/#{name}"``. The query captures the literal around the
    interpolation, so the derived name is a path fragment (``mods``) and no
    body reference can ever confirm it: reporting it is a guaranteed false
    "unused". A *bound* dynamic require still answers with its binding, because
    the bound name is a real identifier whatever the path resolved to.
    """
    parent = import_node.parent
    if parent is not None and parent.type == "assignment":
        target = next((child for child in parent.children if child.is_named), None)
        if target is not None and target.type in _RUBY_BINDING_TARGET_TYPES:
            raw = target.text
            name = (
                raw.decode("utf-8", errors="replace")
                if isinstance(raw, bytes)
                else str(raw)
            )
            if name:
                return ImportBinding(name, parent)
    # Observed in the ruby grammar (dumped, not assumed): `require "mods/#{name}"`
    # parses the path as (string (string_content) (interpolation "#{") (identifier)
    # (string_content "}") ...), so ``interpolation`` is a DESCENDANT of the call
    # rather than a direct child — hence the recursive walk. A static
    # `require "helper"` has no ``interpolation`` in its subtree at all.
    if _contains_node_type(import_node, "interpolation"):
        return None
    return ImportBinding(None, import_node)


# A camelised spelling is only worth searching if it could be a Ruby identifier.
# ``require "open-uri"`` camelises to ``Open-uri``, which the hyphen makes
# unrepresentable, so that candidate can never match real code — it is noise
# that could suppress a genuine finding if the text appeared in a string or
# comment. Hyphenated stdlib paths are the spec's ``implicit_import_uses``
# table's job (``open-uri`` → ``OpenURI``).
_RUBY_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def ruby_import_name_variants(name: str) -> list[str]:
    """Every spelling a Ruby module path can introduce.

    ``require "helper"`` loads ``lib/helper.rb``, which by convention defines
    the constant ``Helper``. The snake basename almost never reappears in the
    body, so searching only ``helper`` reports a used require as unused; the
    analyzer checks both spellings. The original spelling is always first, so
    this can only widen the search, never replace it.

    Stdlib acronyms that camelise wrongly (``json`` → ``JSON``, not ``Json``) or
    that carry a hyphen (``open-uri`` → ``OpenURI``) are covered by the spec's
    ``implicit_import_uses`` table, so this stays a plain snake→Camel map and
    declines to invent spellings a Ruby program cannot contain.
    """
    camel = "".join(part[:1].upper() + part[1:] for part in name.split("_") if part)
    if camel == name or not _RUBY_IDENTIFIER.fullmatch(camel):
        return [name]
    return [name, camel]


__all__ = [
    "ImportBinding",
    "lua_import_binding",
    "luau_import_binding",
    "ruby_import_binding",
    "ruby_import_name_variants",
]
