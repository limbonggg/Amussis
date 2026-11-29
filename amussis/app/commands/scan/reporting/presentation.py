"""Scan reporting: score breakdown, delta helpers, and detector progress."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_percent
from amussis.base.output.terminal import format_score_delta, safe_display
from amussis.base.rounding import display_delta, display_score
from amussis.engine._scoring.policy.core import (
    MECHANICAL_WEIGHT_FRACTION,
    SUBJECTIVE_WEIGHT_FRACTION,
)
from amussis.engine._state.schema import StateModel, work_items_of

# ---------------------------------------------------------------------------
# Protocol stubs for dependency-injected modules
# ---------------------------------------------------------------------------


class _StateMod(Protocol):
    def path_scoped_issues(
        self, issues: dict[str, dict[str, Any]], scan_path: Any
    ) -> dict[str, dict[str, Any]]: ...


class _NarrativeMod(Protocol):
    STRUCTURAL_MERGE: frozenset[str]


class _RegistryMod(Protocol):
    DETECTORS: dict[str, Any]

    def display_order(self) -> list[str]: ...


# ---------------------------------------------------------------------------
# Breakdown helpers (from scan_reporting_breakdown)
# ---------------------------------------------------------------------------


def dimension_bar(score: float, *, colorize_fn, bar_len: int = 15) -> str:
    """Render a score bar consistent with scan detector bars.

    The bar is a picture of the number the cell beside it prints, so every
    decision — fill width and both colour bands — reads the *displayed* score.
    A stored 92.96 prints "93.0%" via ``format_percent_cell``; the raw ``>= 93``
    check failed and drew a *yellow* bar for a score its own caption calls
    93.0.
    """
    score = display_score(score)
    filled = max(0, min(bar_len, round(score / 100 * bar_len)))
    if score >= 98:
        return colorize_fn("█" * bar_len, "green")
    if score >= 93:
        return colorize_fn("█" * filled, "green") + colorize_fn(
            "░" * (bar_len - filled), "dim"
        )
    return colorize_fn("█" * filled, "yellow") + colorize_fn(
        "░" * (bar_len - filled), "dim"
    )


def _score_split_text(
    *,
    mech_frac: float,
    subj_frac: float,
    subj_avg: float | None,
) -> tuple[str, str]:
    """Return ``(split_text, mode)`` for the engine's pool blend.

    ``mode`` is ``"objective-only"``, ``"subjective-only"`` or ``"blended"``.
    The pools are dynamic: a project with no assessed subjective dimension
    has no subjective pool at all and scores 100% mechanical, and a project
    with no mechanical weight left scores 100% subjective.  The text is the
    exact split the live ``Score recipe`` line prints, so every surface that
    renders it says what the recipe says.
    """
    if subj_avg is None or subj_frac <= 0.0:
        return "100% mechanical", "objective-only"
    if mech_frac <= 0.0:
        return "100% subjective", "subjective-only"
    return (
        f"{mech_frac * 100:.0f}% mechanical + {subj_frac * 100:.0f}% subjective",
        "blended",
    )


def _configured_split_text() -> str:
    """The engine's configured pool budget, read from the scoring policy.

    Used when a state carries no dimension scores: there is no measured split
    to report, and the configured budget is the last true thing the engine can
    say about its own model.  The numbers come from the policy constants, so
    they cannot drift from the engine that enforces them.
    """
    return (
        f"{MECHANICAL_WEIGHT_FRACTION * 100:.0f}% mechanical + "
        f"{SUBJECTIVE_WEIGHT_FRACTION * 100:.0f}% subjective"
    )


def _print_score_recipe(
    *,
    colorize_fn,
    mech_frac: float,
    subj_frac: float,
    mech_avg: float | None,
    subj_avg: float | None,
) -> None:
    recipe_lines = [
        line.strip()
        for line in _score_recipe_lines(
            mech_frac=mech_frac,
            subj_frac=subj_frac,
            mech_avg=mech_avg,
            subj_avg=subj_avg,
        )
        if isinstance(line, str) and line.strip()
    ]
    if not recipe_lines:
        return

    _, mode = _score_split_text(
        mech_frac=mech_frac,
        subj_frac=subj_frac,
        subj_avg=subj_avg,
    )
    label = "  Score recipe:"
    if mode == "objective-only":
        label = "  Score recipe (objective-only):"
    elif mode == "subjective-only":
        label = "  Score recipe (subjective-only):"

    print(colorize_fn(label, "dim"))
    for recipe_line in recipe_lines:
        print(colorize_fn(f"    {recipe_line}", "dim"))


def _score_recipe_lines(
    *,
    mech_frac: float,
    subj_frac: float,
    mech_avg: float | None,
    subj_avg: float | None,
) -> list[str]:
    # A pool average is a weighted mean of dimension scores, not a persisted
    # score, so it arrives unrounded: a mechanical pool averaging
    # 99.958333 printed "100.0%" for a pool with findings still open. One
    # display rounding here covers every branch below.
    mech_disp = None if mech_avg is None else display_score(mech_avg)
    subj_disp = None if subj_avg is None else display_score(subj_avg)
    split, mode = _score_split_text(
        mech_frac=mech_frac,
        subj_frac=subj_frac,
        subj_avg=subj_avg,
    )
    if mode == "objective-only":
        lines = [f"overall = {split}"]
        # An unreadable average is omitted, not printed as 0.0% or 100.0%.
        if mech_disp is not None:
            lines.append(f"Mechanical pool average: {mech_disp:.1f}%")
        return lines
    if mode == "subjective-only":
        return [
            f"overall = {split}",
            f"Subjective pool average: {subj_disp:.1f}%",
        ]
    # An unreadable mechanical average says so instead of raising: the split
    # is the claim this line makes, and the average is only a caption.
    mech_text = "n/a" if mech_disp is None else f"{mech_disp:.1f}%"
    return [
        f"overall = {split}",
        f"Pool averages: mechanical {mech_text} · subjective {subj_disp:.1f}%",
    ]


def score_split_for_state(
    state: StateModel | None,
    *,
    scoring_mod,
    dim_scores: dict | None = None,
) -> tuple[str, str]:
    """Return ``(split_text, mode)`` for the run this state describes.

    The split is read from the same breakdown the live ``Score recipe`` line
    is built from, so the two can never disagree: an objective-only project
    says "100% mechanical" here and prints ``Score recipe (objective-only)``
    there.  A state with no dimension scores has no measured split at all —
    the engine's configured budget is reported instead, read from the scoring
    policy's own constants.

    ``mode`` is ``"objective-only"``, ``"subjective-only"``, ``"blended"`` or
    ``"unmeasured"``.
    """
    if not dim_scores:
        if state is None:
            return _configured_split_text(), "unmeasured"
        dim_scores = coerce_mapping(state.get("dimension_scores"))
    if not dim_scores:
        return _configured_split_text(), "unmeasured"

    breakdown = scoring_mod.compute_health_breakdown(dim_scores)
    mech_frac = float(breakdown.get("mechanical_fraction", 1.0) or 0.0)
    subj_frac = float(breakdown.get("subjective_fraction", 0.0) or 0.0)
    subj_avg_raw = breakdown.get("subjective_avg")
    subj_avg = float(subj_avg_raw) if isinstance(subj_avg_raw, int | float) else None
    return _score_split_text(
        mech_frac=mech_frac,
        subj_frac=subj_frac,
        subj_avg=subj_avg,
    )


def score_guide_lines(
    state: StateModel | None,
    *,
    scoring_mod,
    dim_scores: dict | None = None,
) -> list[str]:
    """The score guide for the run this state describes.

    The guide used to claim a fixed ``25% mechanical + 75% subjective`` split
    that the engine does not implement: the pools are dynamic, and a project
    with no assessed subjective dimension scores 100% mechanical.  The split
    line is now derived from the same breakdown the live ``Score recipe``
    line prints, so the guide cannot contradict the run it describes.

    The four score types and the wontfix semantics stay: they describe the
    model, not this run.
    """
    split, mode = score_split_for_state(
        state,
        scoring_mod=scoring_mod,
        dim_scores=dim_scores,
    )
    lines = [
        f"overall  = {split} (lenient — ignores wontfix)",
        "objective = mechanical detectors only (no subjective review)",
        "strict   = like overall, but wontfix counts against you  <-- your north star",
        "verified = strict, but only credits scan-verified fixes",
    ]
    if mode == "objective-only":
        lines.append(
            "this run: no subjective dimension assessed — the subjective pool is empty"
        )
    elif mode == "subjective-only":
        lines.append(
            "this run: no mechanical weight left — the overall score is the subjective pool"
        )
    elif mode == "unmeasured":
        lines.append(
            "this run: no dimension scores measured — showing the engine's configured budget"
        )
    return lines


def _sorted_weighted_drags(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    drags = [
        entry
        for entry in entries
        if float(entry.get("overall_drag", 0.0) or 0.0) > 0.01
    ]
    return sorted(
        drags,
        key=lambda entry: -float(entry.get("overall_drag", 0.0) or 0.0),
    )


def _detector_progress_bar(*, pct: float, open_count: int, bar_len: int, colorize_fn) -> str:
    filled = round(pct / 100 * bar_len)
    if pct >= 100.0:
        return colorize_fn("█" * bar_len, "green")
    if open_count <= 2:
        return colorize_fn("█" * filled, "green") + colorize_fn(
            "░" * (bar_len - filled), "dim"
        )
    return colorize_fn("█" * filled, "yellow") + colorize_fn(
        "░" * (bar_len - filled), "dim"
    )


def _dimension_delta_entry(
    name: str,
    previous: dict[str, Any],
    current: dict[str, Any],
) -> tuple[str, float, float, float, float, float, float] | None:
    """One "Moved" row, or ``None`` when the dimension did not move.

    ``previous`` comes from the *persisted* pre-scan state, so either side can
    carry a string, ``null``, or a container. A non-number has no delta; the
    subtraction raised ``TypeError`` and aborted the scan after it had already
    persisted its results, and the ``100`` default silently reported a corrupt
    prior score as a perfect one.

    Every value the row carries is the one the reader sees: the endpoints go
    through ``display_score`` and the deltas through ``display_delta``, so the
    printed change is reproducible from the printed pair. The old ``abs(raw) <
    0.1`` gate hid a real step (``92.94 → 93.03`` displays ``92.9 → 93.0``, a
    visible ``+0.1`` the row never mentioned) and showed an invisible one (a
    stored ``+0.06`` printed as ``(+0.1)`` beside two identical ``99.9``
    endpoints). A row is dropped only when *both* channels display no change.
    """
    old_score_raw = coerce_number(previous.get("score"))
    new_score_raw = coerce_number(current.get("score"))
    if old_score_raw is None or new_score_raw is None:
        return None
    old_strict_raw = coerce_number(previous.get("strict"))
    new_strict_raw = coerce_number(current.get("strict"))
    if old_strict_raw is None:
        old_strict_raw = old_score_raw
    if new_strict_raw is None:
        new_strict_raw = new_score_raw
    old_score = display_score(old_score_raw)
    new_score = display_score(new_score_raw)
    old_strict = display_score(old_strict_raw)
    new_strict = display_score(new_strict_raw)
    delta = display_delta(new_score_raw, old_score_raw)
    strict_delta = display_delta(new_strict_raw, old_strict_raw)
    if delta == 0.0 and strict_delta == 0.0:
        return None
    return (
        name,
        old_score,
        new_score,
        delta,
        old_strict,
        new_strict,
        strict_delta,
    )


def _format_strict_delta(
    *,
    old_strict: float,
    new_strict: float,
    colorize_fn,
) -> str:
    """The strict tail of a "Moved" row, empty when the channel did not move.

    One formatter is both the gate and the string: the delta it prints is
    derived from the same two endpoints it sits between, so the label can
    never announce a change the numbers deny.
    """
    delta_str, _color = format_score_delta(new_strict, old_strict)
    if not delta_str:
        return ""
    return colorize_fn(
        f"  strict: {old_strict:.1f}→{new_strict:.1f}%{delta_str}",
        "dim",
    )


def show_score_model_breakdown(
    state: StateModel,
    *,
    scoring_mod,
    colorize_fn,
    dim_scores: dict[str, Any] | None = None,
) -> None:
    """Show score recipe and weighted drags."""
    if dim_scores is None:
        dim_scores = coerce_mapping(state.get("dimension_scores"))
    if not dim_scores:
        return

    breakdown = scoring_mod.compute_health_breakdown(dim_scores)
    mech_frac = float(breakdown.get("mechanical_fraction", 1.0) or 0.0)
    subj_frac = float(breakdown.get("subjective_fraction", 0.0) or 0.0)
    # ``0.0 or 100.0`` printed a perfect mechanical pool for a pool that
    # averaged 0.0 — the "zero that scores clean" this module exists to avoid.
    mech_avg = coerce_number(breakdown.get("mechanical_avg"))
    subj_avg_raw = breakdown.get("subjective_avg")
    subj_avg = float(subj_avg_raw) if isinstance(subj_avg_raw, int | float) else None
    entries = [
        entry for entry in breakdown.get("entries", []) if isinstance(entry, dict)
    ]
    if not entries:
        return

    _print_score_recipe(
        colorize_fn=colorize_fn,
        mech_frac=mech_frac,
        subj_frac=subj_frac,
        mech_avg=mech_avg,
        subj_avg=subj_avg,
    )
    drags = _sorted_weighted_drags(entries)
    if drags:
        print(colorize_fn("    Biggest weighted drags:", "dim"))
        for entry in drags[:5]:
            name = str(entry.get("name", "unknown"))
            # The drag and the pool share are point estimates of what fixing the
            # dimension would gain, not a persisted score, so they keep their
            # own precision. The score beside them IS the persisted score, and
            # must display like every other copy of it.
            score = display_score(float(entry.get("score", 0.0) or 0.0))
            drag = float(entry.get("overall_drag", 0.0) or 0.0)
            pool = str(entry.get("pool", "unknown"))
            pool_share = float(entry.get("pool_share", 0.0) or 0.0) * 100
            print(
                colorize_fn(
                    f"      - {safe_display(name, limit=0)}: -{drag:.2f} pts "
                    f"(score {score:.1f}%, {pool_share:.1f}% of {pool} pool)",
                    "dim",
                )
            )
    print()


def show_dimension_deltas(
    prev: dict[str, Any],
    current: dict[str, Any],
    *,
    scoring_mod,
    colorize_fn,
) -> None:
    """Show which dimensions changed between scans (health and strict)."""
    moved = []
    for dim in scoring_mod.DIMENSIONS:
        p = prev.get(dim.name, {})
        n = current.get(dim.name, {})
        if not p or not n:
            continue
        entry = _dimension_delta_entry(dim.name, p, n)
        if entry is not None:
            moved.append(entry)

    if not moved:
        return

    print(colorize_fn("  Moved:", "dim"))

    for name, old, new, _delta, old_s, new_s, _s_delta in sorted(
        moved, key=lambda item: item[3]
    ):
        # One formatter for both channels: the delta string and its colour come
        # from the same two endpoints the row prints. A row whose health channel
        # did not move shows no health delta — it is here because strict moved.
        delta_str, color = format_score_delta(new, old)
        strict_str = _format_strict_delta(
            old_strict=old_s,
            new_strict=new_s,
            colorize_fn=colorize_fn,
        )
        print(
            colorize_fn(f"    {name:<22} {old:.1f}% → {new:.1f}%{delta_str}", color)
            + strict_str
        )
    print()


def _dimension_hint(
    name: str,
    *,
    static_names: set[str],
    mechanical_hints: dict[str, str],
) -> str:
    if name in static_names:
        return mechanical_hints.get(name, "run `amussis show` for details")
    return "run `amussis review --prepare` to assess (see skill doc for review workflow)"


def show_low_dimension_hints(
    dim_scores: dict[str, Any],
    *,
    scoring_mod,
    colorize_fn,
) -> None:
    """Show actionable hints for dimensions below 50%."""
    static_names = {dim.name for dim in scoring_mod.DIMENSIONS}

    mechanical_hints = {
        "File health": "run `amussis show structural` — split large files",
        "Code quality": "run `amussis show smells` — fix code smells",
        "Duplication": "run `amussis show dupes` — deduplicate functions",
        "Test health": "run `amussis show test_coverage` — review coverage gaps (fix code issues first, tests later)",
        "Security": "run `amussis show security` — fix security issues",
    }

    low = []
    for name, data in dim_scores.items():
        # A persisted ``"x"`` raised TypeError on the comparison; an
        # out-of-domain value cannot be ranked either. Both mean "no ranking",
        # which is what an absent row already meant (nothing to flag).
        strict_raw = coerce_percent(data.get("strict", data.get("score")))
        if strict_raw is None:
            continue
        # The ranking is on the score the reader sees, not the stored float:
        # a 49.96 that displays as 50.0 is not below the bar, and listing it
        # made the section contradict its own threshold.
        strict = display_score(strict_raw)
        if strict >= 50:
            continue
        low.append((
            name,
            strict,
            _dimension_hint(
                name,
                static_names=static_names,
                mechanical_hints=mechanical_hints,
            ),
        ))

    if not low:
        return

    low.sort(key=lambda item: item[1])
    print(colorize_fn("  Needs attention:", "yellow"))
    for name, score, hint in low:
        # Whole percent, truncated: ``:.0f`` turned a displayed 49.9 into "50%",
        # a number that reads as passing the bar the row was listed for failing.
        # Truncation can only understate the score, never mint the 100 the
        # display layer exists to prevent.
        print(
            colorize_fn(
                f"    {safe_display(name, limit=0)} ({int(score)}%) — {hint}", "yellow"
            )
        )
    print()


# ---------------------------------------------------------------------------
# Detector progress (from scan_reporting_progress)
# ---------------------------------------------------------------------------


def _collect_detector_progress(issues: dict[str, dict[str, Any]], *, narrative_mod) -> dict[str, dict[str, int]]:
    by_detector: dict[str, dict[str, int]] = {}
    for issue in issues.values():
        detector = issue.get("detector", "unknown")
        if detector in narrative_mod.STRUCTURAL_MERGE:
            detector = "structural"
        counts = by_detector.setdefault(detector, {"open": 0, "total": 0})
        counts["total"] += 1
        if issue["status"] == "open":
            counts["open"] += 1
    return by_detector


def _sorted_detector_progress(
    by_detector: dict[str, dict[str, int]],
    *,
    registry_mod: _RegistryMod,
) -> list[tuple[str, dict[str, int]]]:
    detector_order = [
        registry_mod.DETECTORS[d].display
        for d in registry_mod.display_order()
        if d in registry_mod.DETECTORS
    ]
    order_map = {display: i for i, display in enumerate(detector_order)}
    return sorted(
        by_detector.items(),
        key=lambda item: order_map.get(item[0], 99),
    )


def _render_detector_progress_row(
    detector: str,
    data: dict[str, int],
    *,
    bar_len: int,
    colorize_fn,
) -> str:
    total = data["total"]
    open_count = data["open"]
    addressed = total - open_count
    # A display-time ratio, not a persisted score — which is exactly the case
    # ``base.rounding`` was moved into ``base`` for: 9997 of 10000 addressed is
    # ``round(...)`` 100, so the row read "100% ... 3 open". One decimal, so the
    # percentage and the open count beside it tell the same story.
    pct = display_score(addressed / total * 100) if total else 100.0
    bar = _detector_progress_bar(
        pct=pct,
        open_count=open_count,
        bar_len=bar_len,
        colorize_fn=colorize_fn,
    )
    det_label = detector.replace("_", " ").ljust(18)
    open_str = (
        colorize_fn(f"{open_count:3d} open", "yellow")
        if open_count > 0
        else colorize_fn("  ✓", "green")
    )
    return (
        f"  {det_label} {bar} {pct:5.1f}%  {open_str}  "
        f"{colorize_fn(f'/ {total}', 'dim')}"
    )


def show_detector_progress(
    state: StateModel,
    *,
    state_mod: _StateMod,
    narrative_mod: _NarrativeMod,
    registry_mod: _RegistryMod,
    colorize_fn: Callable[[str, str], str],
) -> None:
    """Show per-detector progress bars."""
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    issues = state_mod.path_scoped_issues(work_items, state.get("scan_path"))
    if not issues:
        return

    by_detector = _collect_detector_progress(issues, narrative_mod=narrative_mod)
    sorted_dets = _sorted_detector_progress(by_detector, registry_mod=registry_mod)

    print(colorize_fn("  Detector progress (open issues by detector):", "dim"))
    print(colorize_fn("  " + "─" * 50, "dim"))
    bar_len = 15
    for detector, data in sorted_dets:
        print(_render_detector_progress_row(
            detector,
            data,
            bar_len=bar_len,
            colorize_fn=colorize_fn,
        )
        )

    print()


__all__ = [
    "dimension_bar",
    "score_guide_lines",
    "score_split_for_state",
    "show_dimension_deltas",
    "show_detector_progress",
    "show_low_dimension_hints",
    "show_score_model_breakdown",
]
