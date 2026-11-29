"""Static root-marker manifest for cold-path language auto-detection.

``auto_detect_lang`` needs to know *which* config files mean *which* language.
The authoritative source is each plugin's ``LangConfig.detect_markers``, but
reading it means ``load_all()`` — importing all 31 plugins, measured at ~160 ms
of cold start (the shortcut pays ~76 ms of that for the single plugin it has to
confirm).  ``auto_detect_lang`` is reached from
``app/commands/helpers/state.py::state_path`` on nearly every command, so that
import is paid to answer a question that a filesystem probe answers in under a
millisecond.

This dict is the checked-in answer, following the same trade as
``app/cli_support/lang_manifest.py`` (``LANG_NAMES``) and
``base/registry/catalog_entries.py`` (static ``DetectorMeta`` entries).

**Dispatch is unaffected.**  The table is consulted only when the registry is
still empty (the cold CLI path) *and* exactly one language's markers match the
project root; that single-match answer is the same answer the dynamic path
would return.  Zero or multiple matches fall through to ``load_all()`` and the
original file-count logic, and ``available_langs()`` / ``get_lang()`` still
resolve plugins for real.

Accuracy is enforced by ``test_lang_markers_matches_registry`` in
``amussis/tests/lang/common/``: adding or changing a plugin's
``detect_markers`` without updating this table fails CI.
"""

from __future__ import annotations

#: Language name -> ``tuple(LangConfig.detect_markers)``, exactly as registered.
#:
#: Must equal
#: ``{name: tuple(get_lang(name).detect_markers) for name in available_langs()}``.
#: Order within a tuple is significant: ``auto_detect_lang`` only uses the
#: presence/absence of a match, but the drift test pins the table verbatim so a
#: plugin edit is a visible diff here rather than a silent divergence.
LANG_MARKERS: dict[str, tuple[str, ...]] = {
    "bash": (),
    "clojure": ("deps.edn", "project.clj"),
    "csharp": ("global.json",),
    "cxx": ("CMakeLists.txt", "Makefile"),
    "dart": ("pubspec.yaml",),
    "elixir": ("mix.exs",),
    "erlang": ("rebar.config", "rebar.lock"),
    "fsharp": ("*.fsproj",),
    "gdscript": ("project.godot",),
    "go": ("go.mod",),
    "haskell": ("stack.yaml", "cabal.project"),
    "java": ("pom.xml", "build.gradle"),
    "javascript": ("package.json",),
    "julia": ("Project.toml", "JuliaProject.toml"),
    "kotlin": ("build.gradle.kts", "build.gradle"),
    "lua": (),
    "luau": (
        "*.project.json",
        "wally.toml",
        "rokit.toml",
        "aftman.toml",
        ".luaurc",
    ),
    "nim": ("*.nimble",),
    "ocaml": ("dune-project", "opam"),
    "perl": (),
    "php": ("composer.json",),
    "powershell": (),
    "python": ("pyproject.toml", "setup.py", "setup.cfg"),
    "r": ("DESCRIPTION", ".Rproj"),
    "ruby": ("Gemfile", "Rakefile", ".ruby-version", "*.gemspec"),
    "rust": ("Cargo.toml",),
    "scala": ("build.sbt",),
    "scss": ("_scss", ".stylelintrc"),
    "swift": ("Package.swift",),
    "typescript": ("package.json",),
    "zig": ("build.zig",),
}

__all__ = ["LANG_MARKERS"]
