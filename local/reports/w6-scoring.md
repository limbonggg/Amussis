# W6a scoring-channel correctness — worker report

Worktree `fix/scoring-channel-correctness` (`/home/viclatez/w6-scoring`), base `693e029`
(wave-5 already integrated: S2 missing-key ladder + S4 unreadable-assessment placeholders).
Ownership respected: `engine/_scoring/`, `base/scoring_constants.py` (untouched — no change
needed there), `app/commands/helpers/by_language.py`, `docs/scoring.md` (+ sync), related tests.
No commit/push.

## Per-finding

### S1 [HIGH] verified-only debt synthesizes a denominator — DONE

Root cause: `_SYNTHESIS_MODES = ("lenient", "strict")` in
`state_integration_denominators.py`; a detector whose only findings were unverified
`fixed`/`false_positive` got no denominator, was skipped in every channel, and verified read
100.0 with `degraded: False`.

Fix: `_SYNTHESIS_MODES` now includes `"verified_strict"`
(`state_integration_denominators.py:36-40`). `is_failure` exemptions still apply, so a
scan-corroborated `fixed` (passes verified) synthesizes nothing. Denominator units unchanged.

Pre-fix: `fixed`-only → overall 100.0 / strict 100.0 / verified 100.0,
`scoring_integrity {degraded: False}`.
Post-fix: verified 99.0, `unscored_detectors {"unused": 1}`, `degraded: True`;
overall/strict stay 100.0. Verified charge is per-record: fixed+open sibling →
verified 98.0 (denominator 2, debt 2).

Pins: `test_channel_correctness.py::test_s1_*` (4 incl. loc-weighted synthesis, fail-pre
verified by run below) +
updated `test_denominator_synthesis.py::test_verified_only_resolutions_synthesize`
(the old `test_verified_only_resolutions_do_not_synthesize` pinned the defect; replaced),
`test_state_integrity.py::test_resolved_findings_do_not_count_as_unscored` rescoped to a
scan-corroborated `fixed`.

### S2-residual aggregate clamp — DONE (wave-5 verified, gap closed)

Wave-5 verified present and correct: `_fallback_score` ladder (missing verified → strict,
missing strict → lenient), `_carried_forward_dimension` backfill, S4 unreadable→placeholder.
Remaining gap: present-but-corrupt fields resolved to per-field 0.0 in their own channel while
a neighbour channel stayed readable → `verified > strict` (strict corrupt `"x"`, verified 10 →
strict 0.0, verified 10.0) and `strict > overall` (lenient corrupt → overall 0.0, strict 90.0).

Fix: `_channel_ceiling` in `results/health.py` caps each stricter aggregate at the aggregate
below it (verified ≤ strict ≤ overall), computed over the same dimension set/weights. Recorded
dimension values are never rewritten; the corrupt field keeps 0.0 in its own channel.
`compute_score_impact` opts out (`_enforce_channel_ordering=False`) because its simulation
deliberately mixes channels and the pin `test_score_impact_score_key_rescores_the_selected_channel`
requires the mixed payload to stay distinguishable (pre-fix proper 7.5 vs mixed 12.5; with the
clamp inside impact both read 7.5 — traced and fixed).

Sentinel follow-up (reconciliation): the first cut clamped only the aggregate, leaving
breakdown entries summing above the clamped headline (verified corrupt-strict: headline 0.0,
entries 10.0). The row now clamps transitively in `_categorize_dimension_row`
(verified ≤ min(strict, lenient), strict ≤ lenient, gated by the same ordering flag so the
impact opt-out is unaffected), and entries reconcile with the headline on every channel.
Pin: `test_s2_breakdown_entries_reconcile_with_clamped_headline`.

Pins: `test_channel_correctness.py::test_s2_*` (9) + updated
`test_scoring.py::TestVerifiedStrictInvariant.test_corrupt_present_fields_keep_per_channel_zero`
(renamed; old pin asserted the inversion as a "documented exception").

### S3 bundle placeholders / empty inventory / mutation — DONE

Fix: `_subjective_dimension_entry` zeroes `configured_weight` for placeholders at the source
(`subjective/core.py`), and `_materialize_dimension_scores` copies detector metas instead of
aliasing the bundle's dicts via `coerce_mapping` (defensive zeroing retained on the copies).

