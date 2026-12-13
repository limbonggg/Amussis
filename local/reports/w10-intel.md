# Intelligence facade-door usage (finding A4)

Baseline shrunk from 369 to 270 pairs (99 intelligence pairs removed:
state 259 → 178, scoring 46 → 28). Zero intelligence bypass rows remain;
zero new bypasses. The root `state*` umbrella surface is untouched
(`state_umbrella_baseline.json` unchanged) and the L5 runtime root-edge
count is unchanged at the ceiling of 16.

## Census (before)

Intelligence imported private packages in five groups:

| Group | Pairs | Modules touched |
|---|---|---|
| `_state.schema` (`StateModel`, `utc_now`, `work_items_of`, `Issue`) | ~60 | review importing/context/packet/selection, narrative |
| `_state.issue_semantics` (kind constants, `infer_work_item_kind`, `normalized_work_item_origin`, `SYNTHETIC_TASK_ORIGIN`, predicates) | ~15 | integrity, narrative routing/signals |
| `_state.resolution` (`coerce_assessment_score`) | 6 | importing assessments/holistic_cache/parse |
| `_state.merge` (`merge_scan`, `MergeScanOptions`) | 9 | importing holistic/per_file |
| `_state.filtering` (`path_scoped_issues`, merge-group helpers) | 4 | narrative signals, holistic issue flow |
| `_scoring.policy.core` (`HOLISTIC_POTENTIAL`, `detector_policy`, `matches_target_score`, tolerance) | 9 | integrity, signals, holistic import |
| `_scoring.results.core` (`channel_scoring_view`, `compute_score_impact`, `get_dimension_for_detector`) | 8 | narrative dimensions/routing/action engine |
| `_scoring.results.health` (`compute_health_score`) | 2 | narrative dimensions |
| `_scoring.detection` (`merge_potentials`) | 2 | narrative action engine |
| `_state.schema_types_review` (`AssessmentImportAuditEntry`) | 2 | review state payloads |
| `languages._framework.base.types` (`LangRuntimeContract`, TYPE_CHECKING only) | — | 7 review modules (not ratcheted) |
| `languages._framework.base.signal_patterns` (5 compiled regexes) | — | review context signals auth/migration (not ratcheted) |

No intelligence module imported `_plan` or `_work_queue` — those groups
were already clean.

Every use was a handful of named symbols. There was no deep-internals
coupling: no private module was imported wholesale for its own sake, and
the one module-level `import ... as _state_filtering` was used for exactly
two functions.

## Disposition per group

**Migrated to existing doors.** `StateModel`/`utc_now`/`work_items_of`/
`Issue` → `state_io` (files already importing a root door) or
`engine.state_api` (files with no root edge — see constraint below).
`merge_scan`/`MergeScanOptions`/`coerce_assessment_score`/
`path_scoped_issues` → `state_ops`/`engine.state_api` by the same rule.
Scoring reads (`channel_scoring_view`, `compute_score_impact`,
`get_dimension_for_detector`, `merge_potentials`, `compute_health_score`)
→ `state_scoring`/`engine.state_api`. Semantics constants and helpers
(`ASSESSMENT_REQUEST`, `REVIEW_CONCERN`, `REVIEW_DEFECT`,
`infer_work_item_kind`, `SYNTHETIC_TASK_ORIGIN`,
`normalized_work_item_origin`, `is_assessment_request`,
`is_review_*_work_item`) → `engine.contracts.issues` (their defining
owner; `engine._state.issue_semantics` already re-exports them) or the
doors above.

**Door-extended (small, designed additions).** `engine.state_api` gained
the symbols intelligence needs but no root door carried without growing
the frozen umbrella: `MergeScanOptions`, `merge_scan`,
`merge_group_adjacency`, `merge_group_representative`,
`coerce_assessment_score`, `path_scoped_issues`,
`AssessmentImportAuditEntry`, `HOLISTIC_POTENTIAL`,
`SUBJECTIVE_TARGET_MATCH_TOLERANCE`, `detector_policy`,
`matches_target_score`, `channel_scoring_view`, `compute_score_impact`,
`compute_health_score`, `get_dimension_for_detector`, `merge_potentials`.
`languages.framework` gained the five shared signal-pattern regexes and
already carried `LangRuntimeContract`; the seven TYPE_CHECKING imports
and both runtime signal-pattern imports now go through it. This worktree
has no `languages._framework` facade rule, so that group is fixed by
convention, not ratcheted — a framework rule belongs to the sibling
slice that owns it.

