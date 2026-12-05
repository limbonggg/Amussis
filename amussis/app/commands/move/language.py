"""Language detection and move-module loading for the move command."""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

from amussis.app.commands.helpers.dynamic_loaders import (
    load_language_move_module as load_dynamic_language_move_module,
)
from amussis.languages import framework as lang_mod
from amussis.app.commands.helpers.lang import load_lang_config_metadata, resolve_lang


def _build_ext_to_lang_map() -> dict[str, str]:
    """Build extension→language map from registered language configs."""
    ext_map: dict[str, str] = {}
    for lang_name in lang_mod.available_langs():
        cfg = load_lang_config_metadata(lang_name)
        if cfg is None:
            continue
        for ext in cfg.extensions:
            ext_map.setdefault(ext, lang_name)
    return ext_map


class _ExtToLangMapCache:
    """Extension→language map that follows the live language registry.

    ``lru_cache(maxsize=1)`` froze the map at first use, so a language
    registered later stayed invisible for the rest of the process. The key is
    the registered language set, so a new registration rebuilds the map; the
    explicit ``cache_clear`` remains for tests that reset the registry.
    """

    def __init__(self) -> None:
        self._langs: tuple[str, ...] | None = None
        self._map: dict[str, str] = {}

    def __call__(self) -> dict[str, str]:
        langs = tuple(lang_mod.available_langs())
        if langs != self._langs:
            self._map = _build_ext_to_lang_map()
            self._langs = langs
        return self._map

    def cache_clear(self) -> None:
        self._langs = None
        self._map = {}


_ext_to_lang_map = _ExtToLangMapCache()


def detect_lang_from_ext(source: str) -> str | None:
    """Detect language from file extension."""
    ext = Path(source).suffix
    return _ext_to_lang_map().get(ext)


def detect_lang_from_dir(source_dir: str) -> str | None:
    """Detect language from files in a directory."""
    source_path = Path(source_dir)
    for filepath in source_path.rglob("*"):
        if filepath.is_file():
            lang = detect_lang_from_ext(str(filepath))
            if lang:
                return lang
    return None


def resolve_lang_for_file_move(source_abs: str, args: object) -> str | None:
    """Resolve language for a single-file move operation.

    Explicit ``--lang`` takes priority. Otherwise, infer from file extension and
    finally fall back to generic language resolution.
    """
    explicit_lang = getattr(args, "lang", None)
    if explicit_lang:
        lang = resolve_lang(args)
        if lang:
            return lang.name

    lang_name = detect_lang_from_ext(source_abs)
    if not lang_name:
        lang = resolve_lang(args)
        if lang:
            lang_name = lang.name
    return lang_name


def supported_ext_hint() -> str:
    """Return a display string for known source extensions."""
    exts = ", ".join(sorted(_ext_to_lang_map()))
    return exts or "<none>"


def load_lang_move_module(lang_name: str) -> ModuleType:
    """Load language-specific move helpers from ``lang/<name>/move.py``.

    Falls back to the shared scaffold move module when a language does not
    provide its own ``move.py``.
    """
    return load_dynamic_language_move_module(lang_name)


def resolve_move_verify_hint(move_mod: ModuleType) -> str:
    """Return a move-module verification hint."""
    get_verify_hint = getattr(move_mod, "get_verify_hint", None)
    if callable(get_verify_hint):
        hint = get_verify_hint()
        if isinstance(hint, str):
            return hint.strip()
    return ""


__all__ = [
    "detect_lang_from_dir",
    "detect_lang_from_ext",
    "load_lang_move_module",
    "resolve_move_verify_hint",
    "resolve_lang_for_file_move",
    "supported_ext_hint",
]
