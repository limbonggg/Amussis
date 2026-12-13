# Convoy scoring review — math/correctness audit

Scope: `amussis/engine/_scoring/`, `amussis/base/scoring_constants.py`, `amussis/base/rounding.py`, `docs/scoring.md` (byte-identical to `amussis/data/global/scoring.md`). Read-only; all numeric examples reproduced by executing the scoring functions in-process (no `amussis scan` run). Prior consolidated findings (`bractea-v2-findings.md`) contain no scoring-math entries; nothing below duplicates them.

Line refs are to the working tree at review time.

---

## S1 [HIGH] Verified-only debt is never synthesized a denominator — unverified `fixed`/`false_positive` findings vanish from every channel when their detector publishes no potential

- `state_integration_denominators.py:29` — `_SYNTHESIS_MODES = ("lenient", "strict")`; `:116` counted-finding test is `any(is_failure(issue, mode) for mode in _SYNTHESIS_MODES)`.
- `results/core.py:75-76` — detectors with `potential <= 0` are skipped entirely, in **all** modes including `verified_strict`.

Behavior (via `recompute_stats`, potentials `{"python": {"logs": 100}}`):

| Inventory (detector `unused`, no published potential) | overall | strict | verified | integrity |
|---|---|---|---|---|
| 1× `open` high | 99.0 | 99.0 | 99.0 | degraded, `unused: 1` |
| 1× `fixed` (unattested, no `scan_verified`) | **100.0** | 100.0 | **100.0** | **not degraded** |

The verified channel exists to charge unattested manual resolutions (`policy/core.py:201-204`, docs/scoring.md "Verified" bullet), but a detector whose only findings are unverified `fixed` gets no synthesized denominator, so the dimension is absent and verified reads a perfect 100 with no integrity warning. Adding one `open` finding (denominator 1) flips the same `fixed` record to charged: verified weighted = 2.0 over potential 1 → dimension clamped to 0.

Why it violates spec: docs/scoring.md §"When a detector reports findings but no denominator" states the guarantee "a detector with counted findings can never report a perfect 100" and defines counted via lenient/strict ("the extra charges the verified channel adds … are about attestation, not about whether the detector's numbers count"). That rationale covers the *denominator unit*, but its downstream effect — verified-only debt scoring 100.0 with `degraded: False` — contradicts the Verified definition two sections earlier ("plus `fixed` and `false_positive` until a scan corroborates them"). Existing test `test_denominator_synthesis.py:251 test_verified_only_resolutions_do_not_synthesize` pins the synthesis exclusion, but no test pins the resulting verified=100.0 headline.

Fix direction: include `verified_strict` in the synthesis counted-finding test (denominator unit unchanged: findings/files/loc-weight of verified-counted records), or explicitly discharge verified-only detectors in the integrity record. Either way pin `fixed`-only → verified < 100.

## S2 [HIGH] Invariant `verified <= strict` is not enforced on carried/corrupt dimension payloads — two independent inversion paths

Fresh computation is safe: per-issue failure sets are nested (lenient ⊆ strict ⊆ verified, `policy/core.py:167-181` + exemptions `:209-213`), per-file caps are monotone in count/sum, pool weights are mode-independent, and `display_score` is monotone. Both inversions enter through `_categorize_dimension_row` (`results/health.py:184`): `data.get(score_key, data.get("score", 0.0))` — a **missing** channel key falls back to the lenient `score`, a **present-but-corrupt** key becomes `0.0` via `coerce_percent → None → 0.0` (`:185`). `_carried_forward_dimension` (`state_integration_dimensions.py:164`, rewrite loop `:180-182`) rewrites only keys already present, so a legacy payload without `verified_strict_score` carries the hole forward forever. No backfill exists anywhere (grep: no `verified` backfill in `_state/schema*.py`).

Path A — legacy carried dimension missing the verified key (pre-verified-channel state, dimension not re-measured this scan, e.g. `--skip-slow`):

```python
dims = {
  "File health":  {"score": 90.0, "strict": 50.0, "checks": 400, "detectors": {"structural": {"potential": 400}}},
  "Code quality": {"score": 100.0, "strict": 100.0, "verified_strict_score": 100.0, "checks": 400, ...},
}
strict   = compute_health_score(dims, score_key="strict")              # 66.7
verified = compute_health_score(dims, score_key="verified_strict_score") # 93.3  ← falls back to lenient 90
```

