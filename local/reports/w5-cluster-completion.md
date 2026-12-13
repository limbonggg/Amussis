# W5 D-enrich cluster completion — worker report

Branch `fix/cluster-completion` @ 011add7, worktree `/home/viclatez/w5-cluster-completion` (no commit/push; architect integrates).

## What was actually wrong (verified firsthand, task premise corrected)

The assignment's chain claimed `execution_status → done` happens ONLY at scan boundaries. In code, `amussis plan resolve` already completed clusters at resolve time (`app/commands/resolve/living_plan.py`), pinned by `test_sequential_cluster_resolution.py:73`. The real gaps:

1. **Skip/unskip/reopen/backlog write doors never synced cluster status.** A permanent skip (or false-positive mark) of the last open member left its cluster `active` until the next scan — the `server-and-bin` stale-active case (open=0, no transition).
2. **Predicate divergence.** living_plan used `{fixed, auto_resolved, wontfix, false_positive}` + missing-member-counts-as-done; scan reconcile used `{fixed, auto_resolved, wontfix}` + missing blocks. Scan never completed a false-positive-only cluster.
3. **Enrich gate** (`scoped_manual_clusters_with_issues`, frozen empty-scope branch) filtered on `execution_status == "active"` only, sweeping stale-active zero-open clusters into re-enrichment.

## Fix

One shared helper `sync_manual_cluster_statuses(plan, state, *, actor, include_epic=False, only_names=None)` in `engine/_plan/operations/cluster.py` (exported via `engine/plan_ops.py` facade):

