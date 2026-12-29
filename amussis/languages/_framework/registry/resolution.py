"""Config instantiation and public language resolution helpers."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple, cast

from . import state
from ..base.types import LangConfig
from ..contract_validation import validate_lang_contract
from .discovery import load_all, load_single_plugin, user_plugins_present
from .lang_markers import LANG_MARKERS


_MARKER_GLOB_CHARS = ("*", "?", "[")
# Compiler config that JavaScript projects keep too: its presence alone does
# not prove TypeScript sources, so the static shortcut defers it to the
# dynamic path, which counts sources.
_SOURCE_DEPENDENT_MARKERS = frozenset({"tsconfig.json"})


def make_lang_config(name: str, cfg_cls: type) -> LangConfig:
    """Instantiate and validate a language config.

    Raises:
        ValueError: if the config class cannot be instantiated, or the
            instance fails :func:`validate_lang_contract` validation.
    """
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

    Side effect: this is not a read-only lookup. On a registry miss it calls
    ``load_all()``, which imports and registers every built-in language plugin
    and, when the operator trusts them, executes ``.amussis/plugins/*.py`` —
    so a first call mutates the global language registry and can run
    repository-provided plugin code.

    Raises:
        ValueError: if *name* is not a registered language after loading.
    """
    if not state.is_registered(name):
        load_all()
    if not state.is_registered(name):
        available = ", ".join(sorted(state.all_keys()))
        raise ValueError(f"Unknown language: {name!r}. Available: {available}")
    obj: object = state.get(name)
    if isinstance(obj, LangConfig):
        return obj
    if obj is None:
        raise ValueError(f"Unknown language: {name!r}")
    return make_lang_config(name, cast(type, obj))


def _file_count(cfg: LangConfig, project_root: Path) -> int:
    """Count discoverable files when the language provides a finder."""
    finder = cfg.file_finder
    return len(finder(project_root)) if finder is not None else 0


def auto_detect_lang(
    project_root: Path, *, read_only: bool = False
) -> str | None:
    """Auto-detect language from project files.

    ``read_only`` keeps plugin discovery from creating or migrating
    ``config.json`` while the user-plugin trust gate runs.

    When multiple config files are present (e.g. package.json + pyproject.toml),
    source-file counts pick the dominant language instead of first-match
    ordering. A language matching a source-dependent marker no other candidate
    matches (tsconfig.json for TypeScript) wins only as a tie-break: it is
    preferred when its source count ties the best non-specific candidate, but
    never overrides a larger source population.

    Cold path: while the registry is still empty, a project whose root matches
    exactly one language's markers is answered from the static
    :data:`~.lang_markers.LANG_MARKERS` table without importing any plugin.
    The shortcut is only taken when the answer is provably the same as the
    dynamic path's — see :func:`_static_marker_match` — and is skipped whenever
    the registry is already populated, so an explicit registration always wins.
    Zero or multiple matches (which need ``file_finder`` counts, or which could
    be a test-double registry) still go through ``load_all()``.
    """
    static_match = _cold_static_match(project_root, read_only=read_only)
    if static_match is not None:
        return static_match

    load_all(read_only=read_only)
    candidates, configs, found_markers = _marker_candidates(project_root)

    if not candidates:
        return _markerless_language(configs, project_root)
    if len(candidates) == 1:
        return _single_candidate_language(
            candidates[0], configs, found_markers, project_root
        )
    return _multi_candidate_language(
        candidates, configs, found_markers, project_root
    )


def _cold_static_match(project_root: Path, *, read_only: bool) -> str | None:
    """Return the static-table answer on a cold registry, if decisive."""
    if read_only or state.all_keys():
        return None
    return _static_marker_match(project_root)


def _marker_candidates(
    project_root: Path,
) -> tuple[list[str], dict[str, LangConfig], dict[str, set[str]]]:
    """Load registered configs and collect the root markers each one finds."""
    candidates: list[str] = []
    configs: dict[str, LangConfig] = {}
    found_markers: dict[str, set[str]] = {}
    for lang_name, obj in state.all_items():
        cfg = obj if isinstance(obj, LangConfig) else make_lang_config(lang_name, obj)
        configs[lang_name] = cfg
        markers = getattr(cfg, "detect_markers", []) or []
        found = {
            marker for marker in markers if _detect_marker_exists(project_root, marker)
        }
        if found:
            candidates.append(lang_name)
            found_markers[lang_name] = found
    return candidates, configs, found_markers


def _markerless_language(
    configs: dict[str, LangConfig], project_root: Path
) -> str | None:
    """Pick the language with the most sources when no marker matched."""
    best, best_count = _best_source_language(configs, project_root)
    return best if best_count > 0 else None


def _single_candidate_language(
    only: str,
    configs: dict[str, LangConfig],
    found_markers: dict[str, set[str]],
    project_root: Path,
) -> str | None:
    """Resolve the answer when exactly one language matched root markers."""
    only_count = _file_count(configs[only], project_root)
    source_dependent = found_markers.get(only, set()) <= _SOURCE_DEPENDENT_MARKERS
    if only_count > 0 and not source_dependent:
        return only
    best, best_count = _best_source_language(configs, project_root, exclude=only)
    if only_count > 0:
        if source_dependent and best_count > only_count:
            return best
        return only
    if best_count > 0:
        return best
    # No language has sources at all. A marker that does not prove sources
    # (tsconfig.json) is not a project on its own; a source-independent
    # marker (pyproject.toml) is kept so the scan refusal can name it and
    # the marker files that selected it.
    if source_dependent:
        return None
    return only


