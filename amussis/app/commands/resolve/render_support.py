"""Helper routines shared by resolve render output."""

from __future__ import annotations

from typing import TYPE_CHECKING

from amussis.base.exception_sets import ScanRequiredError
from amussis.base.output.terminal import colorize
from amussis.engine._state.schema import StateModel
from amussis.state_scoring import score_snapshot

if TYPE_CHECKING:
    from amussis.state_scoring import ScoreSnapshot


def score_snapshot_or_error(state: StateModel) -> ScoreSnapshot:
    """Return a full score snapshot or raise ScanRequiredError when unavailable."""
    snapshot = score_snapshot(state)
    if (
        snapshot.overall is None
        or snapshot.objective is None
        or snapshot.strict is None
        or snapshot.verified is None
    ):
        raise ScanRequiredError("Scores unavailable — run `amussis scan`.")
    return snapshot


def print_post_resolve_guidance(
    *,
    status: str,
    has_review_issues: bool,
    overall_delta: float,
) -> None:
    if has_review_issues and abs(overall_delta) < 0.05:
        print(
            colorize(
                "  Scores unchanged (review issues don't affect scores directly).",
                "yellow",
            )
        )
        print(
            colorize(
                "  Run `amussis review --prepare` to get updated assessment scores.",
                "dim",
            )
        )
        return
    if status == "fixed":
        print(
            colorize(
                "  Verified score updates after a scan confirms the issue disappeared.",
                "yellow",
            )
        )


__all__ = [
    "print_post_resolve_guidance",
    "score_snapshot_or_error",
]