Pre-fix: bundle 1-open-unused/pot100 overall 24.8 (persisted 99.0); empty bundle 0.0;
materialize mutated `configured_weight 22.0 → 0.0` in the caller's bundle.
Post-fix: bundle overall/objective/strict/verified all 99.0 (matches persisted path);
empty bundle 100.0/100.0/100.0/100.0 (documented empty-pool rule); bundle deep-equal after
materialize.

Pins: `test_channel_correctness.py::test_s3_*` (4) + updated
`test_direct_coverage_split_modules.py::test_compute_score_bundle_reports_perfect_when_nothing_was_assessed`
(old pin asserted 0.0).

### S5 by-language common subset — DONE

Fix (`aggregate_language_scores`): the ordered channels (overall/strict/verified) average
over the intersection subset (languages with all three readable); `objective_score` (unordered)
still averages over every language that measured it. No common subset → per-channel subsets
with a downward clamp so display ordering still holds.

Pre-fix: py(strict 50, verified None) + rust(100/100) → strict 75.0, verified 100.0.
Post-fix: overall/strict/verified 100.0/100.0/100.0 (rust only); objective 87.5 (both).
Pinning a language missing verified keeps its other channels via objective, while ordered
channels use the common subset (80/70/None + 60/50/40 → overall 60, strict 50, verified 40,
objective 70).

Pins: `test_channel_correctness.py::test_s5_*` (2).

### S6 loc-weighted confidence exemption — DONE (documented, per assignment)

