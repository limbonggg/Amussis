# Narrow schema ports + intra-L4 cycle breaks (A5 + A7)

Branch: `fix/narrow-ports-cycles` in `/home/viclatez/w10-ports`. Zero behavior
change: persisted formats, public doors (`state_io`/`state_ops`/
`state_scoring`/`state_score_snapshot`, `plan_state`/`plan_ops`/
`plan_triage`, `work_queue`), and score math are untouched. This is a
pure dependency-direction refactor verified by the state roundtrip suites.

## Census (before, non-test)

360 import statements from `_state.schema*` / `_plan.schema*` tree-wide
(188 state-schema, 154 plan-schema, 17 submodule imports). Non-test
symbol-imports into the two god modules: 288 across 74 files, by consumer
cluster:

| Consumer cluster | Symbol-imports | Dominant symbols |
|---|---|---|
| `_plan` (incl. sync/triage/ops/policy) | 131 | `PlanModel` 37, `StateModel` 20, `ensure_plan_defaults` 15, `work_items_of` 12, `utc_now` 11 |
| `_state` internal | 84 | `StateModel`, `ensure_state_defaults`, `utc_now`, repair/migration helpers |
| `intelligence` (review/narrative) | 33 | `StateModel` 14, `work_items_of` 10, `utc_now` 7 |
| facades (`plan_state`, `state_api`) | 30 | full plan-shape surface + score getters |
| root shims (`state_io`, `state_score_snapshot`) | 32 | full schema surface re-export |
| `_work_queue` | 12 | `StateModel` 10 |
| `_scoring` | 8 | `StateModel` 4, `Issue`, `ensure_state_defaults`, `scan_source` |
| `_concerns` / `planning` | 4 | `StateModel`, `work_items_of` |

Tests dominate raw counts (`empty_state` 89, `empty_plan` 111 statements);
they were migrated too (see Residual).

## Port design (by consumption shape, 4 ports + 1 umbrella)

Definition sites moved to the L1 contracts layer (`engine/contracts/` —
already the home of `issues.py` work-item taxonomy and `zones.py`; L1
ports are importable from every layer ≥1 with no upward edge):

1. **`contracts/state_types.py`** (+ `state_types_issues.py`,
   `state_types_review.py` git-moved leaves) — the persisted state
   document shapes: `StateModel`, `StatePayload`, `ScanDiff`,
   `ScanMetadataModel`, `ScoringIntegrity`, and all nested
   score/review/assessment records. Pure `typing`. Consumed by queue,
   scoring, plan, narrative, and review readers (98 symbol-imports).
2. **`contracts/state_reads.py`** — shared read helpers extracted from
   `_state/schema.py`: `work_items_of` (the canonical work-item door),
   `scan_source`/`scan_metadata`/`scan_inventory_available`/
   `scan_metrics_available`/`scan_reconstructed_issue_count`,
   `preserve_integrity_target`. `_state/schema.py` re-exports them for
   its own internal callers; definition lives here (52 symbol-imports).
3. **`contracts/coverage_types.py`** — `ScanCoverageRecord` /
   `DetectorCoverageRecord` / `CoverageStatus`, defined once. The
   framework's `types_shared` now aliases these instead of duplicating
   the classes (5 direct imports + framework-wide aliasing).
4. **`contracts/plan_types.py`** — the persisted plan document:
   `PlanModel`, `PlanPayload`, nested entry records (`SkipEntry`,
   `Cluster`, `CommitRecord`, …), `PLAN_VERSION`, `EPIC_PREFIX`,
   `VALID_EPIC_DIRECTIONS`. Plan defaults/validation/ladder stay in
   `_plan/schema/` (89 symbol-imports).
5. **`contracts/plan_annotations.py`** — `get_issue_override` /
   `get_issue_description` / `get_issue_note` / `annotation_counts`
   (git-moved from `_plan/annotations.py`): pure readers over the
   persisted `overrides` mapping. This is the dependency-inversion
   leaf that lets `_work_queue` read annotations without crossing the
   plan facade (8 symbol-imports).

**Umbrella:** `engine/state_api.py` remains the L4 door and is now
explicitly an umbrella over the ports (documented in its docstring):
contracts issues/state_reads/state_types + `schema_scores` snapshot
reads (`ScoreSnapshot`, score getters, `json_default`). It stays small
by design; consumers prefer the typed ports directly.

