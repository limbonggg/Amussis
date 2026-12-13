# Convoy — Plan/Queue Lifecycle Review

Method: read-only source audit of `engine/_plan/`, `engine/_work_queue/`, resolve/autofix
surfaces; hypotheses verified with inline reproducers against the live code (in-memory
plans, repo untouched). Spec: `dev/QUEUE_LIFECYCLE.md:30-42` — only explicit user actions
(`plan resolve`, `plan skip --permanent`, `plan reopen`) complete queue-tracked work;
scans/imports may add, reopen-on-reappear, or corroborate, never silently complete.
D-enrich is excluded per brief; several findings below are its unexamined siblings.

## Findings

### Q1 [MAJOR] Load-time normalization resurrects scan-superseded cluster membership — reconcile is not idempotent
- `schema/normalize.py:532` `normalize_cluster_defaults` rebuilds `issue_ids` from
  execution-log `cluster_add/create/update` minus `cluster_remove` entries
  (`_apply_execution_log_cluster_action`, `normalize.py:456-470` — **any actor**; a
  `removed_members` set then suppresses re-adds). It never consults
  `plan["superseded"]` or `plan["skipped"]`, and a later `cluster_add` clears the
  removed set (`:471-478`: `difference_update` on re-add).
- `schema/version_upgrades.py:205` calls it **unconditionally** inside
  `upgrade_plan_to_v7`, and `schema/__init__.py:352` `ensure_plan_defaults` runs the
  upgrade on *every* call — i.e. inside `skip_items`, `resurface_stale_skips`,
  `move_items`, `save_plan`, most of `reconcile_plan_after_scan`.
- Trigger (reproduced): resolve writes history as `cluster_add(user) → purge_ids`
  `cluster_remove(system)` (`operations/lifecycle.py:112-119` — purge *does* log a
  system-actor remove, which the replay honors) `→ cluster_add(system)` restore
  (`resolve/living_plan.py:104-141`), leaving the log's net verdict "member". Scan
  reconcile then supersedes fixed `x` and strips it via `_remove_action_references`
  (`scan_issue_reconcile.py:89-105`) — which writes **no** `cluster_remove` — then the
  *same* reconcile's `resurface_stale_skips → ensure_plan_defaults` replays the log
  and re-adds `x` to `c.issue_ids`. Verified: post-reconcile `c.issue_ids == ["x"]`
  despite `x ∈ superseded`. Control (add + purge-remove, no restore-add) correctly
  stays stripped, confirming the mechanism is the missing scan-side log entry, not
  purge. Plain `ensure_plan_defaults` on a superseded member resurrects it.
  Review-import prune (Q10) likewise strips without a `cluster_remove` entry.
- Impact: superseded members permanently re-pollute clusters; `_complete_empty_manual_clusters`
  (`pre_sizes`, `scan_issue_reconcile.py:347-375`) and triage `manual_clusters_with_issues`
  see phantom members forever; each load/scan silently undoes the previous scan's strip,
  so D-enrich-style stale scope recurs even after a done-transition fix. The two strip
  paths that skip the log (scan supersede, review-import prune) make log-replay unable
  to distinguish "history" from "current membership" — fix is to write
  `cluster_remove(system)` there (or suppress replay for superseded IDs), not to
  touch purge, which already logs correctly.
- Spec: violates QUEUE_LIFECYCLE completion authority indirectly (scan's own disposition
  does not stick) and single-writer coherence: derived membership is replayed over
  authoritative stripped state.

### Q2 [MAJOR] `amussis autofix` completes issues outside plan authority and leaves the plan desynchronized
- `app/commands/autofix/apply_retro.py:39-44` writes `status = FIXED` (+ note) directly
  into state for every fixer-resolved ID. `apply_flow.py:97-149` then saves state and
  reports; **no** call to `update_living_plan_after_resolve`, `purge_ids`, queue guard,
  or `auto_complete_steps` exists anywhere under `app/commands/autofix/` (grep-verified).
