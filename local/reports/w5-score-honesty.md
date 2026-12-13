# Wave-5 score-honesty fix — report

Branch: `fix/score-verified-invariant` (from main 011add7), worktree
`/home/viclatez/w5-score-honesty`. Not committed/pushed (architect integrates).

## Defects fixed

### NW-1 (P0): verified > strict inversion

- `results/health.py`: missing `verified_strict_score` fell back to lenient
  `score` → verified aggregate could exceed strict (repro: strict=40.0,
  verified=100.0). New `_fallback_score` resolves missing keys down the
  ladder: verified reads strict, strict reads lenient. When both neighbours
  are missing the chain reaches lenient directly, but the strict channel
  resolves to that same value, so the aggregates agree (equal, never
  inverted) — pinned by `test_missing_verified_and_strict_keys_read_the_lenient_value`.
- `state_integration_dimensions.py::_carried_forward_dimension`: backfills
  missing `strict` (from score) and `verified_strict_score` (from strict) on
  carry, so the persisted row states the same value the aggregate resolves.
  Corrupt *present* values keep the documented 0.0 (pinned by the existing
  corrupt-strict test, untouched).

### NW-26 (P1): unreadable subjective score became measured 0.0

- `subjective/core.py`: new `_is_unreadable_assessment` (score not readable
  as 0-100 per `coerce_percent`: missing/string/None/bool/NaN/inf/out of
  domain). Such payloads now score as placeholders (entry flag
  `placeholder=True`, zero weight via materialization) instead of a measured
  0.0 that cost up to 75 headline points. A readable `0` stays measured.
- Extended `_placeholder_assessment` itself, so every raw-payload reader —
  `_measured_subjective_dimensions` and
  `_drop_unmeasured_subjective_dimensions` in the nothing-measured branch —
  agrees: a corrupt payload retracts the prior row instead of republishing
  its stale 80.0 at full weight (repro before fix: row present, headline 80).
- Every hand-spelled mirror of the predicate was widened the same way
  (layer rules forbid importing the canonical one; each mirror spells the
  scoring domain rule `coerce_percent` from base):
  - `engine/_plan/policy/stale.py::_assessment_is_placeholder` — a corrupt
    payload now reads unscored (re-queues re-review) instead of scored.
    Rule choice: `coerce_percent` (scoring weight), deliberately not
    `coerce_assessment_score` (import-store rule) — stale must agree with
    scoring weight, not import acceptance.
  - `intelligence/review/importing/holistic_cache.py::_assessed_dimension_keys`
    — a corrupt payload no longer counts as covering its dimension (its
    open coverage issues are no longer auto-resolved). Reachable only via
    hand-edited/legacy persisted state: the import boundary already rejects
    unusable scores fail-closed (`_validate_assessment_scores`,
    `coerce_assessment_score`), so no valid import changes behavior.
    `coerce_percent` is deliberate here too, not the in-file
    `_usable_assessment_dimensions` precedent (`coerce_assessment_score`
    clamps `150`→100, so a persisted out-of-domain payload would still
    count as covering while the score weights it zero).
  - `languages/_framework/base/shared_phases_review.py::phase_subjective_review`
    — a corrupt payload now emits the `stale` re-review issue like a reset
    one; before, it emitted nothing while the score counted it unmeasured,
    so no scan ever asked for its re-review. Numeric string `"85"` stays
    readable here exactly as in scoring (`coerce_percent`), pinned.
- `_work_queue/synthetic.py` needs no change (verified): it consumes the
  *published entry's* `placeholder` flag (`entry.get("placeholder")`) and
  `unassessed_subjective_dimensions`, both of which already reflect the fix;
  `_suppressed_same_cycle_refresh` (:220 area) only suppresses a `stale`
  entry whose refresh provenance is a real reviewed revision — a corrupt
  payload carries none, so it is never suppressed and surfaces as review
  work through the placeholder path.

## Rejected scope

- Present-but-corrupt fields still invert the aggregate in both directions:
  strict corrupt→0.0 beside a readable verified (verified > strict), and
  lenient corrupt→0.0 beside a readable strict (strict > overall). Only
  *missing* keys take the ladder fallback; a present field keeps its
  documented per-field 0.0 and recorded values are never rewritten to
  manufacture an ordering. Both directions are pinned explicitly as the
  known exception (`test_corrupt_present_fields_keep_per_field_zero`) and
  the CHANGELOG/docstrings qualify the claim accordingly — the universal
  "verified <= strict always" claim is *not* made.
- `local/reports/convoy-scoring.md` does not exist in the tree (only
  `convoy-codequality.md`); worked from the assignment spec.

## Pins (fail pre-fix / pass post-fix, demonstrated by stash)

- `TestVerifiedStrictInvariant` (test_scoring.py): missing-key, missing-both,
  corrupt-verified spellings + ordering across payload shapes + fresh-bundle
  ordering + explicit present-but-corrupt counterexample pins (both
  directions, per-field 0.0).
- `test_phase_subjective_review_unreadable_score_needs_review`
  (framework shared phases): 6 corrupt spellings emit `stale`; readable
  `0`/`80`/`"85"` emit nothing. Fails pre-fix (6 failed), passes post-fix.
- `test_missing_verified_strict_score_never_borrows_the_lenient_score`
  (carried-forward disclosure) + updated
  `test_valid_numeric_prior_score_is_carried_unchanged` (now asserts backfill).
- Subjective: parametrized unreadable→placeholder (12 spellings), headline
  cost (corrupt=100.0 = no assessment; measured 0=25.0; valid 80=85.0),
  nothing-measured retraction (4 spellings; valid/zero republish).
- Mirrors: stale-policy unscored (6 spellings), holistic-cache coverage
  (5 spellings).
- Pre-fix evidence: 16 failed / 3 passed on the first pin set; nothing-measured
  pin 4 failed; mirror pins 11 failed. Post-fix: all pass.

## Checks run

- `make lint` — pass. `make typecheck` — pass (610 files).
- `make arch` — 3 contracts kept. `make ci-contracts` — 10 + 1 passed.
- Scoped pytest: 303 passed (scoring touchpoints + plan stale + intelligence
  split). Wider: `tests/plan/` + intelligence split file — 905 passed.
  Full `tests/scoring/`: 453 passed, 1 failed —
  `test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  fails identically on clean main (pre-existing, unrelated; verified by stash).
- Full suite not run, per assignment.

## Files changed (13)

- CHANGELOG.md ([Unreleased] ### Fixed entry; invariant claim qualified to
  the missing-key defect, present-but-corrupt exception disclosed)
- amussis/engine/_scoring/results/health.py
- amussis/engine/_scoring/state_integration_dimensions.py
- amussis/engine/_scoring/subjective/core.py
- amussis/engine/_plan/policy/stale.py
- amussis/intelligence/review/importing/holistic_cache.py
- amussis/languages/_framework/base/shared_phases_review.py
- amussis/tests/scoring/test_scoring.py
- amussis/tests/scoring/test_scoring_subjective_and_display.py
- amussis/tests/scoring/test_carried_forward_disclosure.py
- amussis/tests/plan/test_stale_policy.py
- amussis/tests/intelligence/test_review_import_prepare_split_direct.py
- amussis/tests/lang/common/test_framework_shared_phases_and_structural_split_direct.py

This report lives at `/home/viclatez/w5-score-honesty/local/reports/w5-score-honesty.md`
(worktree copy; untracked `local/` never enters the branch diff — the
architect integrates the 13 tracked files above).