**Persistence-internal remainder:** `_state/schema.py` keeps
`empty_state`, `ensure_state_defaults`, repair/migration ladder,
`validate_*`, `get_state_dir/file`, `CURRENT_VERSION`; `_plan/schema/`
keeps `empty_plan`, `ensure_plan_defaults`, `validate_plan`, queue-id
helpers, `VALID_SKIP_KINDS`, and the version ladder. Both re-export the
port shapes for internal callers only.

**Deleted:** `engine/_state/issue_semantics.py` (pure re-export shim;
all 30+ consumers now import `engine.contracts.issues` directly) and
`engine/_plan/annotations.py` (moved to contracts). No shims left
behind; every caller migrated clean.

## A5 measurement (facade baseline terms)

> Superseded by the Rebase section below (union measurements: state 14,
> scoring 25, upward ≤5). Figures here are the pre-rebase old-base numbers.

| Rule | Before | After |
|---|---|---|
| state bypass pairs | 259 | **29** |
| plan bypass pairs | 64 | 64 (unchanged allowance; composition rotated, see Residual) |
| work_queue | 0 | 0 |
| concerns | 0 | 0 |
| scoring | 46 | 46 (untouched) |

State rule 259 → 29: the 230 removed pairs are exactly the
schema/issue-semantics traffic now routed through the contracts ports.
The 29 remaining pairs are real cross-package operations with no pure
port: `filtering` scope helpers (5 files), `resolution.
coerce_assessment_score` (3), `merge.merge_scan`/`MergeScanOptions`
(2), and 3 singletons (`get_state_dir`, `ensure_state_defaults` ×2).
Non-test symbol-imports from the god schema modules fell from 288 to
82, and the residual 82 is persistence-internal callers plus the two
sanctioned doors (`state_io`, `plan_state`) — no queue/scoring/
intelligence/plan consumer imports schema internals any more.
`MAX_BASELINE_PAIRS` and `dev/ARCHITECTURE.md` §4 updated in the same
change (state ceiling 272 → 29).

Bonus direction win: runtime upward edges measured 24 → **6** (ceiling
27 → 6). The `_state.filtering` (17) and `_state.schema_types_issues`
(2) per-target allowances are deleted from `RUNTIME_UPWARD_BY_TARGET`
and the §3 table: language phases now construct issues via
`contracts.issues` (`make_issue` already lived there) and read state
shapes via the ports, so no inner layer reaches outward for schema
data. `hook_registry` ceiling 3 → 1 kept honestly (one detector
language-loader edge remains).

## A7 cycle breaks (mechanisms)

All-scope SCCs before: 50 modules in cycles, largest 32, cross-layer 32.
After: **17 modules, largest 7, cross-layer 0. Runtime scope unchanged
at budget: 3 modules / largest 3 (the `_framework` frameworks trio),
0 cross-layer.** No intra-L4 SCC remains in any scope.

1. **The 32-module cross-layer SCC (all-scope only; runtime was already
   0 cross-layer).** Closed by two
   `TYPE_CHECKING` edges from the state/scoring side into
   `languages.framework` (`ScanCoverageRecord` in
   `_state/schema_types.py` and `_scoring/state_coverage.py`), with
   the framework facade's function-local edges back into `_state`
   (`shared_phases_helpers → state_io`) closing the loop. Break:
   single definition in `contracts/coverage_types.py`; state types
   import it at runtime (leaf, stdlib-only), scoring imports it at
   runtime, framework `types_shared` aliases it. Dependency inversion
   through the port — exactly the leaf-extraction pattern: the record
   is persisted data, so it belongs with the other persisted shapes,
   not with the language framework.
2. **The 8-module intra-L4 SCC (module+tc/all scopes; it closed only via
   `plan_ops` TYPE_CHECKING edges, so runtime never exceeded budget)** (`_plan.sync.*` ↔ `plan_ops` TC edges
   ↔ `_work_queue.*` ↔ `work_queue` facade ↔ `pipeline → work_queue`).
   Two mechanism breaks:
   - `_work_queue/plan_order.py` imported the three annotation readers
     through the `plan_ops` facade; they now come from the contracts
     leaf `plan_annotations` (pure readers, no `_plan` imports). This
     removes the `plan_order → plan_ops` module edge.
   - `_plan/sync/pipeline.py` imported `build_issue_items` /
     `review_blockers` / `scored_dimensions` from the `work_queue`
     facade at module scope. The call site is a single conditional
     branch in `_resolve_reconcile_display_phase`; the import is now
     deferred to call time **through the public facade**
     (`from amussis.engine.work_queue import …` inside the function).
     Module-graph edge gone; no facade bypass added (work_queue stays
     0). `review_scope` helpers are contracts-clean but the facade
     deferral keeps the sanctioned door.