Confirmed end-to-end through `recompute_stats` (fresh `unused` dimension + carried legacy `File health`): `strict 66.6, verified 93.3, overall 93.3`, and the persisted carried row still lacks `verified_strict_score`. Verified exceeds strict by 26.7 points and equals lenient — the exact "verified is stricter" ordering inverted.

Path B — corrupt strict, valid verified (single dimension, also the shape pinned by `test_carried_forward_disclosure.py:667 test_corrupt_strict_score_does_not_borrow_the_lenient_score`, which asserts `strict == 0.0` with `verified == 10.0` in the same row but never asserts the ordering):

```python
{"score": 40.0, "strict": "x", "verified_strict_score": 10.0, checks 400}
→ strict_score 0.0, verified_strict_score 10.0
```

Asymmetric missing-key pairs (single dimension, checks 400; all reproduced via `compute_health_score`):

| Payload | lenient (`score`) | strict | verified | Ordering |
|---|---|---|---|---|
| strict missing, verified valid 10, lenient 90 | 90.0 | 90.0 (fallback) | 10.0 | strict **inflated** to lenient (hides wontfix debt) |
| strict valid 50, verified missing, lenient 90 | 90.0 | 50.0 | 90.0 (fallback) | **verified > strict — inversion** (Path A in miniature) |
| strict corrupt `"x"`, verified valid 10, lenient 40 | 40.0 | 0.0 | 10.0 | **verified > strict — inversion** (Path B above) |
| strict valid 50, verified corrupt `"x"`, lenient 90 | 90.0 | 50.0 | 0.0 | ordering holds, but verified is fabricated 0.0 |
| both missing, lenient 90 | 90.0 | 90.0 | 90.0 | both channels silently = lenient |

The two missing-key rows are the legacy-state reachability case (a dimension persisted before the strict or verified channel existed), not hand-corruption: `health.py:184` cannot distinguish "channel never existed" from "channel equals lenient".

Fix direction: clamp at aggregate time (`verified_dim = min(verified, strict)` when strict is a real measurement) and/or treat a missing verified key as `strict` (not lenient) in `_categorize_dimension_row`, and backfill `verified_strict_score` in `_carried_forward_dimension` from `strict`. Note path B's test intentionally rejects borrowing lenient for strict; borrowing **strict** for verified preserves the invariant without that problem.

## S3 [MEDIUM] `compute_score_bundle` headline scores contradict the persisted headline and the documented empty-pool rule — placeholder subjective dimensions carry full weight

- `subjective/core.py:236` — unassessed dimensions are emitted with `placeholder: True` but full `configured_weight`.
- `results/core.py:169-172` — bundle aggregates are computed from those rows directly.
- The weight-zeroing that makes placeholders scoreless exists only in `_materialize_dimension_scores` (`state_integration_dimensions.py:218`, zeroing at `:253`), which mutates the bundle's detector-meta dicts in place (via `coerce_mapping` aliasing, `base/coercions.py: coerce_mapping` returns the same dict) and then **discards** the bundle aggregates and recomputes (`_publish_aggregate_scores`).

Measured divergence (same inputs, two doors):

| Call | Overall | Objective |
|---|---|---|
| `compute_score_bundle({1 open unused}, {"unused": 100})` | **24.8** | 99.0 |
| `compute_score_bundle({1 open unused}, {"unused": 10})` | **22.5** (objective 90.0; persisted path 90.0) | 90.0 |
| `compute_score_bundle({1 open}, {"unused": 10}, assessments={"naming_quality": {"score": 80}})` (allowed=None: 19 placeholders + 1 assessed) | **23.5** | — |
| persisted path (`recompute_stats`, same inventory) | 99.0 | 99.0 |
| `compute_score_bundle({}, {})` | **0.0** | 100.0 |
| `compute_health_score({})` (documented empty rule) | 100.0 | — |

Docs (scoring.md, "Two pools"): "No subjective assessment yet … the score is **100% mechanical**. The empty 75% is never back-filled with a default" and `_empty_health_breakdown` returns 100.0. The bundle instead back-fills the subjective pool with twenty 0.0 placeholders — capping any unreviewed project at the mechanical fraction (~25) — and returns 0.0 for a wholly empty inventory. The persisted path is correct only because materialization zeroes placeholder weights after the fact; `attribution_math._channel_dimensions` dodges the trap by dropping subjective rows. The trap is pinned as expected behavior by `tests/commands/test_direct_coverage_split_modules.py:55-61` (`test_compute_score_bundle_reports_zero_when_nothing_was_assessed` asserts `compute_score_bundle({}, {})` → overall/strict **0.0**, objective 100.0) — a test locking in the docs violation ("no subjective yet → 100% mechanical"; empty inventory → documented 100.0), not merely latent API divergence, and `test_state_internal_scoring_direct.py:77` only compares state vs bundle with `allowed_subjective_dimensions=set(assessments)`, which hides the divergence.