- Completion: active cluster, non-empty, every member present in state and (canonical `resolved_statuses()` OR durably skipped) → `done` + `cluster_done` log + clear `active_cluster` focus if pointing at it.
- Reactivation: done cluster with a genuinely OPEN, non-durably-skipped member → `active` + `cluster_reactivated` log.
- Auto clusters untouched both halves (owned by auto-cluster sync); epic clusters excluded by default, completion-only via `include_epic=True` (living_plan's pinned epic behavior preserved; epic reactivation stays with epic reconciliation everywhere); `only_names` scopes the sweep.

Wired at every disposition write, inside existing transactions (no new locks, no reentrant doors):
- `cmd_plan_skip` / `cmd_plan_unskip` / `cmd_plan_backlog` (`app/commands/plan/override/skip.py`) and `cmd_plan_reopen` (`plan_verbs.py`) — inside `plan_state_transaction`, after the state mutation lands.
- `living_plan.update_living_plan_after_resolve` — delegates completion to the sync, scoped `only_names=set(completed_clusters)` from the pre-purge snapshot (preserves explicit-membership precedence: an unrelated historical cluster sharing a member is never completed as a side effect). State-less direct-helper path keeps the legacy snapshot transition.
- Scan reconcile (`scan_issue_reconcile.py`) — `_reconcile_active_clusters_by_item_status` + `_reactivate_done_clusters_with_actionable_members` collapsed into one `_sync_cluster_statuses` call placed AFTER `_reconcile_epic_clusters` (epic membership final; epics excluded, so scan completion semantics for epics unchanged). Net behavior change at scan: false-positive members now count as resolved (canonical set), durable-skip members are inert.

Enrich gate (`engine/_plan/triage/stages/helpers.py`): in frozen-scope branches (the actual triage enrichment gate), `scoped_manual_clusters_with_issues` now drops clusters with zero open unskipped members (absent/synthetic members count as live work — strategy/workflow clusters have no state rows by design). Scope-`None` legacy whole-plan validation intentionally unchanged (known boundary, pinned).

Completion authority preserved: cluster status is bookkeeping only; transitions follow the member statuses the explicit user actions just wrote — scans still never silently complete queue items (`dev/QUEUE_LIFECYCLE.md`).

## Regression pins (fail-pre / pass-post demonstrated)

New `amussis/tests/plan/test_cluster_completion_sync.py` (20 tests) + 3 pins in `test_empty_triage_scope.py`:

- (a) helper semantics: all-resolved completes; false_positive counts; missing member blocks; open member blocks; temporary skip never completes; durable-skip member inert-completes; reactivation for open member; no reactivation for durable-skip; auto/epic ownership; idempotence; scan reconcile still completes via shared rule; malformed-only membership never completes; `only_names` scoping; scan never completes epic clusters (explicit exclusion pin), auto completes only via the pre-existing supersede→empty path.
- (a) write doors (persisted files, real handlers): permanent skip of last member completes at the write; temporary skip does not; reopen reactivates done cluster; unskip reactivates skip-completed cluster; backlog reactivates done cluster (member reopens deferred→open, membership retained).
- (b) gate: stale-active zero-open cluster excluded in frozen scope; open member keeps cluster in scope.

Pre-fix evidence (stash, import stripped for collection): 3 door pins FAIL with `assert 'active' == 'done'` (+ unskip inverse); gate pins failed 2/3 pre-fix (`[('past', ['action_steps'])] == []`); post-fix all pass (32 passed in the two files, pre-review-round; 20 sync pins after review round).

## Checks run (worktree, main venv python; `amussis.__file__` verified inside worktree)

- New pins + empty-scope + living-plan-direct + sequential suites: 55 passed.
- `test_reconcile.py` + `test_reconcile_pipeline.py` + `test_skip.py`: 114 passed.
- Override transactions + triage stage helpers + completion cleanup + canonical skip freshness: 46 passed.
- Broad sweep `tests/commands/plan/ tests/plan/ tests/commands/resolve/`: **2014 passed** (after review round: door syncs scoped via `clusters_holding`, backlog pin, malformed-membership guard).
- `tools/arch/` (boundaries + facade ratchet): passed (new helper routes state imports via `amussis.state_io` facade; baseline untouched, may tighten by 3 unrelated sites — not updated, out of scope).
- `lint-imports`: 3 contracts kept. `ruff check` on all changed files: clean. `mypy` on changed engine files: clean (files outside allowlist noted, no new errors).

## Files changed

- `amussis/engine/_plan/operations/cluster.py` — shared sync + durable-skip predicate.
- `amussis/engine/plan_ops.py` — facade export.
- `amussis/engine/_plan/scan_issue_reconcile.py` — one-call shared sync after epic reconcile; dead wrappers/constants removed.
- `amussis/app/commands/plan/override/skip.py`, `plan_verbs.py` — sync at skip/unskip/backlog/reopen writes.
- `amussis/app/commands/resolve/living_plan.py` — completion delegates to shared sync (pre-purge gated, state-less legacy fallback kept).
- `amussis/engine/_plan/triage/stages/helpers.py` — zero-open filter in frozen-scope enrichment gate.
- `amussis/tests/plan/test_cluster_completion_sync.py` (new), `amussis/tests/commands/plan/test_empty_triage_scope.py` (+3 pins).
- `CHANGELOG.md` — Fixed entry.

## Rejections / boundaries

- No legacy test edited to expect new behavior; the only test-file change besides new pins is additive.
- `cluster_done` log shape at resolve now carries the full member list (scan-consistent) instead of just the resolved ids; the resolve entry already records resolved ids, and no pin asserted the old shape.
- Rescan-healed stale clusters: existing stale-active clusters in a user's plan.json are corrected at their next disposition write or scan (automatic); the frozen-scope enrichment gate (the live triage path — triage start always freezes `active_triage_issue_ids` via `ensure_active_triage_issue_ids` before stages run) never enriches them meanwhile. Scope-`None` legacy whole-plan validation still sweeps stale-active by design (pinned, disclosed in code).
- Evidence files named in the assignment (`bractea-v2-findings.md`, `convoy-queue.md`) do not exist in either checkout; D-enrich context was consulted from `convoy-codequality.md` + `bractea-v2-implementor-log.md` and the task's verified defect chain. Q16 text unavailable. Other convoy findings untouched per assignment.
- Review round: skip/unskip/reopen/backlog syncs are scoped to `clusters_holding(...)` like living_plan (no unrelated-cluster side effects, no user-actor log noise for clusters the write didn't touch).
