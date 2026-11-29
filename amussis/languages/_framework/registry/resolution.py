"""Config instantiation and public language resolution helpers."""

from __future__ import annotations

from pathlib import Path

from . import state
from ..base.types import LangConfig
from ..contract_validation import validate_lang_contract
from .discovery import load_all, load_single_plugin, user_plugins_present
from .lang_markers import LANG_MARKERS


_MARKER_GLOB_CHARS = ("*", "?", "[")


def make_lang_config(name: str, cfg_cls: type) -> LangConfig:
    """Instantiate and validate a language config."""
    try:
        cfg = cfg_cls()
    except (TypeError, ValueError, AttributeError, RuntimeError, OSError) as ex:
        raise ValueError(
            f"Failed to instantiate language config '{name}': {ex}"
        ) from ex
    validate_lang_contract(name, cfg)
    return cfg


def get_lang(name: str) -> LangConfig:
    """Get a language config by name.

    All plugins (full and generic) store LangConfig instances in the registry.
    Test doubles that store plain classes are instantiated on demand as a fallback.
    """
    if not state.is_registered(name):
        load_all()
    if not state.is_registered(name):
        available = ", ".join(sorted(state.all_keys()))
        raise ValueError(f"Unknown language: {name!r}. Available: {available}")
    obj = state.get(name)
    if isinstance(obj, LangConfig):
        return obj
    return make_lang_config(name, obj)  # fallback for test doubles


def auto_detect_lang(project_root: Path) -> str | None:
    """Auto-detect language from project files.

    When multiple config files are present (e.g. package.json + pyproject.toml),
    counts actual source files to pick the dominant language instead of relying
    on first-match ordering.

    Cold path: while the registry is still empty, a project whose root matches
    exactly one language's markers is answered from the static
    :data:`~.lang_markers.LANG_MARKERS` table without importing any plugin.
    The shortcut is only taken when the answer is provably the same as the
    dynamic path's — see :func:`_static_marker_match` — and is skipped whenever
    the registry is already populated, so an explicit registration always wins.
    Zero or multiple matches (which need ``file_finder`` counts, or which could
    be a test-double registry) still go through ``load_all()``.
    """
    if not state.all_keys():
        static_match = _static_marker_match(project_root)
        if static_match is not None:
            return static_match

    load_all()
    candidates: list[str] = []
    configs: dict[str, LangConfig] = {}

    for lang_name, obj in state.all_items():
        cfg = obj if isinstance(obj, LangConfig) else make_lang_config(lang_name, obj)
        configs[lang_name] = cfg
        markers = getattr(cfg, "detect_markers", []) or []
        if markers and any(_detect_marker_exists(project_root, marker) for marker in markers):
            candidates.append(lang_name)

    if not candidates:
        # Marker-less fallback: pick language with most source files.
        best, best_count = None, 0
        for lang_name in sorted(configs):
            count = len(configs[lang_name].file_finder(project_root))
            if count > best_count:
                best, best_count = lang_name, count
        return best if best_count > 0 else None

    if len(candidates) == 1:
        return candidates[0]

    # Multiple candidates: choose language with most source files.  Sorted so
    # the answer depends on the candidate set, not on the order the plugins
    # happened to be imported in — the static shortcut registers its match
    # before ``load_all`` runs, which would otherwise promote that language
    # ahead of equally-weighted rivals for the rest of the process.
    #
    # Zero everywhere is not a tie to be broken: every candidate was claimed by
    # a marker alone, so no candidate has any evidence behind it and naming the
    # alphabetically first one would report a language for a project nothing
    # was found in (``package.json`` alone would answer "javascript").  The
    # marker-less branch above refuses on the same evidence, and ``scan`` needs
    # the same refusal here — a language it never found files for yields a
    # clean score for code it never looked at.
    best, best_count = None, 0
    for lang_name in sorted(candidates):
        count = len(configs[lang_name].file_finder(project_root))
        if count > best_count:
            best, best_count = lang_name, count
    return best if best_count > 0 else None


def _detect_marker_exists(project_root: Path, marker: str) -> bool:
    marker_text = str(marker).strip()
    if not marker_text:
        return False

    # Fast path for literal markers.
    if (project_root / marker_text).exists():
        return True

    # Wildcard markers (for example "*.fsproj") are matched at project root.
    if any(ch in marker_text for ch in _MARKER_GLOB_CHARS):
        return any(project_root.glob(marker_text))
    return False

def _static_marker_match(project_root: Path) -> str | None:
    """Return the single language whose static markers match *project_root*.

    ``None`` means "not decisive": zero matches (a marker-less project), more
    than one (several languages claim the same file, e.g. ``package.json`` for
    both javascript and typescript), a single match whose plugin does not
    actually load, or user plugins in the active or scanned root.  Every one of
    those falls through to the plugin-loaded path.
    """
    # Two roots matter, for different reasons.  ``load_all`` executes the
    # *active* root's plugins, so one there can change the answer and must
    # decline the shortcut.  A plugin in the scanned root is not executed by
    # the dynamic path, but the scan may later run from that root, so it
    # declines too: a shortcut may cost speed, never an answer.
    if user_plugins_present() or user_plugins_present(project_root):
        return None

    matches = [
        lang_name
        for lang_name, markers in LANG_MARKERS.items()
        if any(_detect_marker_exists(project_root, marker) for marker in markers)
    ]
    if len(matches) != 1:
        return None

    lang_name = matches[0]
    # The static table cannot see a plugin that is present but broken, and the
    # dynamic path treats such a language as unavailable: ``load_all`` records
    # the failure and leaves it unregistered, so the marker-less fallback (or
    # another claimant) decides instead.  The shortcut may therefore only
    # answer with a plugin that really loads — one import, not thirty-one.
    if not load_single_plugin(lang_name):
        return None
    return lang_name

def available_langs() -> list[str]:
    """Return list of registered language names."""
    load_all()
    return sorted(state.all_keys())


__all__ = [
    "auto_detect_lang",
    "available_langs",
    "get_lang",
    "make_lang_config",
]