Severity bounded because the only production caller discards bundle aggregates — but the bundle is the module's headline API (`state_scoring` facade does not export it; `results.core.__all__` does), its aggregates are simply wrong relative to spec, and the in-place mutation means calling `_materialize_dimension_scores` twice on one bundle (or inspecting it after) sees zeroed weights.

Fix direction: zero placeholder weights inside `append_subjective_dimensions` (or exclude placeholders in `compute_score_bundle` aggregates), and update the pinning test.

## S4 [MEDIUM] A subjective assessment dict with an unreadable/missing score is scored as a genuine measured 0.0 at full weight

- `subjective/core.py:61-82` — `assessment_value = coerce_percent(assessment.get("score"))`; `None → assessment_score 0.0`; then `has_assessment` (dict present) makes it a measurement: `score = 0.0, placeholder = False` (`:236`).
- Placeholder detection (`_placeholder_assessment`, `:129-134`) keys only on `placeholder`/`source`/`reset_by` markers, never on score readability.

Measured via `recompute_stats` (clean mechanical 100, checks 400):

| `subjective_assessments` | overall | High elegance row |
|---|---|---|
| absent | 100.0 | placeholder, weight 0 |
| `{"high_level_elegance": {"score": "bogus"}}` | **25.0** | score 0.0, `placeholder: False`, weight 22 |

One corrupt dict swings the headline −75 points (0.25·100 + 0.75·0) and, because `placeholder` is False, `_materialize` does not zero it and `_measured_subjective_dimensions` republish­es it as "still measured" on abstain scans.

This contradicts the codebase's own stated rule in `engine/_state/resolution.py:63-65` ("an unreadable one becomes a `placeholder` — unmeasured, never a measured 0.0") — that migration only applies to **non-dict** legacy payloads, and only when a review issue in that dimension is resolved (`resolution.py:84-102`). Reachability, both directions probed directly: (1) the reset path is **safe** — a reset payload (`{"score": 0.0, "placeholder": True, "source": "scan_reset_subjective", …}`) survives `ensure_state_defaults` (`engine/_state/schema.py:733`) and `normalize_and_repair` (`:864-866`) unchanged, because `_repair_optional_collections` (`:368`) only coerces wrong-shaped containers and never rewrites dict payloads — so a reset does **not** resurrect as measured-zero on load. (2) The resolve-time migration is **not** a backstop for dicts: `_mark_stale_assessments_on_review_resolve` (`engine/_state/resolution.py:84-102`) stamps `placeholder` only in the non-dict `else` branch; a dict payload whose score later corrupts (`{"score": "abc"}`, `{"score": 150}`) takes the dict branch (`:84-88`, stamps only `needs_review_refresh`) and keeps its corrupt score indefinitely. The import door rejects unreadable scores (`intelligence/review/importing/assessments.py:96-101`), so live paths are legacy dict payloads predating validation, hand-edited state, and plugin writes. The scoring layer is the last line of defense for persisted input everywhere else (every other reader coerces); here it is the one place that converts corruption into the most punitive possible measurement. Genuine `{"score": 0}` must stay a measurement — the fix is readability (`coerce_percent(...) is None ⇒ placeholder`), not value.

## S5 [LOW] By-language aggregate can display `verified > strict` (mixed-subset averaging)

`app/commands/helpers/by_language.py:177-200` — each channel averages over only the languages where that channel is readable (`avg()` per key). With per-language rows from `measured_score_snapshot` (all-four-or-none per language today, but a legacy language state can lack `verified_strict_score` → `coerce_percent(None) = None`):

```
py:   strict 50, verified None      rust: strict 100, verified 100
aggregate_language_scores(...) → strict 75.0, verified 100.0
```

Reproduced directly. The per-language rows are internally consistent; the inversion is manufactured by averaging different subsets. Fix: average all channels over the intersection subset (languages with all four readable), or clamp display. [INFERENCE] reachability requires a mixed-era multi-language state; the code path itself is verified.