Remaining all-scope SCCs are pre-existing and out of L4 scope: the
treesitter 7-cycle, the frameworks trio (the runtime remainder),
`intelligence.review.prepare*` 3-cycle, narrative types 2-cycle,
runtime_support 2-cycle. None involves `_state`/`_plan`/`_scoring`
schema traffic any more.

## Plan-side residual (explicit)

Depth was chosen on the state side per instructions. Plan residual:

- `plan` facade allowance stays 64 pairs. The shape traffic moved to
  `contracts.plan_types`, but the allowance is dominated by
  `_work_queue → _plan.{refresh_lifecycle, constants,
  cluster_semantics, persistence, …}` operational imports (queue
  reading lifecycle/cluster policy), which are behavior, not schema.
  Narrowing those needs per-cluster operation ports (lifecycle-phase
  reads, cluster-membership/policy reads) — a separate slice.
- `_plan` internal consumers still import defaults/validation from
  `_plan/schema` (same-package, not a bypass): `ensure_plan_defaults`
  (15 files), `live_planned_queue_ids`, `executable_objective_ids`,
  `validate_plan`, `empty_plan`. These are persistence-internal by
  design now.
- `_work_queue` still has 4 direct `_plan` pairs beyond annotations
  (`persistence.resolve_plan_load_status`, constants helpers, cluster
  semantics) counted in the 64.

## Test-side note

Tests were migrated with consumers: `empty_state`/`utc_now`/
`CURRENT_VERSION` etc. now import from the ports or `state_io` where
the test characterizes the implementation. Two test files asserted the
old module homes structurally
(`test_planning_public_contract_direct` canonical-import pin;
`test_framework_registration_and_commands_split_direct` facade-path
list) — updated to pin the new homes (contracts port leaf assertions:
no `languages.*` imports from the state port; coverage via
`coverage_types`). `test_state_internal_direct` now reads semantics
through `contracts.issues`.

## Gates run (worktree `/home/viclatez/w10-ports`, branch `fix/narrow-ports-cycles`)

- `make lint` — clean. `make arch` (import-linter) — 3 contracts kept.
- `make typecheck` (in-tree mypy) — clean, 611 files (allowlist
  extended by the 7 new contracts leaves; floor 608 → 611 in
  `test_typecheck_ratchet.py`; 3 `cast` fixes in
  `_scoring/state_coverage.py` surfaced and fixed).
- `make ci-contracts` — green. `make scan-blobs` — clean.
- `tools/arch/` suites — 54 passed (boundaries, facade, umbrella,
  lifecycle, typecheck ratchets with updated pins).
- Scoped suites: `tests/state/` + `tests/plan/` 1801 passed;
  `tests/scoring/` + `tests/review/` + `tests/engine/` green except
  the known pre-existing scorecard/PIL failure (exempt);
  `tests/commands/` 3618 passed.
- Broad sweep (`/tmp/v311/bin/python -m pytest -q`): **13001 passed,
  496 skipped, 2 failed** — (1) the exempt pre-existing PIL scorecard
  rendering pin (verified identical on unmodified HEAD `c7c72ec` under
  both `.venv` and `/tmp/v311` interpreters via stash-and-rerun —
  pre-existing environment failure, not migration-caused; scorecard
  rendering deliberately untouched in this slice); (2) `test_typecheck_ratchet::test_allowlist_is_clean`
  failing only because mypy is absent from the sweep interpreter
  (`/tmp/v311/bin/python: No module named mypy`) — the same test is
  green in-tree under `.venv` (above). No other failures.

Not run: `make package-smoke` (no packaging surface touched; bundled
docs unchanged), full `make ci` (broad sweep above is the equivalent
minus the interpreter artifact).