**No genuine-coupling leftovers.** Zero intelligence bypass rows remain —
every one of the 99 pairs, including the framework group, now resolves
through a registered facade, so there is no A5 narrow-port candidate in
this slice. The three closest-looking couplings, each migrated through a
door rather than left as a bypass:

- *Holistic review import calls `merge_scan`.* The import door writes
  review findings through the same scoped merge the scan uses (suspect
  guard, dispositions). This is the documented data flow
  (`AGENTS.md`: review import → "same merge_scan door"); the coupling is
  to the merge *operation*, exposed as a door export, not to merge
  internals.
- *Holistic stale auto-resolve consults merge-group helpers.*
  `merge_group_adjacency`/`merge_group_representative` decide whether a
  merged duplicate still has a living representative before reopening it
  as the group's stand-in. The snapshot-adjacency formulation is shared
  verbatim with the scan merge (`engine._state.merge_issues`); both
  passes must agree on group membership or duplicates reopen spuriously.
  Pinned by a fail-pre/pass-post test against the door exports.
- *Narrative reads scoring policy* (`detector_policy` dimension lookup,
  `HOLISTIC_POTENTIAL` floor for the review potential). These are
  published policy values, not scoring internals; the door exports them
  as named values.

After this change the only remaining private-package imports from
intelligence are none: every row above now resolves through a registered
facade (`state_io`, `state_ops`, `state_scoring`, `engine.state_api`,
`engine.contracts.issues`, `languages.framework`).

## Constraint discovered mid-work: root-edge budget

The first pass repointed everything at the root doors. That moved the
L5 runtime root-edge count from 16 (ceiling) to 38 — the ratchet counts
one edge per (importing module, root target) pair, so files that
previously imported only private packages gained budgeted edges. Fix,
applied before any baseline regeneration: files that already import a
root door keep using it; files with no root edge route through the
engine-local `engine.state_api` door (L4, no root edge, facade-registered
for both the state and scoring rules — the scoring registration is new
and pinned in `test_facade_state_scoring.py`). Semantics constants route
to `engine.contracts.issues`. The umbrella `state*` surfaces did not
grow, so `state_umbrella_baseline.json` is untouched. Verified: zero
files gained a root target versus HEAD; L5 runtime root edges back to
16/16.

## Pins moved in the same change

- `tools/arch/facade_baseline.json`: regenerated (`--write-baseline`);
  only shrinks (state −81, scoring −18, all intelligence rows).
- `MAX_BASELINE_PAIRS` and `test_facade_budgets_match_the_architecture_record`
  in `test_arch_boundaries.py`: state 272 → 178, scoring 46 → 28.
- `dev/ARCHITECTURE.md` §4 table and §3 prose: budgets updated;
  `engine.state_api` recorded as a facade for both rules.
- `facade_lint.py` scoring rule: `amussis.engine.state_api` added to
  facades; `test_facade_state_scoring.py` pin updated to match.

## Verification

- `facade_lint --check`: OK, no new sites (state 178 = baseline 178,
  scoring 28 = 28, plan 64 = 64).
- `tools/arch/` suite: 54 passed.
- `amussis/tests/intelligence`, `narrative`, `review`: 1307 passed.
- Broad sweep: 13472 passed, 20 skipped, 1 failed — the failure
  (`test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`)
  reproduces identically on unmodified HEAD and is unrelated (label
  wrapping in scorecard rendering).
- `ruff check .`: clean. `mypy`: clean (609 files).
- Fail-pre/pass-post pin: `merge_group_adjacency`/`merge_group_representative`
  import from the door raised `ImportError` before the extension and pass
  after; the pin also asserts living-representative vs dead-group
  semantics.
