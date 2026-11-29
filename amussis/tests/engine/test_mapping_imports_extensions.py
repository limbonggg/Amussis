"""Coverage fallback extension routing must agree with plugin ownership.

``amussis.engine.detectors.coverage.mapping_imports._infer_lang_name`` picks a
language from file extensions when the caller passes none.  Its extension table
used to route ``.js`` and ``.jsx`` to ``typescript`` even though the JavaScript
plugin owns those extensions, so a JavaScript-only scan resolved its imports
through the TypeScript coverage hooks.

The extension lists are read from the plugins themselves — the registry is
populated from the plugin declarations — so these checks track the plugins
instead of a copy of them.
"""

from __future__ import annotations

from amussis.engine.detectors.coverage.mapping_imports import _infer_lang_name
from amussis.languages import available_langs, get_lang


def _extension_owners() -> dict[str, list[str]]:
    """Return every declared extension mapped to the plugins declaring it."""
    owners: dict[str, list[str]] = {}
    for name in available_langs():
        for ext in get_lang(name).extensions:
            owners.setdefault(ext, []).append(name)
    assert owners, (
        "no language plugins registered — the extension ownership checks "
        "would assert nothing"
    )
    return owners


def _routed_language(ext: str) -> str | None:
    """Return the language the coverage fallback infers for a single extension."""
    return _infer_lang_name({f"probe{ext}"}, set())


def test_fallback_never_routes_an_extension_to_a_non_owner() -> None:
    """An extension a plugin owns must never be routed to another language."""
    for ext, owners in sorted(_extension_owners().items()):
        routed = _routed_language(ext)
        if routed is None:
            # The fallback table does not cover this extension at all.
            continue
        assert routed in owners, (
            f"{ext} is declared by {owners} but the coverage fallback routes "
            f"it to {routed!r}"
        )


def test_fallback_routes_extensions_to_registered_plugins() -> None:
    """Whatever the fallback infers must name a plugin that actually exists."""
    known = set(available_langs())
    for ext in sorted(_extension_owners()):
        routed = _routed_language(ext)
        if routed is None:
            continue
        assert routed in known, f"{ext} routes to unknown language {routed!r}"


def test_javascript_plugin_extensions_route_to_javascript() -> None:
    """The JavaScript plugin owns the JS extensions, so they route to it."""
    extensions = get_lang("javascript").extensions
    assert extensions, "the JavaScript plugin declares no extensions"
    for ext in extensions:
        routed = _routed_language(ext)
        assert routed == "javascript", (
            f"{ext} is owned by the JavaScript plugin but routes to {routed!r}"
        )


def test_typescript_plugin_extensions_route_to_typescript() -> None:
    """The TypeScript plugin owns the TS extensions, so they route to it."""
    extensions = get_lang("typescript").extensions
    assert extensions, "the TypeScript plugin declares no extensions"
    for ext in extensions:
        routed = _routed_language(ext)
        assert routed == "typescript", (
            f"{ext} is owned by the TypeScript plugin but routes to {routed!r}"
        )