def _marker_claims(found_markers: dict[str, set[str]]) -> dict[str, int]:
    """Count how many candidate languages claim each matched marker."""
    claims: dict[str, int] = {}
    for markers in found_markers.values():
        for marker in markers:
            claims[marker] = claims.get(marker, 0) + 1
    return claims


def _specific_candidates(
    candidates: list[str],
    file_counts: dict[str, int],
    found_markers: dict[str, set[str]],
    marker_claims: dict[str, int],
) -> set[str]:
    """Candidates with sources and a uniquely-claimed source-dependent marker."""
    return {
        lang_name
        for lang_name in candidates
        if file_counts[lang_name] > 0
        and any(
            marker in _SOURCE_DEPENDENT_MARKERS
            and marker_claims[marker] == 1
            for marker in found_markers[lang_name]
        )
    }


class _CandidateScore(NamedTuple):
    lang_name: str
    source_count: int


def _should_replace_winner(
    candidate: _CandidateScore,
    winner: _CandidateScore | None,
    specific: set[str],
) -> bool:
    """Apply source-count ordering with the source-dependent tie-break."""
    winner_count = winner.source_count if winner is not None else 0
    if candidate.source_count > winner_count:
        return True
    if candidate.source_count != winner_count:
        return False
    return candidate.lang_name in specific and (
        winner is None or winner.lang_name not in specific
    )


def _dominant_candidate(
    candidates: list[str],
    file_counts: dict[str, int],
    specific: set[str],
) -> str | None:
    """Pick the candidate with the most sources, ties broken by specificity."""
    winner: _CandidateScore | None = None
    for lang_name in sorted(candidates):
        count = file_counts[lang_name]
        if count <= 0:
            continue
        candidate = _CandidateScore(lang_name, count)
        if _should_replace_winner(candidate, winner, specific):
            winner = candidate
    return winner.lang_name if winner is not None else None


def _multi_candidate_language(
    candidates: list[str],
    configs: dict[str, LangConfig],
    found_markers: dict[str, set[str]],
    project_root: Path,
) -> str | None:
    """Resolve the answer when several languages matched root markers."""
    file_counts = {
        lang_name: _file_count(configs[lang_name], project_root)
        for lang_name in candidates
    }
    specific = _specific_candidates(
        candidates,
        file_counts,
        found_markers,
        _marker_claims(found_markers),
    )
    return _dominant_candidate(candidates, file_counts, specific)


def _best_source_language(
    configs: dict[str, LangConfig], project_root: Path, *, exclude: str | None = None
) -> tuple[str | None, int]:
    best, best_count = None, 0
    for lang_name in sorted(configs):
        if lang_name == exclude:
            continue
        count = _file_count(configs[lang_name], project_root)
        if count > best_count:
            best, best_count = lang_name, count
    return best, best_count


def _detect_marker_exists(project_root: Path, marker: str) -> bool:
    marker_text = str(marker).strip()
    if not marker_text:
        return False

    if (project_root / marker_text).exists():
        return True

    if any(ch in marker_text for ch in _MARKER_GLOB_CHARS):
        return any(project_root.glob(marker_text))
    return False


def _has_user_plugin_context(project_root: Path) -> bool:
    return user_plugins_present() or user_plugins_present(project_root)


def _has_source_dependent_marker(project_root: Path) -> bool:
    return any(
        _detect_marker_exists(project_root, marker)
        for marker in _SOURCE_DEPENDENT_MARKERS
    )


def _static_matching_languages(project_root: Path) -> list[str]:
    return [
        lang_name
        for lang_name, markers in LANG_MARKERS.items()
        if any(
            _detect_marker_exists(project_root, marker) for marker in markers
        )
    ]


def _static_language_usable(lang_name: str, project_root: Path) -> bool:
    if not load_single_plugin(lang_name):
        return False
    cfg = state.get(lang_name)
    return cfg is not None and _file_count(cfg, project_root) > 0


def _static_marker_match(project_root: Path) -> str | None:
    """Return the single language whose static markers match *project_root*.

    ``None`` means "not decisive": zero matches (a marker-less project), more
    than one (several languages claim the same file, e.g. ``package.json`` for
    both javascript and typescript), a source-dependent marker present at the
    root (it can change the dynamic answer), a single match whose plugin does
    not actually load or finds no matching source file, or user plugins in the
    active or scanned root.  Every one of those falls through to the
    plugin-loaded path.
    """
    if _has_user_plugin_context(project_root):
        return None
    if _has_source_dependent_marker(project_root):
        return None
    matches = _static_matching_languages(project_root)
    if len(matches) != 1:
        return None
    lang_name = matches[0]
    if not _static_language_usable(lang_name, project_root):
        return None
    return lang_name

def available_langs(*, read_only: bool = False) -> list[str]:
    """Return list of registered language names.

    Side effect: calls ``load_all()``, so a first call imports every built-in
    plugin and can execute trusted ``.amussis/plugins/*.py`` files.  With
    ``read_only`` the user-plugin trust gate never creates or migrates
    ``config.json``.
    """
    load_all(read_only=read_only)
    return sorted(state.all_keys())


__all__ = [
    "auto_detect_lang",
    "available_langs",
    "get_lang",
    "make_lang_config",
]