- Trigger: issue queued in `queue_order`/cluster → `amussis autofix <fixer>` fixes it →
  state says fixed while plan still queues it, step not completed, cluster not done,
  `uncommitted_issues` not recorded. Next scan's `_supersede_nonactionable_action_references`
  (`scan_issue_reconcile.py:325-348`) silently supersedes it — cluster completion then
  happens at scan boundary via system actor, the exact D-enrich shape, and the
  queue-order guard (`resolve/queue_guard.py:145-152`) is bypassed entirely.
- Spec: QUEUE_LIFECYCLE.md:30-42 — completion belongs to `plan resolve`; autofix is a
  second, unguarded completion path. Either route autofix results through the resolve
  living-plan path or disposition them as corroboration-only with a loud plan warning.

### Q3 [MAJOR] `add_to_cluster` creates queue_order∩skipped overlap; next save fails validation
- `operations/cluster.py:112-135`: manual-cluster add appends to `queue_order`
  (`:126-128`) checking only `protected_ids`, never `plan["skipped"]`. `skip_items`
  deliberately leaves cluster membership + override intact (`operations/skip.py:45-57`),
  so re-adding a skipped issue is the normal path (e.g. triage organize re-clustering a
  temporarily deferred finding).
- Trigger (reproduced): `skip x (temporary)` → `add_to_cluster(c,[x])` ⇒
  `x ∈ queue_order ∩ skipped`; `validate_plan` (`schema/__init__.py:431-436`) raises and
  `save_plan` (`persistence.py:543`) refuses — the CLI command errors *after* mutating
  in-memory state, with no recovery hint. Upstream `app/commands/plan/cluster/dispatch.py:200`
  adds no guard.
- Note the asymmetry: every *other* queue writer respects skipped
  (`auto_cluster.py:259`, `sync/review_import.py:65-70`, `snapshot_partitions.py:97-106`);
  only manual `add_to_cluster` does not.

### Q4 [MAJOR] `move_items` (reorder) silently un-skips — including protected permanent skips — without state reopen
- `operations/queue.py:99-110`: the review-protection filter (`guarded_protected_ids`,
  `:99-102`) runs *before* the pop, but it is **not** the skip-protection check —
  `_is_protected_skip` (permanent/false_positive + note, `operations/skip.py:58-68`)
  is never consulted here. Every surviving moved ID then gets `skipped.pop(fid)`
  (`:109-110`) with no `skip_kind_needs_state_reopen` handling (contrast `unskip_items`,
  `operations/skip.py:63-103`, which returns `need_reopen` for the caller to flip
  state `wontfix/false_positive → open`). `move_cluster` (`operations/cluster.py:248-261`)
  passes *all* member IDs and skip retains membership, so a cluster reorder un-skips
  every skipped member at once (verified: permanent+false_positive members both popped,
  none filtered upstream).
- Trigger (reproduced): `skipped={b: permanent+note}`, `plan reorder b top` ⇒ skip gone,
  `b` front of queue and in `promoted_ids`, protected-skip semantics destroyed by a pure
  positioning verb. State still says `wontfix`; next scan `_sync_skipped_issue_statuses`
  (`scan_issue_reconcile.py:550-564`) no longer sees the skip, so plan/state diverge
  permanently (queued-but-wontfix; execution surfaces filter by state status and hide it —
  silent work loss). Reorder-to-bottom after reorder-to-top also leaves the ID in
  `promoted_ids` forever (`queue.py:130-131` only ever adds), so phase derivation keeps
  reporting promoted execution (`refresh_lifecycle.py` / `pipeline.py:196-200`).

### Q5 [MAJOR] Re-skip silently downgrades durable dispositions; scan then deletes the judgment
- `operations/skip.py:45-57` overwrites `skipped[fid]` wholesale: re-skipping a
  `permanent`/`false_positive` issue as `temporary` (default kind) discards note,
  attestation, and durability with no warning and no refusal for non-protected entries.
- Trigger (reproduced): permanent wontfix with note → `skip --temporary` (or any
  auto-skip path with default kind) → next scan: state `wontfix ∉ _ALIVE_STATUSES` and
  `_has_durable_skip` now false ⇒ `_supersede_nonactionable_action_references` supersedes
  it and `_supersede_id` pops the skip (`scan_issue_reconcile.py:188`). The deliberate
  human judgment evaporates; if the detector later re-reports it, `_restore_reappeared…`
  (`:418-452`) resurrects it as ordinary open work. Mirror case verified: a
  disappeared-from-state durable skip is likewise popped by `_supersede_id` with no
  tombstone beyond the superseded entry — durable-skip inertness is only honored inside
  reactivation (`:475-500`), not in supersede/prune.