## S6 [LOW] Confidence weighting is silently inapplicable to `test_coverage` (the only loc-weighted detector)

`detection.py:143-144` — `_issue_weight(use_loc_weight=True)` returns the file's loc weight and never reads `confidence`. Measured: two `low`-confidence findings on a loc-weight-10 file charge exactly 10.0 — identical to `high`. Docs state the confidence table unconditionally ("Each detected issue has a confidence level that determines how heavily it counts", scoring.md §"How confidence affects scoring") with no loc exception; the file-based caps paragraph likewise doesn't carve out `test_coverage`'s different cap (per-file loc weight, `detection.py:205-213`). The code docstring (`:188-192`) justifies the charge unit but not the confidence exemption. Either document the exemption or fold confidence into the loc charge. Note the synthesized-denominator guarantee still holds either way (charge ≤ denominator per file by construction of the cap).

## S7 [LOW/info] Partial-scan denominator preservation is monotone-max and never decays until a full scan

`engine/_state/merge_history.py:56-71` — on a partial (`scan_path != "."`) merge, each detector's potential becomes `max(previous, new)`; only a full-scope merge replaces denominators wholesale. This correctly prevents both scope-washing inflation and sub-scope-denominator clamping (pinned by `test_partial_scope_headline.py`), and `recompute_stats` scoring the full inventory regardless of `scan_path` (`state_integration.py:327 del scan_path`) matches the documented full-inventory headline rule. Repeated narrowed scans never shrink the denominator (probed: `_merge_scan_inputs` with previous potential 1000, partial 10 twice → stored potential stays **1000**), so 1 open high finding in scope reads detector pass 99.9% (1000 checks) vs 90.0% on current checks (10) — optimistic by 9.9 points at detector level until a full scan. `docs/scoring.md` does **not** disclose this widest-denominator carry for narrowed scans (the full-inventory headline rule is documented; the denominator-preservation half is only in the merge code comment, `merge_history.py:57-64`). Spec gap: document the carry (and its decay rule — full scan only) or decay preserved denominators toward current-scope values as in-scope findings resolve.

## S8 [LOW] Verified-channel score-impact silently mixes lenient detector weights (latent API bug; no production caller uses the verified key)

Materialization persists only lenient + strict detector payloads — there is no `verified_detectors` anywhere in production code (grep). `channel_scoring_view` (`results/impact.py:138-139`) special-cases only `score_key == "strict"`, so `score_key="verified_strict_score"` falls back to the **lenient** `detectors` payload while `compute_score_impact` computes `old_score` from the verified key (`impact.py:60`) and applies lenient-weight deltas to it. Probed: dimension `score 90 / strict 40 / verified 10`, lenient `weighted_failures 100` over potential 1000, strict weighted 600:

| Estimate (100 fixes, detector `unused`) | Result |
|---|---|
| `score_key="verified_strict_score"` | **+90.0 pts** |
| `score_key="strict"` (correct channel) | +10.0 pts |

Fixing 100 lenient-weighted failures (avg weight 1.0) from a verified score of 10 cannot gain 90 points; the estimate uses the lenient numerator against the verified base. Scope-check: no production caller passes the verified key (`status` maps modes via `_score_key`, `app/commands/status/render.py:218-224`, to `"strict"`/`"score"` only; narrative likewise `"strict"`/`"score"`), so this is a latent API bug, not a live misreport. Fix: either persist a verified detector payload and teach `channel_scoring_view` the third channel, or refuse `score_key="verified_strict_score"` in `compute_score_impact` (return the documented 0.0 no-estimate) until it exists.

## S9 [LOW/spec-tension] Partial subjective assessment renormalizes the pool — one assessed dimension becomes 100% of the subjective pool regardless of configured weight

Docs (scoring.md:34,66): "dimensions are averaged using their own configured weights" / "weights within the subjective pool" (configured weights sum to 123 across 20 dimensions). But unassessed dimensions are excluded via `_subjective_pool` (`state_integration_denominators.py:46-81`) + placeholder zero-weighting, so the pool average renormalizes over **assessed dimensions only**. Probed (`compute_health_breakdown`, mechanical 100):

| Assessed subjective dimensions | subjective_avg | overall |
|---|---|---|
| only Naming quality (weight 2.0 of 123) @ 100 | 100 | 100.0 |
| only Naming quality @ 0 | 0 | **25.0** |
| all 20 @ 100 | 100 | 100.0 |

