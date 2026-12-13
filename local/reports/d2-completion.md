# D2 completion — evidence discrimination + duplicate visibility + auth collector gap

Branch `feat/evidence-discrimination` in `/home/viclatez/w-d2`. All three
items implemented, measured, and gated. No scoring behavior changed;
`merge_decision` untouched (0-line diff, verified).

## Item 1 — per-dimension ranking + pool-scaled quota

Ranking lives in three modules (filesize ratchet): facade
`prepare_batches_ranking.py` (registry + `rank_evidence_for_dimension` +
spread), leaf `prepare_batches_ranking_helpers.py` (signal accessors),
sibling `prepare_batches_ranking_scores.py` (second-half scorers).
20 rubric-justified scorers, one per dimension, rerank the shared family
pool inside `attach_evidence_manifest` — the single choke point. No file
enters the pool; files leave only via quota. Sort is total/deterministic
(score desc, pool position, path). Scorers read only signals the holistic
context already carries (typed-dict violations, wrappers, facades,
wide-param bags, deferred-import density, complexity/dead-code/signal-
density, sibling outliers, exception hotspots, critical-untested, sync/async
mix, module-I/O, mutable globals, structure profiles, auth coverage/patterns),
each weighted from the dimension's own `look_for` rubric entries in
`languages/_framework/review_data/dimensions.json`. Two refinements matter:

- **Exclusivity discount**: a file carrying other dimensions' primary
  signals but none of this dimension's own scores below unscored files, so
  quota retains dimension-own evidence instead of one shared hot core.
- **Equal-score directory spread** (`_spread_equal_scores`): within each
  equal-score run only, interleaves one file per parent directory per
  round. Never crosses a score boundary. This preserves the
  nested-mixed-strategy contract (every signaled directory keeps a
  representative in any prefix) without the overlap regression a
  whole-list round-robin caused in simulation (max Jaccard 0.571).

Quota is pool-scaled: `min(25, ceil(pool/2))`, floored at 3, bounded by the
100 cap (`_dimension_quota` in `prepare_batches_builders.py`). Fixed quotas
were simulated on the baseline protocol first: fixed 28 leaves four
same-family groups set-identical (small pools never bind) and beats the
baseline max by only 0.003; halving discriminates at every pool size.
`evidence_files_truncated` = collector-pool-minus-emitted (150-file pool →
125 dropped at quota 25), cap drops included — never silent.

### After-measurement (same protocol as `evidence-quality-measurement.md`)

Fixture: pytest `31c93e405dc606df16555c12e75f86052e58a2ec`, `src/` (81 files).
Exact reproduction:

```bash
git clone --depth 1 https://github.com/pytest-dev/pytest.git /tmp/fixture-evidence/fixture
cd /tmp/fixture-evidence/fixture
git fetch --depth 1 origin 31c93e405dc606df16555c12e75f86052e58a2ec
git checkout 31c93e405dc606df16555c12e75f86052e58a2ec
PYTHONPATH=/home/viclatez/w-d2 AMUSSIS_ROOT=/tmp/fixture-evidence/fixture \
  /home/viclatez/w-d2/.venv/bin/python -m amussis scan --lang python --path src --no-badge
PYTHONPATH=/home/viclatez/w-d2 AMUSSIS_ROOT=/tmp/fixture-evidence/fixture \
  /home/viclatez/w-d2/.venv/bin/python -m amussis review --prepare --path src
# recompute from .amussis/query.json investigation_batches[].evidence_files
# (Jaccard = |A∩B|/|A∪B|; cross-family = pairs in different collector families,
# 149 pairs over the 19 non-empty dimensions, as in the baseline report)
```

> Note: `PYTHONPATH` is required — the worktree venv's editable install
> resolves to the main checkout, so a bare invocation measures the baseline
> code, not this branch. Scan was a no-op here only because prepare re-derives
> context from the scanned state; on a fresh fixture run scan first as above.

