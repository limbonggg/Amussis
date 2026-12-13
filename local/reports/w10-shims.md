# W10 state-shim ratchet — census, shrink, migration

Worktree `/home/viclatez/w10-shims`, branch `fix/state-shim-ratchet`. Scope: the
five root `state*.py` shims (`state`, `state_io`, `state_ops`, `state_scoring`,
`state_score_snapshot`) plus the engine-local door `engine/state_api.py`.
No commit made (architect integrates). Findings are labelled A3 below for
traceability in this report only.

## 1. Importer census (AST walk, whole tree)

Method: `ast` walk of every `.py` under `amussis/` (runtime + tests) and
`tools/`, collecting (a) `ImportFrom` from each door, (b) attribute loads on
aliases bound to a door (`from amussis import state as state_mod` /
`import amussis.state as …`). Shim definitions excluded from importer counts.
Docs under `docs/ dev/ reference/` grepped for `state_mod.` / umbrella imports:
zero hits.

| Door | Runtime files | Test files | Runtime files by layer |
|---|---|---|---|
| `amussis.state` (umbrella) | 18 | 66 | L6 app 17, L4 engine 1 |
| `amussis.state_io` | 138 | 15 | L6 79, L5 23, L3 14, L2 11, L4 8, ROOT 2, L0 1 |
| `amussis.state_ops` | 37 | 2 | L6 33, L5 2, L4 1, ROOT 1 |
| `amussis.state_scoring` | 28 | 2 | L6 21, L5 4, L4 2, ROOT 1 |
| `amussis.state_score_snapshot` | 9 | 5 | L6 5, L4 2, ROOT 2 |
| `amussis.engine.state_api` | 2 | 0 | L4 1 (`_plan/sync/review_import`), L5 1 (`intelligence/review/importing/holistic_issue_flow`) |

Umbrella runtime importers (17 L6 + 1 L4) and the names each consumes:

- `app/commands/autofix/apply_flow` — StateModel, mutate_state, score_snapshot
- `app/commands/helpers/guardrails` — match_issues
- `app/commands/plan/override/resolve_workflow` — load_state
- `app/commands/plan/override/skip` — resolve_issue_ids
- `app/commands/resolve/apply` — resolve_issues, score_snapshot
- `app/commands/resolve/selection` — ScoreSnapshot, score_snapshot
- `app/commands/scan/coverage` — StateModel, utc_now
- `app/commands/scan/helpers` — make_issue
- `app/commands/scan/plan_reconcile_progression` — StateModel
- `app/commands/scan/plan_reconcile_scores` — StateModel
- `app/commands/scan/preflight` — load_state
- `app/commands/scan/reporting/agent_context` — ScoreSnapshot, score_snapshot
- `app/commands/scan/reporting/integrity_report` — score_snapshot
- `app/commands/scan/reporting/summary` — ScoreSnapshot, score_snapshot
- `app/commands/scan/wontfix` — StateModel, make_issue
- `app/commands/show/scope` — apply_issue_noise_budget, resolve_issue_noise_settings
- `app/commands/suppress` — StateModel, remove_ignored_issues, score_snapshot
- `app/output/dimensions` — passes the umbrella module itself to
  `presentation.show_detector_progress(state_mod=…)`; `presentation.py` calls
  `state_mod.path_scoped_issues(...)` through a structural Protocol.
- `engine/_work_queue/synthetic_workflow` (L4, lazy import) —
  scan_metrics_available, score_snapshot

26 umbrella names had ≥1 importer at census time (runtime or test); 55 had
zero importers anywhere (runtime, tests, tools, docs) — see §2. After the
§3 migration the L4 consumer no longer uses the umbrella, so
`scan_metrics_available` has zero remaining umbrella importers
(applications import it from `state_io`; tests from `_state.schema`) and
was removed in the same change: 56 removed, 25 kept.

Live umbrella names by importer count (files, runtime+test):
empty_state 55 (test-only), load_state 21, make_issue 21, save_state 21
(test-only), MergeScanOptions 17 (test-only), merge_scan 15 (test-only),
score_snapshot 8 (runtime), resolve_issues 7, StateModel 6 (runtime),
ScoreSnapshot 5, ensure_state_defaults 3 (test-only), find_suspect_detectors 2
(test-only), apply_issue_noise_budget 2, remove_ignored_issues 2,
resolve_issue_ids 2, resolve_issue_noise_settings 2, validate_state_invariants
2 (test-only), match_issues 1, mutate_state 1, path_scoped_issues 1,
resolve_issue_noise_budget 1 (test-only), resolve_issue_noise_global_budget 1
(test-only), scan_metrics_available 1 (runtime, the L4 consumer — removed
post-migration, see above), suppression_metrics 1 (test-only),
upsert_issues 1 (test-only), utc_now 1.