Changed: 150 files vs HEAD (`git diff --stat HEAD`: 633 insertions, 1088 deletions; 145 modified, 2 renamed, 1 deleted, 3 untracked new ports). New: `engine/contracts/{coverage_types,
plan_types,state_reads}.py`. Moved: `state_types*.py` ×3,
`plan_annotations.py`. Deleted: `_state/issue_semantics.py`.
Updated pins/docs: `facade_baseline.json`,
`test_arch_boundaries.py` (upward 27→6, facade ceilings),
`test_typecheck_ratchet.py` (floor 611), `pyproject.toml` (mypy
allowlist + overrides), `dev/ARCHITECTURE.md` (§3/§4/§5/§6),
`CHANGELOG.md` [Unreleased].

## Rebase resolution onto origin/main (9111bd7, facade/door-migration batch)

The branch was rebased mid-flight onto the merged architecture-hardening
batch (`9111bd7`: facade-api-redesign, intelligence-door-usage,
hook-seam-contract, framework-upward-reach). 27 conflicts. Resolution
principle applied per file: **ports win for schema-type access**
(`StateModel`, `ScanDiff`, assessment records, `utc_now`, `Issue`,
`work_items_of` → `engine.contracts.*`); **upstream door wins for
behavior access** (symbols upstream routed through `engine.state_api`
stay there: `merge_scan`/`MergeScanOptions`, `coerce_assessment_score`,
`HOLISTIC_POTENTIAL`, `detector_policy`, `compute_score_impact`,
`merge_potentials`, `path_scoped_issues`, scoring policy/results).
Measure per Main's rule: facade_lint + arch boundaries + consumer suite.

### Per-file resolutions (27)

Type-only consumers — ports side taken verbatim (upstream had routed
these through `state_api`/`state_io`; ports are the deeper contract and
need no root edge):
`intelligence/review/__init__.py`, `review/_prepare/issue_history.py`,
`review/context.py`, `review/context_builder.py`,
`review/context_holistic/mechanical.py`,
`review/context_holistic/selection/contexts.py`,
`review/importing/cache.py`, `review/importing/resolution.py`,
`review/importing/state_helpers.py`, `review/packet/build.py`,
`review/selection_cache.py`, `review/state_payloads.py`,
`narrative/reminders_rules_followup.py`,
`narrative/reminders_rules_primary.py`.

Mixed consumers — merged (types via ports, behavior via upstream door):
`narrative/action_engine.py` (`work_items_of` → contracts;
`compute_score_impact`/`merge_potentials` via `state_api`),
`narrative/signals.py` (`work_items_of` → contracts; `detector_policy`,
`path_scoped_issues` via door; `Issue`/`StateModel` → ports),
`narrative/action_engine_routing.py` (upstream dropped the duplicate
scoring import; door re-export kept),
`review/importing/assessments.py` + `holistic_cache.py`
(`coerce_assessment_score` via door; types via ports),
`holistic.py` + `per_file.py` (`merge_scan`/`MergeScanOptions`/
`HOLISTIC_POTENTIAL` via door; `StateModel`/`utc_now` via ports),
`intelligence/integrity.py` (upstream door import kept verbatim).

`engine/state_api.py` — union door: upstream's enlarged state+scoring
surface (filtering/merge/resolution behavior + scoring policy/results)
preserved whole, with the port-sourced type/read/shared symbols
repointed to contracts (`Issue`, `utc_now`, semantics predicates,
`work_items_of`, `scan_metrics_available`, `StateModel`, `ScanDiff`,
`AssessmentImportAuditEntry` via `state_types_review`). The deleted
`_state/issue_semantics` import is gone (contracts `issues` instead).
Docstring merged: upstream both-rules facade discipline + port layout.

`engine/_scoring/state_integration_denominators.py` — upstream rename
`_placeholder_assessment` → `placeholder_assessment` taken (public
name); semantics/schema via ports.

### Pins/docs/baseline — union measurements, not either side's numbers

