"""Scorecard badge image generator — produces a visual health summary PNG."""

from __future__ import annotations

import importlib
import io
import logging
import os
from importlib import metadata as importlib_metadata
from pathlib import Path

from amussis.base.coercions import coerce_mapping
from amussis.base.config.schema import CONFIG_SCHEMA
from amussis.engine.planning.scorecard_dimensions import (
    collapse_elegance_dimensions,
    limit_scorecard_dimensions,
    prepare_scorecard_dimensions,
    resolve_scorecard_lang,
)
from amussis.app.output.scorecard_parts.meta import (
    resolve_package_version,
    resolve_project_name,
)
from amussis.app.output.scorecard_parts.theme import (
    ACCENT,
    BG,
    BG_ROW_ALT,
    BG_SCORE,
    BG_TABLE,
    BORDER,
    DIM,
    FRAME,
    SCALE,
    TEXT,
    fmt_score,
    load_font,
    scale,
    score_color,
)
from amussis.base.discovery.file_paths import atomic_write_bytes
from amussis.base.discovery.paths import get_project_root
from amussis.state_scoring import score_snapshot

logger = logging.getLogger(__name__)


def generate_scorecard(state: dict, output_path: str | Path) -> Path:
    """Render a landscape scorecard PNG from scan state. Returns the output path."""
    output_path = Path(output_path)
    # Fail fast before the render (and before the optional PIL import): a
    # shipped link is refused the same way with or without Pillow installed.
    _refuse_symlinked_badge_path(output_path)
    image_mod = importlib.import_module("PIL.Image")  # deferred: optional dependency
    image_draw_mod = importlib.import_module("PIL.ImageDraw")  # deferred: optional dependency
    scorecard_draw_mod = importlib.import_module("amussis.app.output.scorecard_parts.draw")  # deferred: depends on PIL

    scores = score_snapshot(state)
    main_score = scores.overall or 0
    strict_score = scores.strict or 0

    project_name = resolve_project_name(get_project_root())
    package_version = resolve_package_version(
        get_project_root(),
        version_getter=importlib_metadata.version,
        package_not_found_error=importlib_metadata.PackageNotFoundError,
    )

    # Layout — landscape (wide), File health first
    active_dims = prepare_scorecard_dimensions(state)
    row_count = len(active_dims)
    row_h = scale(20)
    width = scale(780)
    divider_x = scale(260)
    frame_inset = scale(5)

    cols = 2
    rows_per_col = (row_count + cols - 1) // cols
    table_content_h = scale(14) + scale(4) + scale(6) + rows_per_col * row_h
    content_h = max(table_content_h + scale(28), scale(150))
    height = scale(12) + content_h

    img = image_mod.new("RGB", (width, height), BG)
    draw = image_draw_mod.Draw(img)

    # Double frame
    draw.rectangle((0, 0, width - 1, height - 1), outline=FRAME, width=scale(2))
    draw.rectangle(
        (frame_inset, frame_inset, width - frame_inset - 1, height - frame_inset - 1),
        outline=BORDER,
        width=1,
    )

    content_top = frame_inset + scale(1)
    content_bot = height - frame_inset - scale(1)
    content_mid_y = (content_top + content_bot) // 2

    # Left panel: title + score + project name
    scorecard_draw_mod.draw_left_panel(
        draw,
        main_score,
        strict_score,
        project_name,
        package_version,
        lp_left=frame_inset + scale(11),
        lp_right=divider_x - scale(11),
        lp_top=content_top + scale(4),
        lp_bot=content_bot - scale(4),
    )

    # Vertical divider with ornament
    scorecard_draw_mod.draw_vert_rule_with_ornament(
        draw,
        divider_x,
        content_top + scale(12),
        content_bot - scale(12),
        content_mid_y,
        BORDER,
        ACCENT,
    )

    # Right panel: dimension table
    scorecard_draw_mod.draw_right_panel(
        draw,
        active_dims,
        row_h,
        table_x1=divider_x + scale(11),
        table_x2=width - frame_inset - scale(11),
        table_top=content_top + scale(4),
        table_bot=content_bot - scale(4),
    )
    # Re-check after the render: cheap, and closes a link planted mid-render.
    _refuse_symlinked_badge_path(output_path)
    buffer = io.BytesIO()
    # Same encoder, same arguments as the old direct save, so the bytes for a
    # given state are unchanged; only the delivery path differs (memory first,
    # then an atomic rename that can never write through a symlink).
    img.save(buffer, "PNG", optimize=True)
    atomic_write_bytes(output_path, buffer.getvalue(), durable=True)
    return output_path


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
        # An explicit absolute path outside the project: only the final
        # component is judged. Parents out there are the operator's
        # filesystem, not the scanned tree.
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


def get_badge_config(args, config: dict | None = None) -> tuple[Path | None, bool]:
    """Resolve badge output path and whether badge generation is disabled.

    Returns (output_path, disabled). Path precedence: the CLI ``--badge-path``,
    then a **non-default** configured ``badge_path``, then
    ``AMUSSIS_BADGE_PATH``, then the configured value (which ``load_config``
    fills with the schema default). A configured value equal to the default is
    "unset", not an operator choice: ranking it above the env var made the env
    var unable to move the output.
    """
    cfg = config or {}
    disabled = getattr(args, "no_badge", False)
    if not disabled:
        disabled = not cfg.get("generate_scorecard", True)
    if not disabled:
        disabled = os.environ.get("AMUSSIS_NO_BADGE", "").lower() in (
            "1",
            "true",
            "yes",
        )
    if disabled:
        return None, True

    default_badge_path = CONFIG_SCHEMA["badge_path"].default
    configured_badge_path = cfg.get("badge_path")
    explicit_config_path = (
        configured_badge_path
        if configured_badge_path and configured_badge_path != default_badge_path
        else None
    )
    path_str = (
        getattr(args, "badge_path", None)
        or explicit_config_path
        or os.environ.get("AMUSSIS_BADGE_PATH")
        or configured_badge_path
        or default_badge_path
    )
    path = Path(path_str)
    # On Windows, "/tmp/foo.png" is root-anchored but drive-relative.
    # Treat any rooted path as user-intended absolute-like input.
    is_root_anchored = bool(path.root)
    if not path.is_absolute() and not is_root_anchored:
        path = get_project_root() / path
    return path, False


def _scorecard_ignore_warning(state: dict) -> str | None:
    """Return an ignore-suppression warning line for scorecard context."""
    info = coerce_mapping(state.get("ignore_integrity")) if isinstance(state, dict) else {}
    if not isinstance(info, dict):
        return None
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
    "ACCENT",
    "BG",
    "BG_ROW_ALT",
    "BG_SCORE",
    "BG_TABLE",
    "BORDER",
    "DIM",
    "FRAME",
    "SCALE",
    "TEXT",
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