| Metric | Before (frozen) | After | Delta |
|---|---|---|---|
| Dimensions with byte-identical evidence (abstractions family) | 5–6 (54 files, 100% shared) | **0** (no order- or set-identical groups anywhere) | eliminated |
| Identical same-family groups (all families) | 6 groups (22 pairs at J=1.000) | **0 groups** | eliminated |
| Max cross-family Jaccard | 0.455 | **0.375** | −0.080 (−18%) |
| Median cross-family Jaccard | 0.224 | **0.107** | −52% |
| Mean cross-family Jaccard | 0.206 | **0.136** | −34% |
| Mean evidence files / dimension (pytest) | 589 slots / 70 distinct (mean degree 8.41) | 286 slots / 64 distinct (mean degree 4.47) | −51% slots |
| Per-dim unique-file share | 0 for all 20 dims | >0 for 4 dims (abstraction_fitness 0.04, logic_clarity 0.04, mid_level_elegance 0.08, test_strategy 0.16); 6 dimension-unique files total | >0 |
| `authorization_consistency` evidence | 0 (empty) | 0 on pytest (honest: zero auth-pattern hits in `src/`); >0 on patterns-only fixture (Item 3) | honest |

Per-dimension listed counts after: abstractions dims 25 (pool 54, trunc 29),
testing_api 19 (pool 37), conventions 14 (pool 27), workflow_seams 12
(pool 24), package_org 9 (pool 17), state_design 7 (pool 14), arch_coupling 6
(pool 12), ai_debt 3 (pool 6, floor), authorization 0. Top cross-family pair:
`api_surface_coherence × dependency_health` 0.375; next `design_coherence ×
mid_level_elegance` 0.357.

Targets met: identical-evidence dims 5–6 → 0 (packet target 0–1); max
cross-family Jaccard measurably below 0.455 (0.375, and median halved);
per-dim unique share > 0.

Caveat (honest): pools of ≤6 files hit the 3-file floor, so very small
families emit half their pool — discrimination there relies on rerank order
+ spread, not truncation. At Django scale the ranker still sees the full
uncapped pool; emission stays ≤25/dimension, well under the cap.

## Item 2 — warn-only cross-dimension duplicate visibility

New module `importing/cross_dimension_duplicates.py`, wired in
`import_holistic_issues` right after `validate_and_build_issues`, lines
appended to the existing `diff["warnings"]` channel and rendered by
`report_review_import_outcome` (`Warning: …` per line in import output,
plus the existing stderr logger line).

- Match rule: same target file (issue `file`/`concern_file`, else first
  `related_files` entry), different dimensions, normalized-summary word-set
  Jaccard ≥ 0.9 (exact-or-near-exact). Conservative by design: independent
  descriptions of the same defect converge on near-identical wording;
  distinct defects on one file rarely share 90% vocabulary.
- Annotation: `detail.cross_dimension_flags` (other dimensions) +
  `detail.cross_dimension_duplicate_of` (other issue ids) on both records.
- Zero disposition effect: no status, score, or merge change.
  `merge_decision._same_issue_concept` still returns False across dimensions
  (pinned by `test_annotation_has_zero_merge_effect`).
- **Fingerprint invariant (architect-flagged, fixed)**: annotation writes
  `detail` before merge, and `detail` feeds `issue_suppression_fingerprint`
  (`engine/_state/filtering.py` `_stable_detail`), so the two annotation keys
  (`cross_dimension_flags`, `cross_dimension_duplicate_of`) are added to
  `_FINGERPRINT_EXCLUDED_DETAIL_KEYS` with a comment marking them
  informational-only. Verified no other consumer hashes `detail` without the
  same exclusion (grep over dedup/merge/suppress paths: the fingerprint is
  the sole `detail` hasher; `summary_hash` covers the summary text only).
  Pin: `test_annotation_preserves_suppression_fingerprint` asserts
  byte-identical fingerprints before/after annotation on the same finding.

End-to-end proof (synthetic fixture `/tmp/fixture-auth`, two findings on
`src/policy.py` with identical summaries under `abstraction_fitness` /
`logic_clarity`, one distinct `type_safety` finding): both records persisted
with flags/dupe-of, distinct record unflagged, all statuses `open`, import
output printed both `Warning:` lines. Capsys pin:
`test_report_review_import_outcome_renders_diff_warnings`.

## Item 3 — authorization collector gap

`_authorization_files` (`prepare_batches_collectors_structure.py`) now
appends auth-pattern files (max of `auth_guard_patterns`/`auth_patterns`/
`auth_usage_patterns` counts) strongest-first, still gated by
`is_auth_runtime_path`. Route/service/RLS signals keep priority (patterns
only append); a corpus with truly no auth signal stays honestly empty.