- Spec: `dev/QUEUE_LIFECYCLE.md` durable disposition is a user completion act; a
  lesser-kind re-skip must not silently annul it.

### Q6 [MODERATE-MAJOR] Two divergent "resolved" definitions for cluster completion (resolve vs scan)
- Resolve path: `_RESOLVED_STATUSES = {fixed, auto_resolved, wontfix, false_positive}`
  (`app/commands/resolve/living_plan.py:34`); scan path:
  `{fixed, auto_resolved, wontfix}` (`scan_issue_reconcile.py:378`) — `false_positive`
  missing. Verified by reproducer: cluster with a `false_positive` member completes at
  resolve time, never at scan time.
- Missing-member asymmetry compounds it: resolve `_remaining_cluster_ids` (`:218-230`)
  counts a state-absent member as *remaining* (blocks completion), while
  `_reconcile_active_clusters_by_item_status` `all(...)` over `coerce_mapping(issues.get(fid))`
  also blocks on missing — but `_restore_reappeared_superseded_ids` + Q1 resurrection can
  keep a done cluster's `issue_ids` containing an absent ID indefinitely, so a *reactivated*
  cluster (`:485-500`, open-member check `status == OPEN` on `coerce_mapping(None)` = None,
  never reactivates for absent members) can neither complete nor reactivate: stuck `active`
  with phantom membership. Cross-language plans (one plan, per-language states) hit this
  whenever `known_ids=None` single-state callers run reconcile.
- Impact: same plan reaches different `execution_status` depending on which boundary ran
  last; dashboards/gates keyed on `active` vs `done` flap across scan/resolve cycles.

### Q7 [MODERATE-MAJOR] Frozen triage scope: empty-list vs missing vs corrupt are three different lies
- `triage/stages/helpers.py:24-43` `active_triage_issue_scope`: missing key → `None`
  (unscoped); valid list → frozen ∩ live; **present-but-corrupt (non-list / non-string
  entries) → `None` (silently unscoped)** — the opposite of the fail-closed design in
  `triage/protection.py:124-160` for the sibling protection record, which raises
  `ProtectedIdsCorrupt`. A hand-edited or partially-upgraded plan with
  `active_triage_issue_ids: "oops"` runs triage over the *whole* live set.
- Empty list is a real freeze-to-nothing: `coverage_open_ids` (`triage/snapshot.py:43-52`)
  returns ∅, and `evaluate_completion_readiness` (`triage/validation/completion_decisions.py:209-217`)
  short-circuits `ok=True` whenever scope ∩ live is empty. Verified: frozen `[]` +
  live undispositioned open review finding ⇒ completion ready; missing key ⇒ blocked.
  Reachable legitimately: `_prune_stale_triage_meta` (`sync/review_import.py:124-133`)
  **pops the key** when filtering empties the list, but `ensure_active_triage_issue_ids`
  (`triage/lifecycle.py:58-68`) writes `[]` when no review issues are open at freeze
  time (e.g. `plan triage` start on a clean tree, `app/commands/plan/triage/lifecycle.py:104,126`),
  and `live_active_triage_issue_ids` (`snapshot.py:83-104`) treats frozen-∅ differently
  again (falls back to open-minus-covered when `last_scan` absent, returns ∅ when present).
  Same persisted meaning, three behaviors depending on writer + `state.last_scan`.
- Also: freeze is **overwrite-on-restart**: both `ensure_triage_started` paths re-freeze
  from current coverage (`triage/lifecycle.py:104`, `workflow.py:56,68` in app layer),
  discarding the prior freeze mid-run — issues dispositioned in stage 1 but resolved
  out-of-band before a restart vanish from scope silently, and stage validators that
  already consumed the old freeze disagree with later stages.

