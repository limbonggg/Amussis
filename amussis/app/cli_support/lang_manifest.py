"""Static language manifest for CLI parser construction.

Parser help text needs the language list at import time.  Resolving the *real*
list (``amussis.languages.available_langs()``) calls
``languages._framework.registry.discovery.load_all()``, which imports every
plugin — measured at ~190 ms of cold start, spent entirely on two help strings.

This tuple is the checked-in answer, following the same trade the repo already
makes for ``base/registry/catalog_entries.py`` (48 static ``DetectorMeta``
entries).

**Dispatch is unaffected.**  Real language resolution still happens through
``app/commands/helpers/lang.py`` → ``lang_api.get_lang`` →
``discovery.load_all()``, reached from ``_load_shared_runtime`` and
``engine/planning/scan.py``.  Only *parser construction* stops resolving
plugins.

Accuracy is enforced by ``test_lang_manifest_matches_registry`` in
``amussis/tests/ci/``: adding a plugin without adding it here fails CI.
"""

from __future__ import annotations

#: Sorted language plugin names.  Must equal ``set(available_langs())``.
LANG_NAMES: tuple[str, ...] = (
    "bash",
    "clojure",
    "csharp",
    "cxx",
    "dart",
    "elixir",
    "erlang",
    "fsharp",
    "gdscript",
    "go",
    "haskell",
    "java",
    "javascript",
    "julia",
    "kotlin",
    "lua",
    "luau",
    "nim",
    "ocaml",
    "perl",
    "php",
    "powershell",
    "python",
    "r",
    "ruby",
    "rust",
    "scala",
    "scss",
    "swift",
    "typescript",
    "zig",
)

__all__ = ["LANG_NAMES"]
