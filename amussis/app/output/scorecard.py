"""Scorecard badge image generator — produces a visual health summary PNG."""

from __future__ import annotations

import importlib
import io
import logging
import os
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.config import ConfigView
from amussis.base.config.schema import CONFIG_SCHEMA
from amussis.engine.scorecard.dimensions import (
    collapse_elegance_dimensions,
    is_unassessed_subjective_placeholder,
    limit_scorecard_dimensions,
    prepare_scorecard_dimensions,
    resolve_scorecard_lang,
)
from amussis.app.output.scorecard_parts.meta import (
    resolve_package_version,
    resolve_project_name,
)
from amussis.app.output.scorecard_parts.theme import (
    SCALE,
    fmt_score,
    load_font,
    score_color,
)
from amussis.base.discovery.file_paths import atomic_write_bytes
from amussis.base.discovery.paths import get_project_root
from amussis.engine.state_api import partial_scope_qualification
from amussis.state_score_snapshot import (
    incomplete_scope_qualification,
    measured_score_snapshot,
)

logger = logging.getLogger(__name__)


def generate_scorecard(state: dict, output_path: str | Path) -> Path:
    """Render a landscape scorecard PNG from scan state. Returns the output path."""
    output_path = Path(output_path)
    _refuse_symlinked_badge_path(output_path)
    importlib.import_module("PIL.Image")
    scorecard_draw_mod = importlib.import_module("amussis.app.output.scorecard_parts.draw")

    scores = measured_score_snapshot(state)
    project_name = resolve_project_name(get_project_root())
    package_version = resolve_package_version(
        get_project_root(),
        version_getter=importlib_metadata.version,
        package_not_found_error=importlib_metadata.PackageNotFoundError,
    )

    active_dims = prepare_scorecard_dimensions(state)
    unassessed_count = _count_unassessed_dimensions(state)
    created = state.get("created") if isinstance(state, dict) else None
    scan_date = (
        created[:10]
        if isinstance(created, str) and len(created) >= 10
        else None
    )
    img = scorecard_draw_mod.format_scorecard(
        scores,
        active_dims,
        project_name,
        package_version,
        resolve_scorecard_lang(state),
        _scorecard_scope_warning(state),
        scan_date,
        unassessed_count=unassessed_count,
    )

    _refuse_symlinked_badge_path(output_path)
    buffer = io.BytesIO()
    img.save(buffer, "PNG", optimize=True)
    atomic_write_bytes(output_path, buffer.getvalue(), durable=True)
    return output_path


def _count_unassessed_dimensions(state: dict) -> int:
    """Count subjective dimensions with no evidence yet (excluded from the table)."""

    dimensions = state.get("dimension_scores") if isinstance(state, dict) else None
    if not isinstance(dimensions, dict):
        return 0
    return sum(
        1
        for data in dimensions.values()
        if isinstance(data, dict) and is_unassessed_subjective_placeholder(data)
    )


def _find_symlinked_badge_component(output_path: Path, project_root: Path) -> Path | None:
    """Return the badge path or ancestor a badge write must not follow, if any.

    The final component is always judged: a repository can ship
    ``scorecard.png`` as a link, and the default badge path lands exactly
    there. Parents are judged up to (excluding) the project root, so a
    shipped ``badges/`` link cannot redirect an operator-configured
    ``badges/score.png`` outside the tree either. Judgement is lexical
    (``is_symlink`` never follows), and the project root itself is the
    operator's anchor, not the repository's, so it is not judged.
    """
    if output_path.is_symlink():
        return output_path
    try:
        dest = Path(os.path.abspath(str(output_path)))
        stop = Path(os.path.abspath(str(project_root)))
    except OSError:
        return None
    if stop != dest and stop not in dest.parents:
        return None
    node = dest.parent
    while node != stop and stop in node.parents:
        if node.is_symlink():
            return node
        node = node.parent
    return None


def _refuse_symlinked_badge_path(output_path: Path) -> None:
    """Raise before a badge write that would follow a repository symlink.

    The rename door below already replaces a final-component link instead of
    writing through it, but silently swapping a shipped link for a PNG would
    still rewrite the operator's tree through an attacker-chosen name, and a
    symlinked parent directory would redirect the whole write outside the
    project. Refusing loudly (log + exception naming the link) keeps both
    closed; the scan caller reports the failure as a badge error and, for a
    default badge, still exits 0.
    """
    link = _find_symlinked_badge_component(output_path, get_project_root())
    if link is None:
        return
    logger.warning("Refusing to write scorecard badge through symlink: %s", link)
    raise OSError(
        f"Refusing to write scorecard badge through symlink: {link} "
        "(not following symlinks; remove the link or use --badge-path)"
    )


