"""Subjective special-view rendering for show command.

``show subjective`` / ``show subjective_review`` are documented views (the
show guide advertises them), but neither pattern matches any detector scope:
review work lives under the ``review`` detector and assessment requests under
``subjective_review``, while the literal scope ``"subjective"`` matches
nothing (``scope_matches`` compares detectors exactly). Both views therefore
fell through to ``_render_no_matches`` and printed "No open issues matching:
subjective" even when open subjective work existed.

The views load matches with scope ``subjective_review`` (the detector every
assessment request carries) plus open ``review::`` findings that carry a
subjective ``detail.dimension``, then render through the normal issue
renderer, so the display never contradicts what the queue can serve.
"""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.config import target_strict_score_from_config
from amussis.base.output.terminal import colorize
from amussis.base.subjective_dimension_catalog import DISPLAY_NAMES
from amussis.base.subjective_dimensions_constants import normalize_dimension_name
from amussis.engine._state.schema import work_items_of
from amussis.engine.planning.scorecard_projection import dimension_cli_key

from .dimension_views import _render_subjective_views_guide
from .render import render_issues, show_subjective_followup
from .scope import load_matches, resolve_noise


def _subjective_dimension_keys(dim_scores: dict) -> set[str]:
    """Canonical keys a subjective review finding may name.

    ``dimension_scores`` keys are *display* names ("High elegance"), whose
    naive slug ("high_elegance") is not the catalog key
    ("high_level_elegance") for most of the catalog.  Canonical keys come from
    the catalog and from each stored row's ``dimension_key``; display spellings
    and their slugs stay as aliases so a finding written against an older
    display spelling still matches.
    """
    keys: set[str] = set(DISPLAY_NAMES)
    keys.update(normalize_dimension_name(display) for display in DISPLAY_NAMES.values())
    for name, data in dim_scores.items():
        if not isinstance(data, dict):
            continue
        meta = coerce_mapping(
            coerce_mapping(data.get("detectors")).get("subjective_assessment")
        )
        stored_key = meta.get("dimension_key")
        if isinstance(stored_key, str) and stored_key.strip():
            keys.add(normalize_dimension_name(stored_key))
        keys.add(dimension_cli_key(str(name)))
        keys.add(normalize_dimension_name(str(name)))
    return keys


def _open_subjective_review_ids(state: dict) -> list[str]:
    """Open ``review::`` findings that carry a subjective dimension detail.

    These are review work items on subjective dimensions — exactly what the
    ``subjective`` view claims to show but the literal scope cannot match.
    """
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    subjective_keys = _subjective_dimension_keys(dim_scores)
    issue_map = work_items_of(state) or coerce_mapping(state.get("issues"))
    matched: list[str] = []
    for issue_id, issue in (issue_map or {}).items():
        if not isinstance(issue, dict) or issue.get("status") != "open":
            continue
        if not str(issue_id).startswith("review::"):
            continue
        raw_dimension = str(coerce_mapping(issue.get("detail")).get("dimension", ""))
        dimension = normalize_dimension_name(raw_dimension)
        if not dimension:
            continue
        # ``detail.dimension`` is canonical snake_case for imported findings,
        # but a finding written with a display spelling is still this
        # dimension; ``dimension_cli_key`` resolves both catalog aliases.
        aliases = {dimension, dimension_cli_key(raw_dimension)}
        if dim_scores and not aliases & subjective_keys:
            continue
        matched.append(issue_id)
    return matched


def _print_subjective_dashboard(state: dict, config: dict) -> None:
    """No open subjective *work*: still show measured quality, never a dead literal.

    The old behaviour printed "No open issues matching: subjective" even when
    dimensions carried measurements. Keep the score/quality guidance; state
    only that there is no open subjective work in the queue.
    """
    print(
        colorize(
            "  No open subjective work "
            "(assessment requests appear when dimensions are unassessed or stale).",
            "green",
        )
    )
    show_subjective_followup(state, target_strict_score_from_config(config))


def _show_subjective_view(state: dict, config: dict, lowered: str) -> None:
    """Render the ``show subjective`` / ``show subjective_review`` view."""
    matches = load_matches(
        state, scope="subjective_review", status_filter="open", chronic=False
    )
    if lowered == "subjective":
        # The wider view also surfaces open review findings on subjective
        # dimensions; the narrow view shows only the assessment requests.
        by_id = {item.get("id"): item for item in matches}
        for issue_id in _open_subjective_review_ids(state):
            if issue_id not in by_id:
                extra = load_matches(
                    state, scope=issue_id, status_filter="open", chronic=False
                )
                matches.extend(extra)
                by_id.update({item.get("id"): item for item in extra})

    if not matches:
        _print_subjective_dashboard(state, config)
        _render_subjective_views_guide(
            type("Entity", (), {"kind": "special_view", "pattern": lowered})()
        )
        return

    (
        surfaced_matches,
        hidden_by_detector,
        noise_budget,
        global_noise_budget,
        budget_warning,
    ) = resolve_noise(config, matches, no_budget=True)

    render_issues(
        surfaced_matches,
        pattern=lowered,
        status_filter="open",
        show_code=False,
        top=20,
        hidden_by_detector=hidden_by_detector,
        hidden_total=sum(hidden_by_detector.values()),
        noise_budget=noise_budget,
        global_noise_budget=global_noise_budget,
        budget_warning=budget_warning,
        total_matches=len(matches),
    )
    _render_subjective_views_guide(
        type("Entity", (), {"kind": "special_view", "pattern": lowered})()
    )


__all__ = ["_show_subjective_view"]
