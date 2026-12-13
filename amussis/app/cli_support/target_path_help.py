"""Help text for the ``--path`` option shared by every target-taking command.

A missing ``--path`` is filled by ``cli._resolve_default_path`` (one call site,
``cli.main``, and it runs for every command)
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

SOURCE_DIR_FAMILIES: dict[str, tuple[str, ...]] = {
    "src": ("gdscript", "javascript", "luau", "rust", "typescript"),
    "lib": ("dart", "ruby"),
    "R": ("r",),
}

_FAMILY_TEXT = ", ".join(
    f"{src} for {'/'.join(langs)}" for src, langs in sorted(SOURCE_DIR_FAMILIES.items())
)

TARGET_PATH_HELP = (
    "Directory to scan (default: <project root>/<language source dir> — the "
    f"project root itself for most languages, and {_FAMILY_TEXT})"
)

REVIEW_PATH_HELP = (
    "Directory to scan (default: the path the last scan used, else <project "
    "root>/<language source dir> — the project root itself for most languages)"
)

# ``skill install --path`` names an install directory, not a scan target: it
# is exempt from ``cli._resolve_default_path`` like ``plugins``, so neither
# scan-target constant above can truthfully prefix its help. It gets its own
# shared constant for the same one-source-of-truth reason.
SKILL_PATH_HELP = (
    "Harness skills directory to install the skill document into "
    "(default: the first existing harness skills directory, else "
    ".agents/skills; wins over detection)"
)

__all__ = [
    "REVIEW_PATH_HELP",
    "SKILL_PATH_HELP",
    "SOURCE_DIR_FAMILIES",
    "TARGET_PATH_HELP",
]
