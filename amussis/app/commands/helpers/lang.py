"""Language-resolution helpers for command modules."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.config import ConfigView
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, EXIT_FAILURE, EXIT_USAGE
from amussis.languages import framework as lang_api

if TYPE_CHECKING:
    from amussis.languages.framework import LangConfig


logger = logging.getLogger(__name__)


class LangResolutionError(CommandError):
    """Raised when language resolution fails with a user-facing message.

    Inherits from ``CommandError`` so the CLI top-level uses the standard
    command error path (formatted message + non-zero exit code) instead of
    bypassing the command error hierarchy.

    The exit code distinguishes the two causes: an unknown ``--lang`` is bad
    invocation input (``EXIT_USAGE``), while a registered plugin whose config
    fails to instantiate or validate is an install defect the caller cannot fix
    by changing the invocation (``EXIT_FAILURE``).
    """

    def __init__(self, message: str, *, exit_code: int = EXIT_USAGE) -> None:
        self.message = message
        super().__init__(message, exit_code=exit_code)


def load_language_plugins_read_only() -> None:
    """Load language plugins with read-only config access for scoring.

    Read-only commands recompute scores from stored evidence, so they need the
    same detector metadata and scoring policies a scan registers.  User-plugin
    discovery still runs, but its trust gate reads config read-only: a missing
    ``config.json`` is never created or migrated, while operator-approved user
    plugins remain eligible exactly as on a writable load.
    """
    lang_api.load_all(read_only=True)


def _lang_resolution_error(lang_name: str, exc: ValueError) -> LangResolutionError:
    load_errors = lang_api.get_load_errors()
    plugin_error = next(
        (
            load_errors[key]
            for key in (
                f".{lang_name}",
                f".plugin_{lang_name}",
                f"user:{lang_name}.py",
            )
            if key in load_errors
        ),
        None,
    )
    if plugin_error is not None:
        return LangResolutionError(
            f"Language plugin '{lang_name}' failed to load: {plugin_error}",
            exit_code=EXIT_FAILURE,
        )
    return LangResolutionError(
        f"{exc}\n  Hint: use --lang to select manually."
    )


def load_lang_config(lang_name: str):
    """Load one language config with explicit broken-plugin signaling."""
    try:
        return lang_api.get_lang(lang_name)
    except ValueError as exc:
        raise _lang_resolution_error(lang_name, exc) from exc
    except (ImportError, TypeError, AttributeError) as exc:
        raise LangResolutionError(
            f"Language plugin '{lang_name}' failed to load: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc


def load_lang_config_read_only(lang_name: str) -> LangConfig:
    """Load one language config using read-only plugin discovery."""
    load_language_plugins_read_only()
    registered = {name for name, _cfg in lang_api.all_items()}
    if lang_name not in registered:
        available = ", ".join(sorted(registered))
        raise _lang_resolution_error(
            lang_name,
            ValueError(
                f"Unknown language: {lang_name!r}. Available: {available}"
            ),
        )
    return load_lang_config(lang_name)


def load_lang_config_metadata(
    lang_name: str, *, read_only: bool = False
) -> LangConfig | None:
    """Load language metadata, isolating broken plugins from unrelated commands."""
    try:
        if read_only:
            return load_lang_config_read_only(lang_name)
        return load_lang_config(lang_name)
    except LangResolutionError as exc:
        logger.warning("Skipping broken language plugin metadata for %s: %s", lang_name, exc)
        return None


EXTRA_ROOT_MARKERS = (
    "package.json",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "go.mod",
    "Cargo.toml",
)


def _lang_config_markers(*, read_only: bool = False) -> tuple[str, ...]:
    """Collect current root marker files from language plugins + fallbacks."""
    markers = set(EXTRA_ROOT_MARKERS)

    if read_only:
        load_language_plugins_read_only()
        lang_names = sorted(name for name, _cfg in lang_api.all_items())
    else:
        lang_names = lang_api.available_langs()
    for lang_name in lang_names:
        cfg = load_lang_config_metadata(lang_name, read_only=read_only)
        if cfg is None:
            continue
        for marker in getattr(cfg, "detect_markers", []) or []:
            if not isinstance(marker, str):
                continue
            cleaned = marker.strip()
            if cleaned:
                markers.add(cleaned)
    return tuple(sorted(markers))


def _resolve_candidate_root(raw_path: Any, project_root_path: Path) -> Path | None:
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = project_root_path / candidate
    candidate = candidate.resolve()
    if not candidate.exists():
        return None
    return candidate if candidate.is_dir() else candidate.parent


def _probe_roots(
    candidate_root: Path, project_root_path: Path
) -> tuple[Path, ...]:
    probe_roots = (candidate_root, *candidate_root.parents)
    if not candidate_root.is_relative_to(project_root_path):
        return probe_roots
    project_root_index = probe_roots.index(project_root_path)
    return probe_roots[: project_root_index + 1]


def _find_marker_root(
    probe_roots: tuple[Path, ...],
    project_root_path: Path,
    markers: tuple[str, ...],
) -> Path | None:
    for probe_root in probe_roots:
        if any((probe_root / marker).exists() for marker in markers):
            return probe_root
        if probe_root == project_root_path or (probe_root / ".git").exists():
            break
    return None


def resolve_detection_root(
    args: object,
    *,
    project_root: Path | None = None,
    marker_provider: Callable[[], tuple[str, ...]] | None = None,
    read_only: bool = False,
) -> Path:
    """Best root to auto-detect language from."""
    marker_provider = marker_provider or (
        lambda: _lang_config_markers(read_only=read_only)
    )
    project_root_path = Path(
        project_root if project_root is not None else get_project_root()
    ).resolve()

    raw_path = getattr(args, "path", None)
    if not raw_path:
        return project_root_path

    markers = marker_provider()
    candidate_root = _resolve_candidate_root(raw_path, project_root_path)
    if candidate_root is None:
        return project_root_path

    probe_roots = _probe_roots(candidate_root, project_root_path)
    marker_root = _find_marker_root(probe_roots, project_root_path, markers)
    return marker_root if marker_root is not None else candidate_root


def auto_detect_lang_name(
    args: object, *, read_only: bool = False
) -> str | None:
    """Auto-detect language using the most relevant root for this command."""
    root = resolve_detection_root(args, read_only=read_only)
    detected = lang_api.auto_detect_lang(root, read_only=read_only)
    if detected is None and root != get_project_root():
        detected = lang_api.auto_detect_lang(
            get_project_root(), read_only=read_only
        )
    return detected


def resolve_lang(
    args: object, *, read_only: bool = False
) -> LangConfig | None:
    """Resolve language config from args, with auto-detection fallback."""
    lang_name = getattr(args, "lang", None)
    if lang_name is None:
        lang_name = auto_detect_lang_name(args, read_only=read_only)
    if lang_name is None:
        return None
    if read_only:
        return load_lang_config_read_only(lang_name)
    return load_lang_config(lang_name)


def resolve_lang_settings(config: ConfigView, lang: LangConfig) -> dict[str, object]:
    """Resolve persisted per-language settings from config.languages.<lang>."""
    languages = config.languages
    raw = languages.get(lang.name, {})
    return lang.normalize_settings(raw if isinstance(raw, dict) else {})
