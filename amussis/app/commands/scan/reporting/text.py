"""Text templates for scan reporting output."""

from __future__ import annotations

from textwrap import dedent


def build_workflow_guide(attest_example: str, *, score_split: str | None = None) -> str:
    """Render the scan workflow guide with current attestation text.

    ``score_split`` is the mechanical/subjective split the engine used for the
    run being reported (e.g. ``"100% mechanical"``).  The guide used to assert
    a fixed ``25% mechanical + 75% subjective`` that the engine does not
    implement: the pools are dynamic, and a project with no assessed
    subjective dimension scores 100% mechanical.  When the split is unknown the
    guide stops asserting one and points at the run's own ``Score recipe``
    line instead.
    """
    if score_split:
        overall = f"{score_split}. Lenient — wontfix doesn't count against you."
    else:
        overall = (
            "The mechanical/subjective split adapts to what has been reviewed — "
            "this run's `Score recipe` line states it. Lenient — wontfix "
            "doesn't count against you."
        )
    return dedent(
        f"""
        ## Workflow Guide

        Work the two loops: **outer** (scan → score → at target? → rescan) and
        **inner** (plan → fix next → update plan → repeat until plan clear).

        1. **Follow `next`**: `amussis next` — the single source of truth for what to work on now.
           It is the execution queue from the living plan, surfaces auto-clustered batches,
           and tells you exactly what to do.
           Use `amussis backlog` only to inspect broader open work outside execution.
        2. **Fix & resolve**: Fix the issue, then:
           `amussis plan resolve "<id>" --note "<what you did>" --confirm`
           Or with explicit attestation: `--attest "{attest_example}"`
        3. **Plan strategically**: `amussis plan` / `amussis plan queue` — reorder,
           cluster related issues, and inspect the execution queue.
           Think about sequencing: what unblocks the most? What cascades? What can be batched?
        4. **Run auto-fixers** (if available): `amussis autofix <fixer> --dry-run` to preview, then apply.
        5. **Rescan**: `amussis scan --path <path>` — verify improvements, catch cascading effects.
        6. **Subjective review**: `amussis review --prepare` then follow your runner's review workflow
           (see skill doc for Codex, Claude, OpenCode, Rovo Dev, or external paths).
        7. **Triage** (after review): prefer
           `amussis plan triage --run-stages --runner codex`,
           `amussis plan triage --run-stages --runner claude`, or
           `amussis plan triage --run-stages --runner rovodev`.
           Manual dashboard/fallback: `amussis plan triage`.
           Complete all stages (strategize → observe → reflect → organize → enrich → sense-check → commit).
        8. **Check progress**: `amussis status` — dimension scores dashboard.

        ### Decision Guide
        - **Tackle**: T1/T2 (high impact), auto-fixable, security issues
        - **Consider skipping**: T4 low-confidence, test/config zone issues (lower impact)
        - **Wontfix**: Intentional patterns, false positives →
          `amussis plan skip --permanent "<id>" --note "<why>" --attest "{attest_example}"`
        - **Batch wontfix**: Multiple intentional patterns →
          `amussis plan skip --permanent "<detector>::*::<category>" --note "<why>" --attest "{attest_example}"`

        ### Understanding Scores
        - **Overall**: {overall}
        - **Objective**: Mechanical detectors only (no subjective review component).
        - **Strict**: Same as overall, but wontfix items count as open. THIS IS YOUR NORTH STAR.
        - **Verified**: Like strict, but only credits fixes the scanner has confirmed.
        - Wontfix is not free — every wontfix widens the overall↔strict gap.
        - Re-reviewing subjective dimensions can LOWER scores if the reviewer finds issues.

        ### Understanding Dimensions
        - **Mechanical** (File health, Code quality, etc.): Fix code → rescan
        - **Subjective** (Naming quality, Logic clarity, etc.): Address review issues → re-review
        """
    ).strip()


__all__ = ["build_workflow_guide"]
