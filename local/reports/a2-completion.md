# A2 — `_plan` god-package split: completion report

Branch `fix/plan-package-structure` in `/home/viclatez/w10-a2`, based on the
narrow-ports tip (`81e3826`). No commits, as instructed.

## Final package map

Root of `amussis/engine/_plan/` now contains exactly `__init__.py` plus seven
subpackages — **18 `.py` root files at HEAD → 0 god files** (`git ls-tree`
HEAD: 18 `.py` + 5 subpackage dirs; 78 files total → 84 after structural
splits; every former root module has a domain owner):

| Subpackage | Files | Owns |
|---|---|---|
| `schema/` | 6 | constants, skip policy, defaults/repair/validation, migration ladder |
| `operations/` | 18 | queue/skip/cluster/meta/lifecycle mutations, promoted IDs, commit tracking, merged steps module, state surface, workflow resolution; `cluster/` subdomain (membership, semantics, strategy, auto, sync, issue_sync) + `cluster_ops` |
| `lifecycle/` | 6 | display-phase derivation (facade-exempt), coarse mode (`mode.py`), persisted refresh markers (`refresh_markers.py`) |
| `persistence/` | 5 | plan document door split: `locking`, `document`, `backup`, `write` |
| `policy/` | 5 | subjective/stale/project policy, execution constraints |
| `sync/` | 15 | reconcile door + `reconcile_core`, pipeline, post-scan, review import, workflow/triage sync |
| `triage/` | 28 | triage domain incl. new `coverage.py` owner, `plan_state_access` returned here |

## Moves (clean cutover, no compatibility re-exports left behind)

1. `constants.py` → `schema/constants.py`; `skip_policy.py` → `schema/skip_policy.py`
2. `cluster_membership/semantics/strategy.py` → `operations/cluster/{membership,semantics,strategy}.py`;
   `operations/cluster.py` → `operations/cluster_ops.py` (name collision resolved by rename, all callers repointed)
3. `promoted_ids.py` → `operations/`; `commit_tracking.py` → `operations/`
4. `step_parser.py` + `step_completion.py` merged → `operations/steps.py` (single owner, one `__all__`)
5. `refresh_lifecycle.py` split → `lifecycle/refresh_markers.py` (persisted markers/migration) +
   `lifecycle/mode.py` (board/mode/display shim); the sole-writer AST pin in
   `test_refresh_lifecycle.py` repointed to the markers module
6. `persistence.py` (657 lines) split → `persistence/{locking,document,backup,write}.py`;
   package `__init__` re-exports the full former surface so importers are unchanged
7. `auto_cluster.py`, `auto_cluster_sync.py`, `auto_cluster_sync_issue.py` → `operations/cluster/{auto,sync,issue_sync}.py`
8. `scan_issue_reconcile.py` (738 lines) → `sync/reconcile_core.py` (supersession core) + `sync/reconcile.py` (door)
9. `workflow_resolution.py`, `state_surface.py` → `operations/`; `plan_state_access.py` → `triage/`

## Pre-work (recon delegates, re-derived post-ports)

- **Promotions done first**: `_remove_id_from_lists` → `remove_id_from_lists`
  (operations/queue), `_dimension_name_for_issue` → `dimension_name_for_issue`
  (triage/strategist_trajectories); all in-package callers repointed.
- **`triage/review_coverage.py` deleted.** Post-ports its eight snapshot
  delegates were pure pass-throughs to `plan_triage`; callers (stages/helpers,
  completion_decisions, tests) now import `triage/snapshot` directly. Its five
  genuine owners moved to the new `triage/coverage.py` (`open_review_ids_from_state`,
  `triage_open_review_ids_from_state`, `has_open_review_issues`,
  `clear_active_triage_issue_tracking`, `sync_undispositioned_triage_meta`);
  `ensure_active_triage_issue_ids` stays with `triage/lifecycle`.
- **`triage/plan_state_access.py` direction reversed**: its protection import now
  targets `triage/protection` directly (no facade round-trip).
- **`completion_decisions` routing directed**: playbook/parsing/snapshot/coverage
  imported directly instead of via `plan_triage`.
- Residual intra-package facade imports eliminated entirely: `observe_batches`
  (TriageInput from prompt), `reflect_accounting` (extract_issue_citations from
  parsing), `stage_queue` (purge_ids from operations.lifecycle), validation
  modules (cluster_issue_ids from membership), type imports from
  `contracts.plan_types`. **Zero `plan_state`/`plan_ops`/`plan_triage` imports
  remain inside `_plan`.**

## Split-order deviations (documented evidence)

Recon order: schema → triage_core → lifecycle → operations → persistence →
policy → sync → triage. Actual order followed it with these deviations, each
forced by a verified cycle or ownership fact:

1. **Cluster trio moved with operations, before persistence.** Cluster semantics
   has zero plan-internal dependencies; moving it early kept every step acyclic.