Upstream had already inverted the L2→L4 registration→policy edge
(`_scoring.policy.core` upward edge gone) and measured 5 upward edges /
ceiling 24; this branch measured 6 upward at ceiling 6 on the old base.
Union measured fresh and pins set to the union (never widened):
runtime upward **5 measured / ceiling 5** (`dimensions.data` 2,
`integrity` 1, `hook_registry` 1, `languages.framework` 1 — the
`_state.filtering` 17 ceiling remains as documented headroom, 0
measured; `schema_types_issues` allowance deleted).
`MAX_STATIC_CROSS_LAYER_MODULES` stays **0** (union all-scope
cross-layer is 0; upstream's stale 33 superseded by this branch's
retarget, now measured true on the union).
Facade ceilings: state **14** (ours 29 on the old base; upstream door
migration removed 15 more pairs that the union inherits — measured,
not chosen), scoring **25** (upstream's, unchanged by the union),
plan 64, work_queue/concerns/framework 0. Baseline regenerated with
`facade_lint.py --write-baseline` and verified `--check` clean.
`dev/ARCHITECTURE.md` merged: upstream L2 inversion prose and §3
measurement command kept; this branch's ports rationale, 5-edge
ceiling, and 14/25 budgets applied; §4 gains upstream's framework row.
`tools/arch/` suite green (54 passed), including the
budget-match, umbrella, and ratchet-existence pins.

### What upstream did that this migration now also honors

- `state_api` is a facade for **both** state and scoring rules
  (`facade_lint` scoring rule lists it); consumed scoring symbols route
  through it, never private `_scoring` paths (measured: scoring 25,
  all pre-existing internal pairs, zero new).
- The `framework` facade rule (31 L3 plugins exempt; app/engine/
  intelligence through `languages.framework`) — measured 0, untouched
  by the ports (the coverage-record alias keeps framework consumers on
  the facade).
- Upstream renames (`placeholder_assessment`) and the
  registration→policy inversion (no upward `_scoring.policy.core`
  edge remains; ceilings dropped accordingly).
- Upstream's surviving intelligence root-door imports
  (`state_io.StateModel` in a few files upstream deliberately kept on
  root doors) were left as upstream had them where they did not
  conflict; type-only conflicts resolved to ports.

### Dropped / superseded

- This branch's standalone upward ceiling of 6 and scoring ceiling of
  46 are superseded by the union measurements (5 and 25 — both
  stricter). Nothing else dropped: every port, move, and deletion from
  the original slice survives the rebase; the only behavioral-surface
  change vs the original branch is the union `state_api` (upstream
  behavior symbols present alongside the ports).
- Spawn-helper seam (tests-windows lane): no moved file imports
  `tool_runner`/`jscpd`-adjacent seams (`contracts/*`, `state_api`,
  `_state/schema`, `_plan/schema` grep clean); the shared-spawn-helper
  migration does not intersect this slice's import moves. Framework
  facade tests (registration/commands split, treesitter extras) pass
  on the union.

### Verification on the rebased tree (`3d3043b` on `9111bd7`)

- `facade_lint.py --check` clean (state 14, scoring 25, plan 64,
  work_queue/concerns/framework 0). `make arch` 3 contracts kept.
  `make ci-contracts` green. `make lint` clean. `make typecheck`
  clean in-tree (611 files).
- Scoped: state+plan+scoring+review+engine 3551 passed (only the
  exempt pre-existing PIL scorecard pin fails); state/review/
  planning-contract 1923 passed pre-continue; narrative/intelligence
  spot suites green.
- Broad sweep (`/tmp/v311/bin/python -m pytest -q`): **13003 passed,
  496 skipped, 2 failed** — the same two known artifacts as before the
  rebase (exempt PIL scorecard pin; mypy absent from the sweep
  interpreter, green in-tree). No new failures introduced by the union.

Rebase completed in `/home/viclatez/w10-ports` as the single rebased
commit `3d3043b`; no extra fixup commits, nothing pushed.
Final diff vs `9111bd7`: 151 files, 1149 insertions, 1014 deletions.

## Second rebase onto b08d6b2 (spawn-helper merge)

Upstream moved again: the shared-spawn-helper batch (`b08d6b2`, PR #41)
merged while verification ran. Rebased `fix/narrow-ports-cycles` onto
`b08d6b2` — **clean apply, zero conflicts** (single commit `9472e96`).

Overlap check: the spawn batch touches `base/` (new
`exec_resolution` shim), typescript adapters, and `tool_runner` sites.
This slice's moved files intersect none of those: the only name-slot
both sides touched, `languages/_framework/base/types_shared.py`, has an
empty upstream diff for this batch (this branch's coverage-alias edit
applies untouched). Re-verified on the new base: facade_lint `--check`
clean (state 14 / scoring 25 / plan 64 / rest 0), `tools/arch/` 54
passed, `make arch` 3 contracts kept, mypy clean (611 files), lint
clean, and the spawn-seam suites green (ci + exec_resolution + state
integrity + typescript tests: 748 passed). Final diff vs `b08d6b2`:
151 files, 1149 insertions(+), 1014 deletions(-) — identical shape to
the previous union. Ready for push/PR by Main.