## 2. Dead-export removal (A3: 81 → 25)

Removed from `amussis/state.py` — zero importers through the umbrella in the
whole tree (AST census + `grep -w` across `amussis tools dev docs reference`):
CURRENT_VERSION, DEFAULT_ISSUE_NOISE_BUDGET, DEFAULT_ISSUE_NOISE_GLOBAL_BUDGET,
ConcernDismissal, DimensionScore, Issue, ScanMetadataModel, StateStats,
SubjectiveAssessment, SubjectiveIntegrity, append_progression_event,
build_plan_checkpoint_event, build_postflight_scan_event,
build_review_complete_event, build_scan_complete_event, build_scan_preflight_event,
build_triage_complete_event, coerce_assessment_score,
counts_toward_objective_backlog, ensure_work_item_semantics,
execution_log_ids_since, extract_review_payload_detail, get_objective_score,
get_overall_score, get_state_dir, get_state_file, get_strict_score,
get_verified_strict_score, has_saved_plan_without_scan, is_assessment_request,
is_defect_work_item, is_ignored, is_review_defect_work_item, is_review_work_item,
is_synthetic_id, issue_in_scan_scope, issue_suppression_fingerprint,
json_default, last_plan_checkpoint_timestamp, load_progression,
matched_ignore_pattern, maybe_append_entered_planning, maybe_append_execution_drain,
migrate_state_keys, objective_backlog_count, open_scope_breakdown,
progression_path, reconcile_saved_plan_skips, reconstruct_state_from_saved_plan,
refresh_scan_history_scores, scan_inventory_available, scan_metadata,
scan_metrics_available (post-migration dead, see §1), scan_path_of,
scan_reconstructed_issue_count, scan_source.

Every removed name remains exported by a canonical door (verified against each
door's `__all__`): state_io (CURRENT_VERSION, ConcernDismissal, DimensionScore,
Issue, ScanMetadataModel, StateStats, SubjectiveAssessment, SubjectiveIntegrity,
get_state_dir, get_state_file, json_default, migrate_state_keys,
scan_inventory_available, scan_metadata, scan_reconstructed_issue_count,
scan_source), state_ops (the remaining 33), state_score_snapshot/state_scoring
(get_objective_score, get_overall_score, get_strict_score,
get_verified_strict_score). Monkeypatch seams on the umbrella were checked:
the only patch targets were `amussis.state.score_snapshot` in the synthetic
workflow test (repointed, §3) and `state_mod.path_scoped_issues` /
`state_mod.load_state` / `state_mod.remove_ignored_issues` in tests — all
three names stay in the umbrella, untouched.

Deliberately kept at 25: every remaining name with a live test or runtime importer.
Test-only names (empty_state, save_state, MergeScanOptions, merge_scan,
ensure_state_defaults, find_suspect_detectors, validate_state_invariants,
resolve_issue_noise_budget, resolve_issue_noise_global_budget,
suppression_metrics, upsert_issues) stay because tests import them through
the umbrella; migrating ~66 test files to the doors is a mechanical follow-up
the ratchet now makes visible pair-by-pair, but it is not required to shrink
the surface further and was not mass-migrated here.

## 3. Migration (engine-internal only)

`engine/_work_queue/synthetic_workflow.py` was the sole L4 runtime umbrella
consumer (lazy `from amussis import state as state_mod` inside
`_measured_strict_score`). Migrated to the sanctioned engine door:

- `amussis/engine/state_api.py` gained `scan_metrics_available` (from
  `_state.schema`) plus the four score getters and `ScoreSnapshot` (from
  `_state.schema_scores`, the single implementation home). It deliberately
  does **not** import the ROOT `state_score_snapshot` shim: an earlier draft
  re-exported `score_snapshot` from that shim, which only relocated the
  root edge into the L4 door (7/7, zero slack). Building the snapshot from
  the getters keeps `state_api` ROOT-free.
- `synthetic_workflow.py` now imports `get_strict_score` +
  `scan_metrics_available` at module scope from `state_api` and returns
  `get_strict_score(state)` — identical to the old
  `score_snapshot(state).strict` (same getter); the lazy umbrella import is
  gone. Its two test patch sites now patch
  `amussis.engine._work_queue.synthetic_workflow.get_strict_score` (the
  module that looks the name up, per repo convention).

Root-edge effect: L4 runtime edges into ROOT drop 7 → 6 against the
ceiling of 7 — the `synthetic_workflow -> amussis.state` edge is eliminated,
not relocated. No budget changed.

