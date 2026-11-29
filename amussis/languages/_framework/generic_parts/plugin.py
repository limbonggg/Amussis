"""Shared declaration skeleton for tool-based generic language plugins.

A generic plugin is a one-line declaration: the framework owns the wiring
(extractors, phases, fixers, zone rules, registration) and the plugin supplies
only the values that differ — name, file extensions, external tool specs, and
the occasional option.  ``generic_tool_lang`` carries the part of the skeleton
the 23 shipped plugins were each repeating by hand:

- registration goes through ``generic_lang`` (``generic_support.core``);
- the tree-sitter spec defaults to the framework's own name-keyed registry
  (``TREESITTER_SPECS``), so a plugin no longer imports and passes its spec
  literal — the binding a plugin used to spell
  ``treesitter_spec=<NAME>_SPEC`` is now ``TREESITTER_SPECS.get(name)``,
  resolved once, here.

``generic_lang`` remains the low-level entry point: call it directly when a
plugin must *not* be bound to the registry by name (test fixtures registering
synthetic languages, or a future plugin borrowing another language's spec).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangConfig
    from amussis.languages._framework.treesitter.types import TreeSitterLangSpec

#: Sentinel for "resolve the spec from the registry by plugin name".  An
#: explicit ``treesitter_spec=None`` opt-out must stay distinguishable from
#: "not passed", so ``None`` cannot be the default here.

_AUTO = object()

def generic_tool_lang(
    name: str,
    *,
    extensions: list[str],
    tools: list[dict[str, Any]],
    treesitter_spec: TreeSitterLangSpec | None | object = _AUTO,
    **options: Any,
) -> LangConfig:
    """Register a tool-based generic language plugin.

    ``extensions`` and ``tools`` are the declaration the framework cannot
    guess.  Every other ``generic_lang`` keyword (``depth``,
    ``detect_markers``, ``exclude``, ``zone_rules``, ``default_src``,
    ``entry_patterns``, ``external_test_dirs``, ``test_file_extensions``,
    ``test_coverage_module``, ``custom_phases``, ``dep_graph_builder``,
    ``frameworks``) passes straight through.

    ``options=`` is rejected: ``generic_lang`` ignores every keyword when it
    is given an ``options`` bundle (``opts = options or ...``), so a bundle
    would silently discard the name-resolved spec and all other keywords.

    ``treesitter_spec`` handling:

    - omitted (default): the plugin's spec is looked up by ``name`` in the
      framework spec registry.  ``None`` is forwarded when the name has no
      registered spec, which degrades to a tool-only plugin exactly like an
      explicit ``None`` — a miss is never an error.
    - ``None``: no tree-sitter analysis even if the registry later gains a
      spec for this name.
    - a ``TreeSitterLangSpec``: used as given, e.g. when a plugin deliberately
      borrows a spec registered under another name.

    Returns the registered ``LangConfig``.
    """
    if "options" in options:
        raise TypeError(
            "generic_tool_lang() rejects options=; pass generic_lang keywords "
            "so the name-resolved treesitter_spec is not shadowed"
        )

    if treesitter_spec is _AUTO:
        # Function-local, like the rest of the generic framework: the plugin
        # body runs after the framework packages are fully imported, and
        # deferring the import avoids load-order coupling.  ``TREESITTER_SPECS``
        # is read directly rather than through ``get_spec`` so this lookup
        # cannot trigger ``_ensure_phases_published`` as a side effect — the
        # registry is the same one ``get_spec`` returns, minus that publish.
        from amussis.languages._framework.treesitter import TREESITTER_SPECS

        treesitter_spec = TREESITTER_SPECS.get(str(name or "").strip().lower())

    from amussis.languages._framework.generic_support.core import generic_lang

    return generic_lang(
        name,
        extensions=extensions,
        tools=tools,
        treesitter_spec=treesitter_spec,
        **options,
    )


__all__ = ["generic_tool_lang"]