Proof:
- Unit pins: patterns-only → `['src/guard.py', 'src/check.py']`; no signals → `[]`.
- E2E fixture (auth guards/lookups, no web routes): holistic `authorization`
  section = `{'auth_patterns': {'src/policy.py': 5, 'src/service.py': 3}, …}`;
  prepared `authorization_consistency` evidence =
  `['src/policy.py', 'src/service.py']` (was `[]`).
- pytest `src/` genuinely has zero auth-pattern hits (`authorization: {}`),
  so empty there remains correct — the gap was routeless corpora that *do*
  carry patterns.

## Gates (this branch, `.venv` in-tree)

| Gate | Result |
|---|---|
| `make lint` | pass |
| `make typecheck` | pass (621 files) |
| `make arch` | pass (3 contracts kept) |
| `make ci-contracts` | pass (21 + 1) |
| `make sync-docs` + bundled-sync tests | pass (SKILL v38 → v39, stamp + `SKILL_VERSION` moved together) |
| Filesize ratchet (`tools/arch/test_filesize_ratchet.py` + lint `--check`) | pass — ranking split into facade (356 lines) + helpers leaf (113) + scores sibling (223), all ≤500; acyclic (leaf imported by both, neither imports the other; runtime-cycle ratchet green) |
| Scoped final: `review/` + `intelligence/` + `commands/review/` + `tools/arch/` | **1506 passed** |
| Full suite (`pytest -q`) | **13,512 passed**, 20 skipped, 1 pre-existing failure (below) |

Commands run (worktree `/home/viclatez/w-d2`, venv in-tree):

```bash
make lint
make typecheck
make arch
make ci-contracts
.venv/bin/python tools/arch/filesize_lint.py --check
.venv/bin/python -m pytest amussis/tests/review/ amussis/tests/intelligence/ \
  amussis/tests/commands/review/ tools/arch/ -q   # 1506 passed
.venv/bin/python -m pytest -q                      # 13512 passed, 20 skipped, 1 failed (pre-existing)
```

Note: the first broad run surfaced one pre-existing contract pin
(`test_nested_error_strategy_directories_do_not_collide_and_yield_evidence`)
that the half-pool quota legitimately breaks at the emission layer; fixed
in the ranker (equal-score spread), not by weakening the pin. The single
full-suite failure,
`test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`,
reproduces identically on untouched main (PIL/font environmental, exempt
per shared contract) — not caused by this branch.

## Docs / changelog

- `docs/SKILL.md` (v39) + `amussis/data/global/` synced via `make sync-docs`:
  dimension-curated evidence semantics, quota/truncation disclosure,
  warn-only duplicate annotation.
- `CHANGELOG.md` `[Unreleased] → Changed`: all three behaviors.
- `AGENTS.md`: no command/convention/structure change requiring an update.

## Files changed

New (5 files):
- `amussis/intelligence/review/prepare_batches_ranking.py` — facade: scorer registry, `rank_evidence_for_dimension`, `_spread_equal_scores` (356 lines).
- `amussis/intelligence/review/prepare_batches_ranking_helpers.py` — leaf helpers (`_num`, `_items`, `_paths`, `_complexity_scores`, `_signal_density`, `_exclusivity`); imports neither sibling (113 lines).
- `amussis/intelligence/review/prepare_batches_ranking_scores.py` — second-half scorers incl. `_score_dependency_health` (moved here so cross-module scoring stays one-directional) (223 lines).
- `amussis/intelligence/review/importing/cross_dimension_duplicates.py` — warn-only annotation.
- `amussis/tests/intelligence/test_cross_dimension_duplicates_direct.py` — annotation/merge/fingerprint pins.

Modified (12 files, `git diff --stat` verified):
- `prepare_batches_builders.py` — pool-scaled quota at the choke point.
- `prepare_batches_collectors_structure.py` — auth-pattern fallback.
- `engine/_state/filtering.py` — fingerprint exclusion (`cross_dimension_flags`, `cross_dimension_duplicate_of` in `_FINGERPRINT_EXCLUDED_DETAIL_KEYS`).
- `importing/holistic.py` — annotation wiring; `app/.../results.py` — `diff["warnings"]` render.
- `skill_docs.py` + `docs/SKILL.md` + bundled copy (SKILL v39, synced).
- `CHANGELOG.md` `[Unreleased] → Changed` (3 entries).
- Tests: `test_batch_evidence.py`, `test_review_import_prepare_split_direct.py`, `test_review_importing_support_direct.py` (quota/order/render pins updated; discrimination, determinism, fallback, fingerprint pins added).

No commits made (branch worktree only); nothing pushed.
