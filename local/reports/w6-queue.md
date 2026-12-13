# W6 Queue Completion Authority — Report

Worktree: `/home/viclatez/w6-queue`, branch `fix/queue-completion-authority` (base `693e029`). Not committed, per convoy rules.
Lens: `convoy-queue.md` Q1–Q17 + architect-added Q18 (D-loop). Spec: `dev/QUEUE_LIFECYCLE.md` (completion authority = explicit user actions only).

## Verification summary

- `make lint typecheck arch ci-contracts` — green (re-run on final tree).
- Scoped suites (plan/, commands/plan/, commands/resolve/, commands/autofix/, protection/sync engine tests): 2140 passed.
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/` (final tree): **11483 passed, 1 failed, 20 skipped**. The single failure is the documented pre-existing host issue: `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` (PIL/font, fails on main too).
- New pins: `amussis/tests/plan/test_queue_completion_authority.py` (51 tests after follow-up rounds). Fail-pre evidence: same file against base `693e029` → **34 failed / 13 passed** (13 = behavior-preservation pins; Q2/Q5/Q7 pins fail pre-fix via ImportError/TypeError for the new APIs they pin). Post-fix: 51/51 pass.
- Sentinel advisor blocker on Q18 (defer hash advance froze escalation): fixed by not advancing `issue_snapshot_hash` while deferred + escalation pin (scan_count 10→12 injects by 3rd sync). Accepted and re-verified.
- Post-review follow-ups (all accepted with evidence): Q7 load-path exemption + snapshot degradation + sync degradation; Q14 offset-duplicate dedupe; Q9 absent-member focus; Q10 durable placement strip. Details in the addendum.

## Per-finding

### Q1 [MAJOR] Log-replay resurrection — FIXED
Root cause: `normalize_cluster_defaults` rebuilt membership from execution-log adds minus removes, never consulting `superseded`; scan strips wrote no `cluster_remove`, so replay resurrected members and reconcile flip-flopped.
Fix: (a) normalize excludes superseded ids from every membership source; (b) `_remove_action_references` appends system `cluster_remove` per stripped cluster; (c) restore path appends system `cluster_add` so later-add clears the remove in replay. Pins: `test_q1_superseded_member_not_resurrected_by_normalization`, `test_q1_scan_supersede_writes_cluster_remove_and_reconcile_idempotent` (scan→scan no flip-flop), `test_q1_skipped_member_keeps_membership` (preservation).

### Q2 [MAJOR] Autofix bypassed living-plan cascade — FIXED
Root cause: `_apply_and_report` flipped state via `mutate_state` only; plan queue/clusters/steps/ledger never moved.
Fix: new `_apply_resolution_to_plan` (purge, actor=`autofix` resolve log, step completion with state-aware refs, restore-then-sync manual cluster statuses, uncommitted ledger); `_apply_and_report` routes through `mutate_state_and_plan` when a living plan exists, state-only door otherwise. Pin: `test_q2_autofix_resolution_purges_plan_and_completes_steps` (fail-pre: ImportError/new symbol).

### Q3 [MAJOR] add_to_cluster queued skipped ids — FIXED
Fix: manual add keeps membership for skipped ids but never queue-places them (mirror auto path); protected ids also excluded. Pin: `test_q3_add_to_cluster_never_queues_skipped_issue`.

### Q4 [MAJOR] move_items un-skipped durable/protected; promoted never demoted — FIXED
Fix: `move_items` refuses ids with protected skips (ValueError; command layer surfaces gate), pops only non-durable skip entries, and `bottom` demotes from `promoted_ids` (`top` promotes). Pin: `test_q4_reorder_refuses_protected_skip_and_never_pops_it`, `test_q4_reorder_bottom_demotes_promoted`, `test_q4_move_cluster_skips_durable_members`.

### Q5 [MAJOR] Re-skip downgrade + _supersede_id vs durable skip — FIXED
Fix: `skip_items(allow_downgrade=False)` refuses durable→lesser downgrade (engine ValueError + command-layer `PlanGateBlockedError` pre-check in `cmd_plan_skip`); `_supersede_id` honors durable skips (returns False, strips refs with audit but keeps disposition); dead-everywhere tombstones still clean skip bookkeeping while keeping the tombstone record. Pins: `test_q5_reskip_refuses_durable_downgrade_without_force`, `test_q5_reskip_with_downgrade_flag_replaces`, `TestCrossLanguageTombstoneSkips` (existing, green).

### Q6 [MAJOR] Resolved-status sets diverge (resolve vs scan); absent-member completion next-scan — FIXED
Fix: scan-side completion reuses the wave-5 shared `sync_manual_cluster_statuses` (single `_RESOLVED_STATUSES`); absent member superseded + fixed member superseded as nonactionable in the same scan → cluster completes same-scan. Pins: `test_q6_absent_member_superseded_and_cluster_completes_same_scan`, `test_q6_durable_skip_member_blocks_completion` (preservation), existing `test_reconcile_reactivates_*` green.

### Q7 [MODERATE-MAJOR] Frozen scope corrupt/empty/missing + overwrite-on-restart — FIXED
Fix: `TriageScopeCorrupt` raised by snapshot readers for present-but-corrupt freeze (never silently unscoped); `active_triage_issue_scope` propagates; `cmd_plan_triage` converts to `PlanGateBlockedError` with recovery text; display guardrail degrades without crashing. Empty freeze unified to *no key* at writers; legacy `[]` never short-circuits readiness while live open findings exist. Freeze is write-once per run (`ensure_active_triage_issue_ids` returns existing valid freeze unchanged). Pins: `test_q7_corrupt_frozen_scope_fails_closed`, `test_q7_empty_freeze_never_readiness_true_with_live_open`, `test_q7_empty_freeze_written_on_clean_tree_unifies_to_no_freeze`, `test_q7_existing_freeze_not_overwritten_on_restart`. Existing `test_empty_triage_scope.py` malformed-scope test updated to the fail-closed contract (it pinned the defect).

### Q8 [MODERATE] Deferred blocks step completion; suffix tightening; legacy detail — FIXED
Fix: `_step_ref_sets` counts deferred/triaged_out as blocking; `_ref_matches_fixed` allows suffix matching only at `::` boundaries (exact for full refs); legacy resolve entries (missing/empty/status-less detail) count as fixed, explicit non-fixed never. Pins: `test_q8_deferred_member_blocks_step_completion`, `test_q8_suffix_match_must_land_on_segment_boundary`, `test_q8_boundary_suffix_still_matches`, `test_q8_legacy_detail_empty_counts_as_fixed`.

### Q9 Cluster guards + focus — FIXED
Fix: add/merge into done clusters reactivates (canonical case-insensitive status reader — `"Done"`/`"DONE"` normalized in `infer_cluster_execution_status`); `set_focus` uses the semantic reader; focus clears when all remaining members are skipped. Pins: `test_q9_add_to_done_cluster_reactivates`, `test_q9_merge_into_done_target_reactivates`, `test_q9_set_focus_normalizes_done_casing`.

### Q10 Review-import prune — FIXED
Fix: stale prune (non-durable) writes superseded records with origin capture + strips membership/queue/promoted/skip bookkeeping; durable skips inert (never superseded/popped, membership kept) — but queue/promoted *placement* still strips for stale durable ids, because placement is not disposition and `queue_order∩skipped` overlap makes `validate_plan` refuse the save (verified live). Status sync after. Pin: `test_q10_import_prune_writes_superseded_and_respects_durable` (stale-durable shape + `validate_plan` OK).

### Q11 User-modified eviction — FIXED
Fix: `user_modified` set on add/merge/reorder/promote into auto clusters; user-modified member sync prunes departed members both ways and preserves promoted execution status; eviction skips user-modified members; `prune_stale_clusters` keeps emptied-by-departure user-modified clusters (born-empty still prunes — existing test green). Pins: `test_q11_add_merge_promote_user_modified`, `test_q11_user_modified_members_sync_prunes_and_promotes`, `test_q11_promoted_before_detector_loss_not_evicted`.

### Q12 Phase cleanup + stale prune — FIXED
Fix: `prune_synthetic_for_phase` also prunes promoted ids matching pruned prefixes and clears focus on emptied clusters; pipeline runs cleanup before final phase derivation; `_prune_stale_review_queue_entries` fails closed when `known_ids is None` and id absent from state (production scan callers pass the union). Pins: `test_q12_phase_cleanup_prunes_promoted_and_focus`. Existing pipeline tests updated to pass `known_ids=set()` (they pinned prune-without-union).

### Q13 Protection sanitation — FIXED (contract-preserving)
Lens title says strip is "(by design, sharp edges)". Queue/promoted carry no provenance (reorder/promote write none), so strip-all remains the contract — verified against module docstring + two pre-existing tests. Real fix kept: override user prose (description/notes) survives with cluster pointer cleared (previously whole override popped); dispositions popped; reopen provenance (observe_auto/system-kind) unchanged. Docstring rewritten to state the contract honestly. Pins: `test_q13_protection_keeps_manual_membership_and_override_prose`, `test_q13_protection_strips_automation_owned_placement`. `test_skip_rejects_explicitly_protected_review_id` updated to assert the strip (it already did; my intermediate edit reverted).

### Q14 move_items offset/dup — FIXED
Fix: per-item swap semantics in queue order (each mover swaps `offset` non-movers; contiguous blocks keep internal order; non-contiguous `[b,d]` up 1 → `[b,a,d,c,e]`, down 1 → `[a,c,b,e,d]`); duplicate queue entries collapsed (movers stripped fully then re-inserted). Pins: `test_q14_noncontiguous_up_shifts_one_slot_only`, `test_q14_down_one_shifts_one_slot`, `test_q14_duplicate_queue_entry_collapsed_on_move`. Existing `test_move_items_down_offsets_moving_block_as_unit` green unmodified.

### Q15 Epic durable-liveness audit — FIXED
Fix: wontfixed/dead epic members get superseded records with `origin_cluster` (epics included in origin capture for audit; restore still refuses epic targets). Pin: `test_q15_epic_wontfix_member_superseded_with_origin`.

### Q16 Reactivation same-scan ordering — FIXED
Fix: resurface runs before the shared cluster sync; superseded-prune keeps alive-again ids' skip bookkeeping so resurface owns expiry same-scan. Pin: `test_q16_resurfaced_member_reactivates_done_cluster_same_scan`.

### Q17 Frozen-scope protected divergence — FIXED
Fix: `coverage_open_ids` subtracts protected ids on the frozen path too (all readers agree). Pin: `test_q17_coverage_open_ids_excludes_protected`.

### Q18 (D-loop, architect-added) Backlog respawn — FIXED
Root cause: (1) `plan backlog` wildcard matched already-resolved ids (stale skip bookkeeping on renamed/fixed ids) and counted/reopened them; (2) each small reopen batch after a completed triage immediately re-injected a full 7-stage mini-triage at the queue front, and the queue-order guard then blocked unrelated resolves (108 blocked resolves/cycle in field evidence — guard already expands cluster fronts; the front-loaded mini-triage was the compounding factor).
Fix: (1) `cmd_plan_backlog` filters candidates by state status — already-resolved ids are never backlog-eligible/reopened/counted; (2) `_sync_hash_change`: post-completion new batches ≤4 route through the existing defer tracker (bounded by 3-scan/7-day escalation) instead of immediate inject; hash deliberately not advanced while deferred so escalation re-triggers. Pins: `test_q18_backlog_never_reopens_already_resolved_ids`, `test_q18_small_new_batch_after_completed_triage_defers_not_injects`, `test_q18_stable_deferred_batch_escalates_after_three_scans` (Sentinel pin), `test_q18_large_new_batch_after_completed_triage_still_injects`.

## Files touched (29 modified + 1 new test file)

Engine: `operations/{cluster,lifecycle,queue,skip}.py`, `scan_issue_reconcile.py`, `schema/normalize.py`, `step_completion.py`, `cluster_semantics.py`, `auto_cluster.py`, `auto_cluster_sync_issue.py`, `sync/{auto_prune,phase_cleanup,pipeline,review_import,triage}.py`, `triage/{lifecycle,protection,snapshot}.py`, `triage/stages/helpers.py`, `triage/validation/completion_decisions.py`.
App: `autofix/apply_flow.py`, `plan/override/skip.py`, `plan/triage/cmd.py`, `resolve/living_plan.py`, `helpers/guardrails.py`.
Tests: new `tests/plan/test_queue_completion_authority.py`; updated `test_empty_triage_scope.py` (Q7 contract), `test_reconcile_pipeline.py` (Q12 known_ids), `test_skip.py` (comment only — assertion restored to contract).
Docs: `CHANGELOG.md` [Unreleased] ### Fixed entry. No `docs/SKILL.md` change → no SKILL_VERSION bump.

## Deferred / rejected / notes for integrator

- Q13 provenance-keeping for queue placement: **rejected with evidence** — no provenance is recorded for hand placement, module contract + tests pin strip-all; kept the prose-preservation half instead.
- Q18 threshold (≤4) is a judgment call: batches above it inject immediately (existing tests pin immediate injection for first-triage flows; threshold applies only after a completed triage). Tune constant in `sync/triage.py:_sync_hash_change` if field data disagrees.
- Queue-order guard compounding (architect note): guard already treats cluster fronts atomically (`_front_item_ids`/`_prune_front_covered_clusters`); remaining strict-order friction is agentux-F2 territory (discoverability), not changed here beyond removing the front-loaded mini-triage respawn.
- Sentinel Q18 blocker: accepted, fixed, pinned (see Q18).
- Pre-existing failure untouched: scorecard PIL test.

## Addendum — post-review follow-ups (accepted with live evidence)

- **Q7 load path**: `_META_ID_LISTS` repair silently rewrote on-disk corruption (`"oops"`, `[5]`) to `[]`, defeating `TriageScopeCorrupt` on the real path. `active_triage_issue_ids` removed from both repair lists (mirrors protected-record precedent in the same file); corruption now survives load. `validate_plan` does not gate meta shapes — checked. Existing `test_non_string_triage_meta_ids_do_not_crash_the_triage_policy` updated to the fail-closed contract (other lists still repair; frozen scope survives and raises).
- **Q7 snapshot/sync degradation**: `build_triage_snapshot` degrades corrupt freeze to unfrozen+stale (queue serving/`next`/phase derivation must not traceback); `sync_triage_needed` validates via `frozen_scope_or_raise` and degrades to deferred + loud warning at the scan/import seam. Triage *decisions* still refuse via `cmd_plan_triage` → `PlanGateBlockedError`. Pins: `test_q7_corrupt_freeze_survives_load_and_snapshot_degrades`, `test_q7_corrupt_freeze_round_trips_through_disk`.
- **Q14 offset duplicates**: `_apply_offset_swaps` restored the original order verbatim, re-inserting one copy per occurrence (`["b","c","a","a"]` up/down kept count 2). Restore now deduplicates; unique queued movers. Pin: `test_q14_duplicate_queue_entry_collapsed_on_offset_move`.
- **Q9 absent-member focus**: `_cluster_has_open_member` treated absent members as open (`else True`). Weighing against the pre-existing sequential-resolve contract (absent-only batch keeps focus; absence blocks completion per the shared sync rule), the settled semantics is focus-follows-incompletion: open/deferred/absent all count unresolved; all-resolved clears. Pin: `test_q9_absent_member_blocks_focus_completion`. (The Sentinel "present-open-only" variant was rejected: it broke `test_plan_resolve_counts_persisted_member_statuses[None-False]`.)
- **Q10 (verified live)**: stale durable id kept in both `queue_order` and `skipped` → `validate_plan` raised `IDs cannot appear in both queue_order and skipped`. Resolution applied: durable stale ids lose queue/promoted placement only; skip entry + membership intact; never superseded. (A *live* durable id hand-queued while skipped is pre-existing invalid input, not import-created — the import append loop already guards `skipped_ids`.)
- Rejected after weighing: split contiguous-block vs per-item Q14 models (unified per-item model passes all pinned contracts); Q13 placement provenance (no provenance recorded).
