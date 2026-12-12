"""Ratchet for the ≤500-line production-modulesize convention.

The convention was prose until ``filesize_lint.py``: a new oversized
module under ``amussis/`` slipped in silently because nothing failed.
This file is the failing half — it pins the limit, the baseline's
location and honest shape, the ``MAX_BASELINE_FILES`` count ceiling,
the per-file ``MAX_BASELINE_LINES`` size ceilings, and the verdict's
growth/staleness arms on synthetic censuses, so
deleting or weakening a guard is a visible policy act in review
rather than a quiet edit.  Mirrors the facade/umbrella instruments in
``test_arch_boundaries.py``:

  * ``test_filesize_ratchet``     — ``filesize_lint.main(["--check"]) == 0``
  * baseline beside its linter    — ``Path(__file__).with_name(...)`` hazard
  * baseline entry count          — may only shrink (``MAX_BASELINE_FILES``)
  * limit pinned to the record    — ``MAX_LINES == 500`` with the doc move
  * verdict self-probes           — new/grown/stale arms, synthetic census
  * anti-deletion                 — names join ``RATCHET_TESTS`` in
    ``test_arch_boundaries.py`` (see ``test_ratchet_assertions_still_exist``)

Runs in the required check through ``pyproject.toml`` ``testpaths``.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import filesize_lint  # noqa: E402

# Entry-count ceiling for the grandfathered census.  The initial census
# is the honest current oversized set; the ceiling is set at that count
# and may only shrink as modules are split and leave the baseline.
# Raising it is a policy decision: it admits a brand-new oversized
# module to the grandfathered set instead of forcing the split.
MAX_BASELINE_FILES = 55

# Per-file size ceilings for the grandfathered census (the analogue of
# the facade ratchet's ``MAX_BASELINE_PAIRS``).  ``--write-baseline``
# alone must never legitimize growth: a regenerated entry above its
# ceiling — or for a path with no ceiling at all — fails here until
# this pin is deliberately edited in the same change.  Ceilings may
# only move down (when a module shrinks and the baseline is
# regenerated) or be deleted (when a module leaves the oversized set).
MAX_BASELINE_LINES: dict[str, int] = {
    "amussis/app/commands/config.py": 608,
    "amussis/app/commands/helpers/queue_progress.py": 525,
    "amussis/app/commands/helpers/subjective.py": 615,
    "amussis/app/commands/next/queue_flow.py": 654,
    "amussis/app/commands/plan/cluster/update_flow.py": 660,
    "amussis/app/commands/plan/override/resolve_workflow.py": 513,
    "amussis/app/commands/plan/override/skip.py": 592,
    "amussis/app/commands/plan/triage/prompts/stage_prompts.py": 639,
    "amussis/app/commands/plan/triage/prompts/stage_prompts_instruction_blocks.py": 592,
    "amussis/app/commands/plan/triage/stages/completion.py": 578,
    "amussis/app/commands/plan/triage/stages/strategize.py": 502,
    "amussis/app/commands/review/importing/cmd.py": 789,
    "amussis/app/commands/review/importing/plan_sync.py": 608,
    "amussis/app/commands/scan/cmd.py": 577,
    "amussis/app/commands/scan/workflow_reporting.py": 651,
    "amussis/app/commands/status/render.py": 550,
    "amussis/app/output/presentation.py": 603,
    "amussis/app/output/scorecard_parts/draw.py": 528,
    "amussis/base/config/operator.py": 681,
    "amussis/base/config/zone_scope.py": 612,
    "amussis/base/discovery/source.py": 772,
    "amussis/base/registry/catalog_entries.py": 518,
    "amussis/cli.py": 751,
    "amussis/engine/_plan/persistence.py": 657,
    "amussis/engine/_plan/scan_issue_reconcile.py": 740,
    "amussis/engine/_plan/schema/normalize.py": 738,
    "amussis/engine/_plan/sync/pipeline.py": 618,
    "amussis/engine/_plan/sync/workflow.py": 524,
    "amussis/engine/_plan/triage/prompt.py": 657,
    "amussis/engine/_plan/triage/stages/evidence_parsing.py": 723,
    "amussis/engine/_plan/triage/validation/completion_decisions.py": 756,
    "amussis/engine/_scoring/results/health.py": 526,
    "amussis/engine/_state/merge_issues.py": 1005,
    "amussis/engine/_state/persistence.py": 928,
    "amussis/engine/_state/schema.py": 976,
    "amussis/engine/detectors/dupes.py": 793,
    "amussis/engine/detectors/jscpd_adapter.py": 541,
    "amussis/intelligence/review/importing/contracts_validation.py": 513,
    "amussis/intelligence/review/importing/coverage.py": 769,
    "amussis/intelligence/review/importing/holistic_issue_flow.py": 545,
    "amussis/intelligence/review/importing/parse.py": 1140,
    "amussis/intelligence/review/importing/policy.py": 595,
    "amussis/languages/_framework/base/shared_phases_helpers.py": 576,
    "amussis/languages/_framework/base/shared_phases_review.py": 744,
    "amussis/languages/_framework/frameworks/specs/nextjs.py": 599,
    "amussis/languages/_framework/generic_support/capabilities.py": 579,
    "amussis/languages/_framework/registry/discovery.py": 581,
    "amussis/languages/python/detectors/bandit_adapter.py": 651,
    "amussis/languages/python/detectors/import_linter_adapter.py": 914,
    "amussis/languages/python/test_coverage.py": 805,
    "amussis/languages/rust/detectors/api.py": 554,
    "amussis/languages/rust/review.py": 647,
    "amussis/languages/rust/tools.py": 687,
    "amussis/languages/rust/tools_cfg_parser.py": 501,
    "amussis/languages/rust/tools_messages.py": 667,
}


def test_filesize_ratchet() -> None:
    """No new or grown oversized modules; no stale baseline entries.

    A failure here names the file and the remedy: split it (facade
    keeps the public names, siblings stay ≤500), shrink a
    grandfathered module back under its recorded size, or — when a
    module dropped to ≤500 — regenerate the baseline in the same
    change.  Baselining a *new* oversized module is not a remedy; the
    count pin below is what makes that visible.
    """
    assert filesize_lint.main(["--check"]) == 0


def test_filesize_baseline_lives_beside_its_linter() -> None:
    """The baseline is found relative to the linter, so the two must not separate.

    Guards the same hazard as ``test_facade_baseline_lives_beside_its_linter``:
    ``filesize_lint`` resolves the baseline with
    ``Path(__file__).with_name(...)``.  Move the JSON without the module
    (or the reverse) and ``load_baseline`` returns ``{}`` — which reads
    as "no baseline", so ``--check`` reports every grandfathered module
    as new and the ratchet is gone without a single test going red for
    the right reason (here, red for the wrong reason is still a probe
    that the file exists where the linter looks).
    """
    assert filesize_lint.BASELINE.is_file(), (
        f"{filesize_lint.BASELINE} is missing: --check would compare against an "
        "empty baseline and report every grandfathered module as new"
    )
    assert filesize_lint.BASELINE.parent == TOOLS


def test_filesize_baseline_entries_are_honest() -> None:
    """Every baseline entry names a real over-limit file at a plausible size.

    A fabricated or malformed entry can never match a live census row,
    so it would silently widen the allowance instead of failing; an
    entry at or under the limit is a stale allowance that must leave
    the baseline (the two-way discipline).
    """
    baseline = filesize_lint.load_baseline()
    bad = []
    for path, lines in baseline.items():
        if not path.startswith("amussis/") or not path.endswith(".py"):
            bad.append(f"{path!r}: not a production-module path")
            continue
        if "tests" in Path(path).parts or "data" in Path(path).parts:
            bad.append(f"{path!r}: excluded scope (tests/data) in the baseline")
            continue
        if lines <= filesize_lint.MAX_LINES:
            bad.append(f"{path!r}: recorded {lines} lines, at or under the limit")
    assert not bad, "malformed baseline entries:\n" + "\n".join(bad[:10])


def test_filesize_baseline_size_does_not_grow() -> None:
    """The grandfathered census may only shrink — in count and per file.

    Splitting a module and regenerating the baseline lowers the count
    and that file's recorded size; admitting a new oversized module
    raises the count, and growing a grandfathered module raises its
    recorded size.  Both must be deliberate edits to the pins here
    (reviewed as policy), never side effects of running
    ``--write-baseline``: regeneration is how an honest *shrink* is
    recorded, not how growth is legitimized.  Mirrors the facade
    ratchet's ``MAX_BASELINE_PAIRS`` pin.
    """
    baseline = filesize_lint.load_baseline()
    assert len(baseline) <= MAX_BASELINE_FILES, (
        f"filesize_baseline.json grew to {len(baseline)} entries "
        f"(ceiling {MAX_BASELINE_FILES}) — a new oversized module belongs "
        "in a structural split, not in the baseline"
    )
    unpinned = sorted(set(baseline) - set(MAX_BASELINE_LINES))
    assert not unpinned, (
        "baseline carries entr(ies) with no per-file ceiling: "
        + ", ".join(unpinned)
        + " — admitting a module to the census is a policy edit to "
        "MAX_BASELINE_LINES here, not a regeneration side effect"
    )
    grown = {
        path: (lines, MAX_BASELINE_LINES[path])
        for path, lines in baseline.items()
        if lines > MAX_BASELINE_LINES[path]
    }
    assert not grown, "filesize_baseline.json grew past its per-file ceilings: " + ", ".join(
        f"{path} {now} > {ceiling}" for path, (now, ceiling) in sorted(grown.items())
    )
    # The ceilings themselves are the allowance; a ceiling with no
    # baseline entry is headroom nobody recorded against.  Flag it so
    # deleting a baseline entry without its pin (the split that drops
    # a module to ≤500) stays a coupled, reviewable edit.
    orphaned = sorted(set(MAX_BASELINE_LINES) - set(baseline))
    assert not orphaned, (
        "per-file ceilings with no baseline entry: "
        + ", ".join(orphaned)
        + " — delete the ceiling in the same change that regenerates "
        "the baseline"
    )


def test_filesize_limit_matches_the_convention() -> None:
    """The 500-line ceiling is a policy value, pinned once here.

    It is the number the oversized-module guidance cites
    (``AGENTS.md`` "Where do I put this?" and ``dev/ARCHITECTURE.md``
    §4).  Changing it silently reclassifies the whole census; the pin
    forces the doc move in the same change.
    """
    assert filesize_lint.MAX_LINES == 500, (
        "module-size ceiling changed — update dev/ARCHITECTURE.md §4 "
        "in the same change"
    )


def test_filesize_verdict_flags_new_grown_and_stale() -> None:
    """Self-probe: the verdict's three arms on a synthetic census.

    Pins the two-way discipline without touching the real tree: a new
    oversized module fails, a grandfathered module that grows fails,
    and a baseline entry whose file left the oversized set fails until
    the baseline is regenerated.  Shrinking (or holding) passes.
    """
    baseline = {
        "amussis/engine/huge.py": 900,
        "amussis/engine/shrunk.py": 800,
        "amussis/engine/gone.py": 700,
    }
    current = {
        "amussis/engine/huge.py": 950,   # grew past its recorded ceiling
        "amussis/engine/shrunk.py": 750,  # shrank, still grandfathered
        "amussis/engine/fresh.py": 600,   # brand new oversized module
        # gone.py dropped out of the oversized set: stale entry
    }
    failures = filesize_lint.verdict(current, baseline)
    joined = "\n".join(failures)
    assert "NEW oversized module amussis/engine/fresh.py" in joined, joined
    assert "amussis/engine/huge.py grew 900 -> 950" in joined, joined
    assert "stale baseline entry amussis/engine/gone.py" in joined, joined
    assert "shrunk.py" not in joined, joined

    # Holding or shrinking a grandfathered set, with no stale entries, passes.
    assert filesize_lint.verdict(
        {"amussis/engine/huge.py": 900, "amussis/engine/shrunk.py": 700},
        {"amussis/engine/huge.py": 900, "amussis/engine/shrunk.py": 800},
    ) == []

    # A baseline regenerated after a split (module left the set, entry
    # removed with it) passes; keeping the entry would have failed above.
    assert filesize_lint.verdict(
        {"amussis/engine/huge.py": 510},
        {"amussis/engine/huge.py": 900},
    ) == []