### Q8 [MODERATE] Step auto-completion: deferred members don't block; suffix match over-eager; legacy entries dropped
- `step_completion.py:52-64` + `living_plan.py:53-65`: `open_refs` contains only
  `status == OPEN` issues. A step referencing `[fixed_a, deferred_b]` auto-completes as
  soon as `a` is fixed (verified) — deferred/triaged-out members are invisibly treated
  as done, contradicting the module's own docstring ("A skipped issue … its work has
  not been completed", `step_completion.py:36-40`). Cluster completion correctly blocks
  on deferred (Q6), so a cluster shows all steps done while still `active`.
- Suffix path (`step_completion.py:58-63`, used by `workflow_resolution.py:124` with no
  state): `issue_id.endswith(ref)` — verified ref `"src/a.py::x"` completes from fixed
  ID `"detector::src/a.py::x"`. Any ref that is a string suffix of an unrelated fixed
  ID false-completes the step; refs are supposed to be full IDs or summary hashes.
- Legacy contradiction: `_fixed_resolved_ids` docstring claims legacy entries included
  (`:10`), but `detail={}` (present, no `status`) is excluded by `:17`
  (`detail.get("status") != FIXED` → skip) while `detail=None` passes (verified).
  Steps referencing wontfixed/false_positive resolutions can never auto-complete via
  this path. A manual toggle exists only at the app layer
  (`app/commands/plan/cluster/update_flow.py:483`, `_apply_done_toggle`) — the engine
  has no step-done writer, so headless/triage flows that cannot reach that command
  stay blocked; enrichment gates reading `done` flags inherit the stuck state.

### Q9 [MODERATE] Cluster operations ignore `done`: add/merge into completed clusters resurrect work invisibly
- `operations/cluster.py`: `add_to_cluster` (`:112-135`) and `merge_clusters`
  (`:205-245`) never check `execution_status`; verified: adding to a `done` cluster
  leaves it `done` while appending the ID to `queue_order` — queued work owned by a
  completed cluster. Nothing re-reactivates it except scan-time
  `_reactivate_done_clusters_with_actionable_members`, and only when the member's
  state status is exactly `open` (deferred re-adds stay buried). `set_focus` is the
  only guard, and it checks raw `cluster.get("execution_status") == "done"`
  (`operations/lifecycle.py:25`) — bypassed by any non-canonical casing/whitespace
  that `infer_cluster_execution_status` (`cluster_semantics.py:106-112`, strips but
  case-sensitive) would also miss; verified `"Done"` allows focus. Conversely focus
  on `review`/`deferred` clusters is allowed, so `filter_cluster_focus`
  (`_work_queue/plan_order.py:154-188`) can serve backlog clusters as if executing.
- `clear_focus_if_cluster_empty` (`operations/lifecycle.py:38-47`) clears focus only
  when *no* member is in `queue_order`; a focused cluster whose remaining members are
  all skipped retains focus (members still in `issue_ids`), and
  `resolve/living_plan.py:341-345` *sets* focus to a partially-resolved cluster even
  when its remaining members are all deferred (via `_cluster_has_open_member` treating
  state-absent members as open, `:246-262`) — focus hijack after every partial resolve.

### Q10 [MODERATE] Review-import prune strips membership without superseded record, origin, or status transition
- `sync/review_import.py:139-185` `_prune_stale_review_ids_from_plan` removes
  auto-resolved review IDs from clusters, queue, promoted, deferred, **and `skipped`**
  (no durable-skip check), with no `superseded` entry, no `origin_cluster` capture,
  and no `execution_status` update on affected clusters (verified: cluster stays
  `active` with member silently gone). Consequences vs the scan path: (a) if the finding
  reappears open, `_restore_reappeared_superseded_ids` cannot re-attach it (no record);
  (b) a cluster emptied by import stays `active` until a later scan's
  `_complete_empty_manual_clusters` — and Q1's log-replay resurrects the member at the
  next `ensure_plan_defaults`, undoing the prune in the cluster view while the ID is
  gone from queue (phantom member again).
- Spec: imports "may corroborate/reopen, not silently complete" — an import that
  auto-resolves prior IDs (its own docstring `:144-148`) is performing completion by
  state-side fiat and erasing the plan-side evidence.

