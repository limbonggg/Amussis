"""Language-resolution helpers for command modules."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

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


def load_lang_config(lang_name: str):
    """Load one language config with explicit broken-plugin signaling."""
    try:
        return lang_api.get_lang(lang_name)
    except ValueError as exc:
        # ``get_lang`` raises ValueError both for an unknown name and for a
        # plugin whose config fails to instantiate or validate.  Registration
        # validates before storing, so a broken plugin is left UNREGISTERED and
        # ``load_all`` records the failure under the plugin's module key.  The
        # load-error table therefore tells the two apart: a recorded failure is
        # an install defect the caller cannot fix by changing the invocation
        # (exit 1); otherwise the name is simply not one we support (exit 2).
        load_errors = lang_api.registry_state.get_load_errors()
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
            raise LangResolutionError(
                f"Language plugin '{lang_name}' failed to load: {plugin_error}",
                exit_code=EXIT_FAILURE,
            ) from exc
        # ``get_lang`` already ends its ValueError with the available-name
        # list; repeating it in the hint printed the same names twice.
        raise LangResolutionError(
            f"{exc}\n  Hint: use --lang to select manually."
        ) from exc
    except (ImportError, TypeError, AttributeError) as exc:
        raise LangResolutionError(
            f"Language plugin '{lang_name}' failed to load: {exc}",
            exit_code=EXIT_FAILURE,
        ) from exc


def load_lang_config_metadata(lang_name: str) -> LangConfig | None:
    """Load language metadata, isolating broken plugins from unrelated commands."""
    try:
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


def _lang_config_markers() -> tuple[str, ...]:
    """Collect current root marker files from language plugins + fallbacks."""
    markers = set(EXTRA_ROOT_MARKERS)

    for lang_name in lang_api.available_langs():
        cfg = load_lang_config_metadata(lang_name)
        if cfg is None:
            continue
        for marker in getattr(cfg, "detect_markers", []) or []:
            if not isinstance(marker, str):
                continue
            cleaned = marker.strip()
            if cleaned:
                markers.add(cleaned)
    return tuple(sorted(markers))


def resolve_detection_root(
    args: object,
    *,
    project_root: Path | None = None,
    marker_provider: Callable[[], tuple[str, ...]] | None = None,
) -> Path:
    """Best root to auto-detect language from."""
    marker_provider = marker_provider or _lang_config_markers
    project_root_path = Path(
        project_root if project_root is not None else get_project_root()
    ).resolve()

    raw_path = getattr(args, "path", None)
    if not raw_path:
        return project_root_path

    # Only the walk below consults markers.  Resolving them costs a full
    # ``load_all()`` (~160 ms cold, measured: every plugin imported for its
    # ``detect_markers``), and the common case -- no ``--path`` -- discards the
    # result, so collect them after the early return rather than before it.
    markers = marker_provider()

    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = project_root_path / candidate
    candidate = candidate.resolve()
    if not candidate.exists():
        # A nonexistent target has no parent fallback to offer: ``Path('/x').parent``
        # is ``/``, and probing ``/`` walks the whole filesystem (minutes on WSL
        # /mnt mounts) before the command's own ``--path`` validation ever gets
        # to raise the clean "must point to an existing directory" error.
        # Detect from the project root instead — it is the state root the
        # command falls back to anyway, and the target check still runs later.
        return project_root_path
    candidate_root = candidate if candidate.is_dir() else candidate.parent

    probe_roots = (candidate_root, *candidate_root.parents)
    if candidate_root.is_relative_to(project_root_path):
        project_root_index = probe_roots.index(project_root_path)
        probe_roots = probe_roots[: project_root_index + 1]

    for probe_root in probe_roots:
        if any((probe_root / marker).exists() for marker in markers):
            return probe_root
        if probe_root == project_root_path or (probe_root / ".git").exists():
            break
    return candidate_root


def auto_detect_lang_name(args: object) -> str | None:
    """Auto-detect language using the most relevant root for this command."""
    root = resolve_detection_root(args)
    detected = lang_api.auto_detect_lang(root)
    if detected is None and root != get_project_root():
        detected = lang_api.auto_detect_lang(get_project_root())
    return detected


def resolve_lang(args: object) -> LangConfig | None:
    """Resolve language config from args, with auto-detection fallback."""
    lang_name = getattr(args, "lang", None)
    if lang_name is None:
        lang_name = auto_detect_lang_name(args)
    if lang_name is None:
        return None
    return load_lang_config(lang_name)


def resolve_lang_settings(config: dict, lang: LangConfig) -> dict[str, object]:
    """Resolve persisted per-language settings from config.languages.<lang>."""
    if not isinstance(config, dict):
        return lang.normalize_settings({})
    languages = config.get("languages", {})
    if not isinstance(languages, dict):
        return lang.normalize_settings({})
    raw = languages.get(lang.name, {})
    return lang.normalize_settings(raw if isinstance(raw, dict) else {})