Not migrated (by design): the 17 L6 app umbrella consumers. The umbrella is
the sanctioned L6 door; its pairs are pinned (29) so each future migration to
a canonical door shows up as a baseline shrink. The other six L4 ROOT edges
(`_plan/operations/cluster -> state_io`, `_plan/state_surface -> state_ops`,
`_plan/sync/pipeline -> state_scoring`, `_state/progression_events ->
state_score_snapshot` inside its own package, `planning/render ->
state_scoring`, `planning/types -> state_io`) were left alone:
`state_api` is deliberately narrow (schema access across `_`-package
boundaries), and widening it to absorb scoring/ops names would grow the
engine door instead of shrinking the surface. `state_api` is L4 itself, so
those edges move within L4 rather than disappearing.

## 4. Ratchet

New `tools/arch/state_umbrella_lint.py` + `state_umbrella_baseline.json` +
`tools/arch/test_state_umbrella_ratchet.py`, mirroring `facade_lint`:

- `surface`: each shim's exact `__all__` (umbrella 25, state_io 38,
  state_ops 51, state_scoring 20, state_score_snapshot 8), pinned by
  equality: adding a name fails, and removing one fails until the baseline
  is updated in the same change.
- `pairs`: runtime `importer -> amussis.state.<name>` pairs (29, all L6;
  `dimensions -> amussis.state.*` for the whole-module pass-through), also
  pinned by equality: a new umbrella importer fails, and a migrated pair
  fails until re-pinned in the same change.
- Shim consistency: a public name imported by a shim but not declared in its
  `__all__` fails, except three pinned pre-existing bindings
  (`state_ops`: recompute_stats, work_items_of — documented in that module;
  `state_score_snapshot`: scan_metrics_available — internal use) and private
  `_`-helpers. Pinning them keeps the check honest without growing any
  `__all__`.
- Door coverage: a name that leaves the umbrella must remain in a canonical
  door's `__all__`, so a shrink can never orphan a symbol.
- Root-module set: `amussis/state*.py` must stay exactly the known five.
- Self-probe test feeds synthetic sources through the collector/verdict
  (new export fails, new importer fails, removal-without-repin fails,
  lost-pair-without-repin fails, unchanged passes, canonical-door imports
  are not flagged) so the ratchet still bites after full migration.
- Registered in `pyproject.toml` `testpaths` (a reviewable decision per the
  comment there) and in `RATCHET_TESTS` in `test_arch_boundaries.py`;
  `test_ratchet_assertions_still_exist` now also resolves the umbrella pin
  by name in its own module.

Per-layer ROOT-edge budgets (`MAX_ROOT_EDGES` in `arch_graph.py`) verified to
cover all five shims: runtime L0 1/1, L2 10/10, L3 13/13, L4 6/7, L5 16/16;
L6 (155) and root-to-root (7) deliberately unbudgeted per
`UNBUDGETED_ROOT_SOURCES`. No budget was tightened or loosened.

## 5. What deliberately remains, and why

- 25-name umbrella: every name has a live importer. Shrinking further needs
  importer migration (17 L6 files, ~66 test files), not export deletion.
- `state_ops` declares 51 names and imports `recompute_stats`/`work_items_of`
  undeclared-by-design for `_plan`'s adapter; `state_score_snapshot` imports
  `scan_metrics_available` undeclared for its own `measured_score_snapshot`.
  Both are pinned exceptions, not new surface.
- Six L4 ROOT edges remain (see §3) — absorbing them into `state_api` would
  widen the narrow engine door; the umbrella shrink was the goal here.
- `testpaths` gained one entry; `test_arch_timing.py` remains outside by
  design (wall-clock, integration job only).

## 6. Gates

- `make lint` — pass. `make typecheck` — pass (608 files).
- `make arch` (import-linter) — 3 contracts kept.
- `make ci-contracts` — 10 + 1 passed.
- `tools/arch/` + `test_test_integrity.py` + synthetic workflow / score
  snapshot suites — 104 passed (includes umbrella ratchet, facade, boundary
  guards, and the anti-deletion guard with the new pin registered).
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/` —
  11654 passed, 20 skipped, 1 failed:
  `test_scorecard.py::…test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  — a pre-existing rendering-wrap failure (PIL present; the test runs image
  code and fails on a text-wrap assertion). Verified pre-existing: the same
  test fails identically on the unmodified tree (`git stash`, base
  `c7b3e8d`), so no new failures were introduced. Do not read the sweep as
  fully green — it is green except that one proven-pre-existing failure.

Files changed: `amussis/state.py`, `amussis/engine/state_api.py`,
`amussis/engine/_work_queue/synthetic_workflow.py`,
`amussis/tests/review/test_work_queue_synthetic_workflow_direct.py`,
`tools/arch/state_umbrella_lint.py` (new),
`tools/arch/state_umbrella_baseline.json` (new),
`tools/arch/test_state_umbrella_ratchet.py` (new),
`tools/arch/test_arch_boundaries.py`, `pyproject.toml`, `dev/ARCHITECTURE.md`,
`AGENTS.md`, `CHANGELOG.md`.
