"""Additional detector catalog entries (split to keep modules bounded)."""

from __future__ import annotations

from .catalog_models import DetectorMeta

MORE_DETECTORS: dict[str, DetectorMeta] = {
    "satd": DetectorMeta(
        "satd",
        "satd",
        "Code quality",
        "manual_fix",
        "resolve self-admitted technical debt markers or document why they remain",
        auto_queue=True,
        tier=4,
    ),
    "review": DetectorMeta(
        "review",
        "design review",
        "Test health",
        "refactor",
        "address design quality issues from AI code review",
    ),
    "subjective_review": DetectorMeta(
        "subjective_review",
        "subjective review",
        "Test health",
        "manual_fix",
        "run `amussis review --prepare` to evaluate files against quality dimensions",
        tier=4,
    ),
    "cppcheck_issue": DetectorMeta(
        "cppcheck_issue",
        "cppcheck",
        "Code quality",
        "manual_fix",
        "fix cppcheck diagnostics or justify narrow suppressions close to the code",
        tier=2,
    ),
}

__all__ = ["MORE_DETECTORS"]
