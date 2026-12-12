"""Canonical public API for tree-sitter specs and phase factories.

Install with: ``pip install tree-sitter-language-pack``

Internal layout:
- ``specs``: language-spec catalogs and variants
- ``imports``: import graph + resolver/cache helpers
- ``analysis``: detectors/extractors/complexity helpers

``_specs`` is the one remaining compatibility bridge at this package root; every
other grouped module moved and its bridge was deleted once it had no consumer.
New code and direct tests should import from the grouped namespaces above.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.languages._framework.base import phase_registry
from .types import GrammarUnavailable, TreeSitterLangSpec

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import DetectorPhase

logger = logging.getLogger(__name__)

PARSE_INIT_ERRORS: tuple[type[Exception], ...] = (
    ImportError,
    OSError,
    ValueError,
    RuntimeError,
)


def _pack_is_absent(exc: BaseException) -> bool:
    """Return True when the pack itself is not installed (a degraded host).

    That is the expected state of a core install, and the capability report
    says so. Anything else -- a native library that fails to load, a grammar
    wheel missing under an installed pack, a symbol that moved -- is a broken
    environment, which has to be visible.

    The test is what the exception reports, not what ``find_spec`` guesses: a
    findable module can still fail to import, and that is precisely the case
    this distinction exists for.
    """
    return (
        isinstance(exc, ModuleNotFoundError)
        and getattr(exc, "name", None) == "tree_sitter_language_pack"
    )

_AVAILABLE = False
_UNAVAILABLE_REASON: str | None = None


def _probe_pack() -> None:
    """Import the pack once and record the outcome in ``phase_registry``."""
    global _AVAILABLE, _UNAVAILABLE_REASON
    try:
        import tree_sitter_language_pack  # noqa: F401

        _AVAILABLE = True
    except PARSE_INIT_ERRORS as exc:
        if _pack_is_absent(exc):
            log_best_effort_failure(logger, "import tree_sitter_language_pack", exc)
        else:
            _UNAVAILABLE_REASON = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "tree-sitter extras are installed but unusable (%s); tree-sitter "
                "phases and grammars are disabled for this run. Reinstall with %s.",
                _UNAVAILABLE_REASON,
                TREESITTER_EXTRAS_HINT,
            )
    phase_registry.set_treesitter_extras_state(_AVAILABLE, _UNAVAILABLE_REASON)


_probe_pack()
phase_registry.set_treesitter_probe(_probe_pack)


def is_available() -> bool:
    """Return True if tree-sitter-language-pack is installed *and* importable.

    This is the single availability predicate. Plugin construction calls it
    directly; capability reporting reads the value it pushed to
    ``phase_registry``. ``find_spec`` is not a substitute -- it answers a
    different question, and disagreeing with this one is how a broken install
    came to be reported as an absent one.
    """
    return _AVAILABLE


def enable_parse_cache(*, root: Path | str | None = None) -> None:
    """Enable the scan-scoped cache, optionally binding the scanned tree."""
    from .imports.cache import enable_parse_cache as _enable

    _enable(root=root)


def disable_parse_cache() -> None:
    """Disable parse tree cache and free memory."""
    from .imports.cache import disable_parse_cache as _disable

    _disable()


def is_parse_cache_enabled() -> bool:
    """Check if parse cache is currently enabled."""
    from .imports.cache import is_parse_cache_enabled as _is_enabled

    return _is_enabled()


def reset_script_import_caches(scan_path: str | None = None) -> None:
    """Clear script import resolver caches for a scan path or the whole process."""
    from .imports.resolvers_scripts import reset_script_import_caches as _reset

    _reset(scan_path)

from .specs.specs import (  # noqa: E402
    BASH_SPEC,
    CLOJURE_SPEC,
    CPP_SPEC,
    CSHARP_SPEC,
    C_SPEC,
    DART_SPEC,
    ELIXIR_SPEC,
    ERLANG_SPEC,
    FSHARP_SPEC,
    GDSCRIPT_SPEC,
    GO_SPEC,
    HASKELL_SPEC,
    JAVA_SPEC,
    JS_SPEC,
    JULIA_SPEC,
    KOTLIN_SPEC,
    LUA_SPEC,
    LUAU_SPEC,
    NIM_SPEC,
    OCAML_SPEC,
    PERL_SPEC,
    PHP_SPEC,
    POWERSHELL_SPEC,
    R_SPEC,
    RUBY_SPEC,
    RUST_SPEC,
    SCALA_SPEC,
    SWIFT_SPEC,
    TREESITTER_SPECS,
    TYPESCRIPT_SPEC,
    ZIG_SPEC,
)
from .phases import (  # noqa: E402
    all_treesitter_phases,
    make_ast_smells_phase,
    make_cohesion_phase,
    make_unused_imports_phase,
)


def publish_spec_phases() -> None:
    """Register every spec's phase labels with the generic-support layer.

    ``capabilities`` sits a layer below this package and must not import it:
    that edge is what made it the 35th member of the static type-level SCC.
    The registry is therefore pushed, not pulled.

    Called lazily (not at import) because importing ``capabilities`` from here
    while ``capabilities`` is still initialising would re-enter this module. The
    registry asks for it through the callback registered below, so a reader that
    arrives before anything published still gets the specs.
    """
    from amussis.languages._framework.base import phase_registry

    register_spec_phases = phase_registry.register_spec_phases
    from .phases import (
        make_ast_smells_phase,
        make_cohesion_phase,
        make_unused_imports_phase,
    )

    def _labels(spec: object) -> tuple[str, ...]:
        if not getattr(spec, "function_query", None):
            return ()
        factories: list[Callable[[Any], DetectorPhase]] = [
            make_ast_smells_phase,
            make_cohesion_phase,
        ]
        if getattr(spec, "import_query", None):
            factories.append(make_unused_imports_phase)

        out: list[str] = []
        for factory in factories:
            try:
                phase = factory(spec)
            except (AttributeError, TypeError, ValueError) as exc:  # pragma: no cover
                logger.debug(
                    "tree-sitter phase factory %s failed for spec %s: %s",
                    getattr(factory, "__name__", factory),
                    getattr(spec, "grammar", spec),
                    exc,
                )
                continue
            if phase is not None:
                out.append(getattr(phase, "label", str(phase)))
        return tuple(out)

    for name, spec in TREESITTER_SPECS.items():
        try:
            register_spec_phases(name, _labels(spec))
        except (AttributeError, TypeError, ValueError) as exc:  # pragma: no cover
            logger.debug(
                "tree-sitter phase registration failed for spec %s: %s",
                name,
                exc,
            )
            continue


_PHASES_PUBLISHED = False


def _ensure_phases_published() -> None:
    """Publish once. The flag is set *before* publishing so the ``get_spec``
    calls inside ``all_treesitter_phases`` cannot re-enter this function."""
    global _PHASES_PUBLISHED
    if _PHASES_PUBLISHED:
        return
    _PHASES_PUBLISHED = True
    publish_spec_phases()


phase_registry.set_phase_publisher(_ensure_phases_published)


def get_spec(language: str) -> TreeSitterLangSpec | None:
    """Return tree-sitter spec for a language key, if configured.

    Side effect: the first non-empty lookup runs ``_ensure_phases_published()``,
    a one-time process-global mutation that registers every spec's phase labels
    in the shared ``phase_registry``. The lookup itself is read-only thereafter.
    """
    key = str(language or "").strip().lower()
    if not key:
        return None
    _ensure_phases_published()
    return TREESITTER_SPECS.get(key)


def list_specs() -> dict[str, TreeSitterLangSpec]:
    """Return a shallow copy of the public tree-sitter spec registry."""
    return dict(TREESITTER_SPECS)


__all__ = [
    "BASH_SPEC",
    "CLOJURE_SPEC",
    "CPP_SPEC",
    "CSHARP_SPEC",
    "C_SPEC",
    "DART_SPEC",
    "ELIXIR_SPEC",
    "ERLANG_SPEC",
    "FSHARP_SPEC",
    "GDSCRIPT_SPEC",
    "GO_SPEC",
    "GrammarUnavailable",
    "HASKELL_SPEC",
    "JAVA_SPEC",
    "JS_SPEC",
    "JULIA_SPEC",
    "KOTLIN_SPEC",
    "LUA_SPEC",
    "LUAU_SPEC",
    "NIM_SPEC",
    "OCAML_SPEC",
    "PARSE_INIT_ERRORS",
    "PERL_SPEC",
    "PHP_SPEC",
    "POWERSHELL_SPEC",
    "R_SPEC",
    "RUBY_SPEC",
    "RUST_SPEC",
    "SCALA_SPEC",
    "SWIFT_SPEC",
    "TREESITTER_SPECS",
    "TYPESCRIPT_SPEC",
    "TreeSitterLangSpec",
    "ZIG_SPEC",
    "all_treesitter_phases",
    "disable_parse_cache",
    "enable_parse_cache",
    "get_spec",
    "is_available",
    "is_parse_cache_enabled",
    "list_specs",
    "make_ast_smells_phase",
    "make_cohesion_phase",
    "make_unused_imports_phase",
    "reset_script_import_caches",
]