2. **Persistence split before operations completion.** The 657-line module was
   the filesize-ratchet's largest plan entry; splitting it was prerequisite to
   landing the cluster moves without new >500 modules.
3. **`scan_issue_reconcile` split into core+door** instead of a plain move —
   a plain move would have kept a 738-line baseline entry; the recon's
   "split finer" rule required the two-module split.
4. **`workflow_resolution`/`state_surface`/`plan_state_access` last.** They are
   the root's remaining god files only after their dependencies (operations,
   triage coverage) exist; moving them earlier would have created upward edges.

## Facade contract

- Public `__all__` of `plan_state` (59→61), `plan_ops` (78→92),
  `plan_triage` (165 unique entries; 166 with a pre-existing
  `TriageScopeCorrupt` duplicate at HEAD, preserved): **zero names removed**;
  additions are the symbols
  `_work_queue`/`_state` now legitimately consume through the facades
  (cluster semantics helpers, lifecycle phase vocabulary, markers readers,
  promoted candidate, `open_review_ids`).
- Consumers outside `_plan` unchanged except: `_work_queue` and `_state`
  modules rerouted from direct `_plan.*` imports to the public facades
  (function-local where module-scope would close an all-scope SCC — see below);
  `_state/recovery.py` keeps **one** pinned direct pair
  (`schema.skip_policy.skip_kind_state_status`, function-local) because the
  facade route closes a verified 5-module runtime SCC
  (recovery → plan_ops → cluster_ops → state_io → _state.persistence → recovery).
- Dead `TYPE_CHECKING` import block removed from `plan_ops` (49 lines, no
  annotation uses; the lazy map is the registry). `__all__` now uses the
  `*_LAZY_EXPORTS` spread pattern (ruff F822 clean).
- Cold-import cycle break in `triage/protection.py`: the `schema.skip_policy`
  import moved below the persisted-record key constants, so
  `import ...triage.protection` first no longer fails via
  schema → version_upgrades → normalize → protection (partial module).
  Verified cold imports for protection/normalize/version_upgrades and the
  protection-gate suites.
- One cycle break in `operations/cluster_ops.py`: `state_io` import replaced
  with the narrow contracts ports (`contracts.state_reads`/`state_types`) —
  same behavior, removes the root edge that closed the SCC.

## Ratchets (all shrink-only, verified)

- **Facade baseline**: plan 64 → **2** (the single recovery pair, module +
  symbol entries). `MAX_BASELINE_PAIRS["plan"]` 64→2; `dev/ARCHITECTURE.md`
  facade table updated to match.
- **Filesize baseline**: 55 → 53 entries; `persistence.py` (657) and
  `scan_issue_reconcile.py` (740) left the oversized set; no new >500 modules,
  no growth (verified by diff: 2 removed, 0 added, 0 grew). Pins in
  `test_filesize_ratchet.py` shrunk accordingly.
- **Upward edges**: 5 (unchanged). Root edges at or under budget.
- **Cycles**: runtime 3 modules / largest 3 / cross-layer 0 (at budget);
  all-scope 17 / 7 / 0 (identical to pre-change HEAD). The intermediate
  18-module intra-L4 all-scope SCC created by module-scope `_work_queue →
  plan_ops` edges was resolved by (a) function-local facade imports in
  `_work_queue` (matching the codebase's deferred-import pattern and the
  pipeline's existing deferral to `work_queue`), and (b) removing plan_ops'
  dead TYPE_CHECKING sync imports. Verified with `--drop` simulations at each step.

## Gates

- `make lint` — clean (ruff, whole tree)
- `make typecheck` — clean (617 files)
- `make arch` — 3 contracts kept
- `tools/arch/` suite — 60 passed; `facade_lint --check` and
  `filesize_lint --check` clean
- `make tests` (broad sweep) — 13,495 passed, 20 skipped, **6 failed**:
  - 5 persistence monkeypatch-seam failures found and **fixed** (seams
    retargeted to owning submodules: `safe_write_text` → `persistence.write`,
    `empty_plan` → `persistence.document`; suites green after fix)
  - 1 scorecard rendering failure **reproduces on pristine HEAD**
    (`test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`,
    PIL 13.0.0 present) — pre-existing/environmental, not caused by this change
- `make scan-blobs` — clean
- `plan` suites: 911 passed; plan-command suites: 1,120 passed; sync-split
  direct module suite: green after restoring `__all__` order in `sync/reconcile`

## Residual risk / notes

- `make ci-fast` — completed: 13,500 passed, 20 skipped, only the
  pre-existing scorecard failure (reproduces on pristine HEAD).
- The two remaining direct `_state → _plan` pairs and the 18→0 SCC work are
  documented above; no other bypasses remain.
- Files changed: ~150 (moves staged as renames; new split modules untracked
  until the integrator adds them).