### Q11 [MODERATE] Auto-cluster user-modified membership is append-only; eviction can strand user edits
- `_sync_user_modified_cluster_members` (`auto_cluster_sync_issue.py:110-130`) only
  *extends* `issue_ids` and rewrites overrides; resolved/departed members are never
  pruned there. Removal relies on `prune_stale_clusters` (`sync/auto_prune.py:36-58`),
  which keeps only `OPEN` members — but when none remain it falls through and **deletes
  the user-modified cluster entirely**, including user edits to description/action/steps.
- `_sync_auto_cluster` (`:167-169`) unconditionally recomputes `execution_status` from
  detector policy on every sync: a user-promoted `active` auto-cluster whose detector
  lost `auto_queue` flips to `review`, and `_evictable_auto_cluster_issue_ids`
  (`auto_cluster.py:185-211`) then strips its members from `queue_order` (verified) —
  including when `user_modified` — while non-auto clusters are treated as "active"
  for eviction purposes (`:195-197`), so a member shared with a *done* manual cluster
  is protected from eviction but still served through the auto cluster's queue entries.
  Promotion to `user_modified` is set only by `remove_from_cluster`
  (`operations/cluster.py:165-166`), not by add/merge/reorder, so most "user-touched"
  auto-clusters are not actually protected.

### Q12 [MINOR-MODERATE] Phase-cleanup and pipeline prunes desynchronize queue_order, promoted_ids, overrides, focus
- `sync/phase_cleanup.py:49-65` rewrites `queue_order` and strips overrides/cluster
  refs for phase-pruned synthetics but never prunes `promoted_ids` or clears
  `active_cluster` — a promoted synthetic pruned at phase transition leaves a stale
  promoted ID that `has_promoted_execution_candidate` keeps matching if the ID is
  ever re-queued. Called at the *end* of `reconcile_plan` (`pipeline.py:558-563`)
  after display phase is derived, so the persisted phase/progress reflects the
  pre-prune queue for one cycle.