def _badge_generation_disabled(args, config: ConfigView | None) -> bool:
    """Return whether CLI, config, or environment disables badge generation."""
    if getattr(args, "no_badge", False):
        return True
    if config is not None and not config.get("generate_scorecard", True):
        # Raw read, not typed: the schema fallback would turn malformed falsy
        # values (None/0) back into the default True and wrongly enable.
        return True
    return os.environ.get("AMUSSIS_NO_BADGE", "").lower() in (
        "1",
        "true",
        "yes",
    )


def _configured_badge_path(config: ConfigView | None) -> Any:
    # Raw read, not typed: the schema fallback would mask a malformed persisted
    # path (e.g. numeric) that must fail resolution as a TypeError below.
    return config.get("badge_path") if config is not None else None


def _explicit_configured_badge_path(
    configured_badge_path: Any, default_badge_path: Any,
) -> Any:
    if configured_badge_path and configured_badge_path != default_badge_path:
        return configured_badge_path
    return None


def _select_badge_path_str(
    args, config: ConfigView | None, default_badge_path: Any,
) -> Any:
    configured_badge_path = _configured_badge_path(config)
    explicit_config_path = _explicit_configured_badge_path(
        configured_badge_path, default_badge_path
    )
    return (
        getattr(args, "badge_path", None)
        or explicit_config_path
        or os.environ.get("AMUSSIS_BADGE_PATH")
        or configured_badge_path
        or default_badge_path
    )


def _resolve_badge_path(path_str: Any) -> Path:
    path = Path(path_str)
    is_root_anchored = bool(path.root)
    if not path.is_absolute() and not is_root_anchored:
        path = get_project_root() / path
    return path


def get_badge_config(args, config: ConfigView | None = None) -> tuple[Path | None, bool]:
    """Resolve badge output path and whether badge generation is disabled.

    Returns (output_path, disabled). Path precedence: the CLI ``--badge-path``,
    then a **non-default** configured ``badge_path``, then
    ``AMUSSIS_BADGE_PATH``, then the configured value (which ``load_config``
    fills with the schema default). A configured value equal to the default is
    "unset", not an operator choice: ranking it above the env var made the env
    var unable to move the output.
    """
    if _badge_generation_disabled(args, config):
        return None, True

    default_badge_path = CONFIG_SCHEMA["badge_path"].default
    path_str = _select_badge_path_str(args, config, default_badge_path)
    return _resolve_badge_path(path_str), False


def _scorecard_scope_warning(state: dict) -> str | None:
    """Warning line for ignore-suppression or partial-scope measurement.

    A dimension fed by incomplete potentials is measured on a scoped or
    otherwise incomplete basis; the badge must say so beside its numbers
    instead of presenting them as a complete project measurement.
    """
    warnings: list[str] = []
    ignore = _scorecard_ignore_warning(state)
    if ignore:
        warnings.append(ignore)
    qualification = incomplete_scope_qualification(state)
    if qualification:
        warnings.append(f"Partial scope: {qualification}.")
    else:
        partial = partial_scope_qualification(state)
        if partial:
            warnings.append(f"Partial scope: {partial}.")
    return " · ".join(warnings) if warnings else None


def _scorecard_ignore_warning(state: dict) -> str | None:
    """Return an ignore-suppression warning line for scorecard context."""
    info = coerce_mapping(state.get("ignore_integrity")) if isinstance(state, dict) else {}
    ignored = int(info.get("ignored", 0) or 0)
    if ignored <= 0:
        return None

    suppressed_pct = float(info.get("suppressed_pct", 0.0) or 0.0)
    rounded = round(suppressed_pct)
    level = "high" if suppressed_pct >= 50 else "moderate"
    return (
        f"Ignore suppression is {rounded}% ({level}) "
        f"across {ignored} issues."
    )


__all__ = [
    "SCALE",
    "collapse_elegance_dimensions",
    "fmt_score",
    "limit_scorecard_dimensions",
    "load_font",
    "resolve_scorecard_lang",
    "score_color",
    "generate_scorecard",
    "get_badge_config",
    "prepare_scorecard_dimensions",
]