A single 2.0-weight "nudge" dimension (`docs/scoring.md:91`) at 0 caps the headline at 25·mechanical — identical to assessing all twenty dimensions at 0 — because its relative weight within the assessed pool is 100%, not 2/123. This is defensible as "assessed dimensions are the whole pool" (and the empty-pool case is documented), but the docs' "weights within the subjective pool" wording promises configured-weight averaging that partial assessment silently overrides. Either document the renormalization explicitly ("weights apply among assessed dimensions") or dampen partial pools. Rated LOW: direction is arguably intended; the defect is documentation, not arithmetic.

---

## Verified-correct (checked, no defect)

- **Fresh-mode ordering**: `verified <= strict <= lenient` per dimension and aggregate, incl. file-based caps, loc caps with `untested_tail_rollup`, and synthesized denominators. Superset/monotonicity argument holds per issue (`is_failure`), caps are monotone in (sum, count, max), pool weights mode-independent.
- **`scan_excluded` charging**: `auto_resolved` + `scan_excluded` charges strict and verified, not lenient; attested promotion to `excluded` exempts both (`is_failure` + `VERIFIED_RESOLUTION_KINDS`, `policy/core.py:187,211-212`; stamp/promotion in `merge_issues.py:340-380`). `scan_out_of_scope` never corroborates (`_scan_corroborated` refuses the kind, `policy/core.py:226`). Docs match code here.
- **Rounding**: `display_score` never displays <100 as 100.0, is monotone and idempotent; dimension scores are stored display-rounded and aggregates blend stored values consistently (breakdown contributions sum to the headline within float dust). `display_delta` derives from displayed pair. No overall/strict/verified display inversion found on the fresh path.
- **Empty/never-scanned scanned-empty**: never-scanned empty ⇒ honest 100.0 (`_perfect_score_is_honest`); scanned-but-empty ⇒ prior aggregate carried with `carried_forward` marks, no fabricated 100 (`_publish_nothing_measured`). All-wontfix inventory: overall 100.0 / strict = verified penalized (measured 100 slice: strict 98.0), matching docs.
- **Pool fractions**: no-subjective ⇒ 100% mechanical; all-zero mechanical effective weight ⇒ 100% subjective; one genuinely assessed 0.0 dimension correctly engages the subjective pool (overall 25.0 at mechanical 100). Sample dampening `min(1, checks/200)` matches docs ("50 checks → 25%").
- **Documented weights**: mechanical dimension weights (2/1/1/1/1), subjective weights (sum 123, elegance/contracts/type-safety dominant), confidence weights (1.0/0.7/0.3, default medium), file-cap tiers (1.0/1.5/2.0 at 3/6), and excluded zones `{test, config, generated, vendor}` all match `docs/scoring.md` tables. File-based detector list matches policy `_FILE_BASED_POLICY_DETECTORS`.
- **Synthesized denominator units**: check-based = finding count, file-based = distinct files, loc-weighted = per-file loc-weight sum (rollups summed, others maxed); published potential always wins; zero-weight loc findings abstain instead of fabricating 100. `holistic` 10× (`HOLISTIC_MULTIPLIER`) is display-ranking only (`base/output/issues.py:19`), correctly not charged in score denominators (`detection.py:188-192` rationale is sound).

## Top 5 (priority order)

1. **S1** — Synthesize denominators from verified-counted findings too; today unverified `fixed` debt with no published potential scores verified = 100.0 silently. (`state_integration_denominators.py:29,116`)
2. **S2** — Enforce `verified <= strict` for carried/corrupt payloads: missing verified key must fall back to strict (not lenient), and backfill `verified_strict_score` on carry. Measured inversion 66.7 strict vs 93.3 verified. (`results/health.py:184`, `state_integration_dimensions.py` `_carried_forward_dimension`)
3. **S4** — Unreadable subjective score ⇒ placeholder, not measured 0.0. One corrupt dict costs 75 headline points. (`subjective/core.py:61-82,236`)
4. **S3** — Fix `compute_score_bundle` aggregates to exclude/zero placeholders (0.0 empty-inventory overall contradicts the documented 100.0 empty rule); remove the in-place mutation surprise in materialization. (`results/core.py:165-173`)
5. **S5** — Average by-language channels over a common subset so the display layer cannot manufacture `verified > strict`. (`app/commands/helpers/by_language.py:177-200`)