Code unchanged (loc unit must match the denominator's unit). `docs/scoring.md`
"How confidence affects scoring" now states the `test_coverage` exception explicitly.
Pin `test_s6_loc_weighted_charge_ignores_confidence_by_design` (passes pre/post by design;
guards docs/code agreement).

### S7 partial-scan monotone-max — DONE (documented)

`docs/scoring.md` new subsection "Partial scans keep the widest denominator" under
"When a detector reports findings but no denominator": partial merges take `max(previous,
new)` per detector; only a full-scope scan re-measures denominators wholesale.

### S8 verified impact refusal — DONE

Fix: `compute_score_impact(..., score_key="verified_strict_score")` returns the documented
0.0 no-estimate (no `verified_detectors` payload exists); `channel_scoring_view` docstring
records that verified keeps lenient detectors and the estimator refuses.

Pre-fix: verified estimate +90.0 (lenient weights on verified base) vs strict +10.0-class.
Post-fix: verified 0.0; lenient/strict estimates unchanged (>0).
Pin: `test_channel_correctness.py::test_s8_verified_impact_refuses_until_verified_payloads_exist`.

### S9 + D-C coverage-scaled subjective fraction — DONE

Fix: `subjective_pool_fraction` in `policy/core.py`
(`0.75 * clamp(assessed/123)`, `SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL = 123.0`) and
`_pool_fractions(..., assessed_subjective_weight=subj_weight)` in `results/health.py`;
remainder renormalizes to mechanical. Pool average still renormalizes over assessed
dimensions (documented). No mechanical weight → 100% subjective; no assessed weight →
100% mechanical (unchanged); all-20-assessed → exactly 0.25/0.75. The constant is
ratcheted against the registry (`test_dc_configured_total_matches_the_registry` asserts
`sum(dimension_weight(k) for k in DISPLAY_NAMES) == SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL`),
and the all-20 pin now builds its fixture from the registry instead of a hand-listed table.

Groundwork bug found en route: `_subjective_dimension_weight` fell back to
`dimension_weight(display_name)`, which returns 1.0 for the 7 dimensions whose display name
is not the title-cased key (High/Mid/Low elegance, Contracts, Abstraction fit, Structure nav),
so sparse rows underweighted them. Now resolves display→key via `DISPLAY_NAMES` before lookup
(`results/health.py`). All-20-assessed at 100 with mech 100 reads 100.0 (was 95.0 with mech 80
and wrong weights in the pin — corrected pin uses mech 100).

Pre-fix D-C probes: naming(2/123)@100/mech80 → 95.0 at fraction 0.75; naming@0/mech100 → 25.0.
Post-fix: fraction 0.0122, overall 80.2 (≤ mech+ε, > mech); naming@0/mech100 → 98.8;
fractions monotone in coverage; all-20 → 0.75 exactly.

Pins: `test_channel_correctness.py::test_dc_*` (6, incl. end-to-end `recompute_stats`).
Updated defective-behavior pins (counted as intentional behavior changes, D-C):
`test_denominator_synthesis.py` (85.0→99.8, 25.0→98.8 ×2),
`test_scoring_subjective_and_display.py::test_corrupt_assessment_does_not_drag_the_headline_like_a_zero`
(25.0→98.8, 85.0→99.8),
`test_scoring.py::TestComputeHealthBreakdown::test_reports_pool_blend_and_dimension_drag`
(fixed 0.25/0.75 → coverage-scaled),
`test_state_integration_persisted_inputs.py::test_pool_fractions_signature_has_no_dead_weight_parameter`,
`test_agent_context_channels.py` (2 split strings → 99%/1%),
`test_output_score_truth.py::test_blended_state_prints_the_real_split` (→ 99%/1%),
`test_scan_reporting_subjective_paths.py` (recipe → 87%/13%),
`test_work_queue.py::test_high_impact_subjective_before_low_impact_mechanical`
(fixture now High elegance weight 22; naming's 1.2% share intentionally no longer outranks
a mechanical issue under D-C).

## Pre-fix pin evidence (run against base before fixes)

`/tmp/w6_pins.py` (now `amussis/tests/scoring/test_channel_correctness.py`):
19 failed / 8 passed pre-fix; 27 passed post-fix. Failures pre-fix spanned S1 (×3),
S2 (×5), S3 (×4), S5 (×1), S8 (×1), D-C (×5). One pin expectation was corrected during
development with evidence (S1 sibling: verified 99.0/98.0 per-record arithmetic, not 0.0);
one S5 pin expectation was corrected to the decided common-subset semantics.

## Files touched

- `amussis/engine/_scoring/policy/core.py` — `SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL`, `subjective_pool_fraction` (+`__all__`).
- `amussis/engine/_scoring/results/health.py` — D-C `_pool_fractions`, `_channel_ceiling` clamp + opt-out, display→key weight fallback.
- `amussis/engine/_scoring/results/impact.py` — verified refusal + clamp opt-out in simulation.
- `amussis/engine/_scoring/state_integration_denominators.py` — `_SYNTHESIS_MODES` += verified_strict.
- `amussis/engine/_scoring/state_integration_dimensions.py` — copy detector metas in materialize.
- `amussis/engine/_scoring/subjective/core.py` — placeholder `configured_weight = 0.0` at source.
- `amussis/app/commands/helpers/by_language.py` — common-subset averaging + clamp fallback.
- `docs/scoring.md` + `amussis/data/global/scoring.md` (via `make sync-docs`) — D-C/S6/S7/S9/S1-counted-finding semantics.
- `CHANGELOG.md` `[Unreleased] ### Fixed` entry.
- Tests: new `test_channel_correctness.py`; updated pins listed above (9 files).

Note: `docs/SKILL.md` untouched → no SKILL_VERSION bump needed.

## Gates

- `make lint typecheck arch ci-contracts`: green (ruff clean; mypy scoped green; 3 import contracts KEPT; 10+1 contract tests pass).
- Scoped suites (scoring + status/scan/review/state guards): green except the known
  pre-existing `test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  (also fails on main in this worktree's base checkout — PIL/font, not ours; verified by
  running it on `/home/viclatez/Project/Amussis` main, same failure).
- Broad sweep on the final tree `.venv/bin/python -m pytest -q amussis/tests/`:
  11,464 passed, 20 skipped, 1 failed — only the pre-existing scorecard test above
  (an earlier sweep's 6 additional failures were pre-D-C/S1 pins, since updated).

## Residual risk / notes for integrator

- D-C changes headline scores for every partially reviewed project (documented in CHANGELOG).
  Downstream consumers of `compute_health_breakdown` fractions (status/scan recipe lines,
  work-queue ranking) now see scaled splits — intended.
- `subjective_pool_fraction` uses the built-in configured total (123). A language overlay
  adding custom dimensions: assessed custom weight counts toward the numerator (clamped at
  the full budget), unassessed custom dimensions do not dilute — documented in code comment.
- Rank-order flip is intentional under D-C (low-weight subjective dimensions rank by their
  scaled per-point value); the updated ranking pin documents it.