- `pipeline.py:287-326` prunes (`_migrate_prune_stale_subjective`,
  `_prune_execute_synthetic_queue_entries`, `_prune_stale_review_queue_entries`) run
  before `clear_protected_triage_artifacts` effects are re-checked and before
  auto-cluster sync; `_prune_stale_review_queue_entries` drops queue placement for
  review IDs absent from `open_review_ids` without the cross-language `known_ids`
  guard in some callers (`known_ids=None` legacy rule, `policy/stale.py:95-110`) —
  a Rust-only scan on a multi-language plan can evict another language's queued
  review items from `queue_order` (they remain open in their own state; invisible
  until that language's next boundary).

### Q13 [MINOR] Protection sanitation reopens state but strips plan refs unconditionally (by design, sharp edges)
- `triage/protection.py:238-290`: `clear_protected_triage_artifacts` removes protected
  IDs from `queue_order`, `promoted_ids`, overrides, auto clusters, and meta lists on
  *every* reconcile/skip/unskip entry point, and reopens state
  `triaged_out → open` (`:282-285`) plus observe-auto `false_positive → open`. The
  queue strip is unconditional (not limited to automation-owned entries — the
  docstring at `:180-190` claims manual membership retained, but queue placement the
  *user* gave the item via reorder/promotion is also stripped). Combined with Q4,
  protection is the only thing standing between `move_items` and protected items;
  `guarded_protected_ids` fail-closed over-approximation (`:124-144`) depends on the
  corrupt-record marker surviving in `epic_triage_meta`, which triage rebuilds
  wholesale (`ensure_active_triage_issue_ids` writes the key back but other meta
  writers replace the dict) — `[INFERENCE]` marker loss path not fully traced.

### Q14 [MINOR] `move_items` up/down offset math for non-contiguous sets; duplicate queue entries possible
- `operations/queue.py:31-64,86-122`: anchor is the clean index of the *first* moving
  ID; moving non-contiguous sets lands them as a block at a position computed from
  that anchor — verified `[a,b,c,d,e]` move `[b,d]` up 1 → `[b,d,a,c,e]` (block jumps
  two slots; `d` effectively moved up 2). No duplicate guard on insert: if a moving ID
  appears twice in `queue_order` (possible after Q3-style corruption or manual edit),
  `order.remove` removes one copy and insert adds another, preserving the duplicate;
  `stamp_plan_sort_keys` (`plan_order.py:110-124`) then maps the ID to its last index.

### Q15 [MINOR] Epic-cluster reconcile deletes epics by liveness only, ignoring durable state
- `scan_issue_reconcile.py:505-540`: epic survives iff any member `_is_issue_alive`
  (open/deferred/triaged_out) or kept-from-other-language. A durable-skipped epic
  member in state `open` (inconsistent-by-Q5) keeps the epic alive; a permanently
  wontfixed member (`wontfix ∉ alive`) is silently dropped from epic membership with
  no superseded/origin record (epics excluded from `_origin_cluster_of`,
  `:118-136`), so reappearance cannot restore epic placement. Deletion does clear
  focus/overrides correctly (verified) — the gap is purely the missing audit record.

### Q16 [MODERATE] Reconcile ordering: resurfaced skips reactivate their cluster only on the *next* scan
- `scan_issue_reconcile.py:640-700`: `_reactivate_done_clusters_with_actionable_members`
  (`:667`, OPEN-only + durable-excluded) runs **before** `resurface_stale_skips`
  (`:676-690`), which flips `deferred → open` at the end. A resurfaced member therefore
  misses reactivation in the scan that resurfaces it. Verified: done cluster, temporary
  skip past `review_after`, state `deferred` → scan 1 resurfaces + flips to `open`,
  cluster stays `done` (member queued, cluster completed); scan 2 reactivates.
  Until then `set_focus` refuses the cluster as completed (Q9) while its member sits
  in `queue_order` — queued work under a `done` cluster for a full cycle.
- Compounding: a superseded-then-restored member (`_restore_reappeared…`, `:418-452`)
  whose skip lives in the superseded record is popped from `skipped` by
  `_prune_existing_superseded_references` (`:230-290`) before resurface ever sees it —
  restored members silently lose their expired-skip bookkeeping (verified: resurfaced
  list empty, skip entry gone).

### Q17 [MINOR] Frozen-scope protected-ID divergence between snapshot readers (amplifies Q7)
- Verified with protected ID inside the frozen list: `coverage_open_ids`
  (`triage/snapshot.py:43-52`) returns it (key-present path never subtracts
  `protected_review_issue_ids` despite computing them), while
  `_explicit_active_triage_issue_ids` (`:78-80`) and `live_active_triage_issue_ids`
  (`:83-104`) exclude it. Completion denominators (`triage_coverage`, `:154-176`)
  read through `coverage_open_ids`, so a protected finding inflates the triage total
  and can never count as organized (Q13 strips its cluster/queue refs) — permanent
  1-item shortfall that reads as "not yet dispositioned" until the freeze is rebuilt.
  `active_triage_issue_ids` with missing key + `state=None` returns `set()` (`:65-75`),
  conflating unfrozen with frozen-empty for any caller that passes no state.

## Checked and found sound (no finding)
- Scan reactivation durable inertness (`:475-500`): durable-skip open members do not
  reactivate; deferred members correctly do not override completion.
- `clear_protected_triage_artifacts` focus clearing for emptied auto clusters (`protection.py:265-272`).
- `_sync_active_auto_cluster_queue_membership` respects `skipped` and protected IDs (`auto_cluster.py:231-270`).
- Review-import queue-append respects skipped (`sync/review_import.py:65-70,248-255`).

## Prioritized top-5
1. **Q1** — Normalize-on-every-`ensure_plan_defaults` resurrects superseded members; reconcile not idempotent. Suppress log-replay for superseded/skipped IDs (or write system `cluster_remove` entries) and stop running membership recovery outside load.
2. **Q3** — `add_to_cluster` → queue∩skipped → `save_plan` validation failure. Guard skipped in manual add (mirror auto path) or make `validate_plan` failure unreachable by construction.
3. **Q4** — `move_items` silently un-skips permanent/protected skips without state reopen; promoted IDs never demoted. Route reorder through `unskip_items` semantics or refuse skipped IDs.
4. **Q2** — Autofix bypasses plan resolve authority/guard entirely, leaving queue/clusters/steps desynced until scan supersede. Route through living-plan resolve path.
5. **Q5** — Re-skip downgrades durable dispositions; scan then erases the judgment via supersede. Refuse or warn on kind downgrade; honor durable skip in `_supersede_id`.
