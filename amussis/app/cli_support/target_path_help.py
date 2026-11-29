"""Help text for the ``--path`` option shared by every target-taking command.

A missing ``--path`` is filled by ``cli._resolve_default_path`` (one call site,
``cli.main``, and it runs for every command except ``setup`` / ``update-skill``)
with ``get_default_scan_path`` = ``<project root> / (lang.default_src or "src")``.
The result therefore depends on the resolved language, and for most languages it
IS the project root: 23 of the 31 registered languages declare ``default_src="."``
and ``Path(root) / Path(".")`` normalises back to ``root``.  Observed on real
fixtures, both readings are live::

    python fixture (pkg/mod.py, no src/)  ->  <root>
    rust   fixture (main.rs, no src/)     ->  <root>/src

Seven parsers used to spell all of this "auto-detected project root", which is
right for 23 languages and wrong for 8, and the wording survived because a
defaulted path that fails is a refusal, not a crash.  The families below are the
single source of truth for the help text; ``test_path_help_families_match_registry``
pins them to the live registry so a language changing its ``default_src`` updates
the help instead of quietly making it false.
"""

from __future__ import annotations

#: ``default_src`` -> the languages that declare it.  ``"."`` (the project root
#: itself) is the common case and is described in prose rather than enumerated.
SOURCE_DIR_FAMILIES: dict[str, tuple[str, ...]] = {
    "src": ("gdscript", "javascript", "luau", "rust", "typescript"),
    "lib": ("dart", "ruby"),
    "R": ("r",),
}

_FAMILY_TEXT = ", ".join(
    f"{src} for {'/'.join(langs)}" for src, langs in sorted(SOURCE_DIR_FAMILIES.items())
)

#: For ``scan``, ``detect``, ``tree``, ``zone``, ``autofix``, ``viz``.
TARGET_PATH_HELP = (
    "Directory to scan (default: <project root>/<language source dir> — the "
    f"project root itself for most languages, and {_FAMILY_TEXT})"
)

#: ``review`` alone reuses the previous scan's scope, so a bare invocation can
#: target a different tree than a bare ``scan`` in the same checkout.
REVIEW_PATH_HELP = (
    "Directory to scan (default: the path the last scan used, else <project "
    "root>/<language source dir> — the project root itself for most languages)"
)

__all__ = ["REVIEW_PATH_HELP", "SOURCE_DIR_FAMILIES", "TARGET_PATH_HELP"]
