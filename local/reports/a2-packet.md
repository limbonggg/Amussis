# A2 god-package split packet (spawn after narrow-ports merges)

Worktree fresh off new main, branch fix/plan-package-split. ABSOLUTE paths mandatory. Report to local/reports/a2-completion.md.

## Recon facts (verified)
- 79 files: root 19, sync/13, triage/11+stages3+validation8=22, operations/6, schema/4, policy/4, lifecycle/4.
- External import fan-in: schema/__init__ 115, persistence 48, operations/cluster 28, refresh_lifecycle 22, operations/skip 19, triage/protection 16, policy/project 16, triage/snapshot 15, skip_policy 14.
- Split order (recon): schema -> triage_core -> lifecycle -> operations -> persistence -> policy -> sync -> triage.
- Pre-work deletions: review_coverage delegates (import snapshot direct), repoint plan_state_access to snapshot/protection direct, completion_decisions to playbook direct (note: facade redesign already made completion_decisions public — verify current state on new main).
- Promote _remove_id_from_lists/_dimension_name_for_issue before moving ops/triage.
- Pin with arch_graph --drop simulations.

## Integration context (post narrow-ports)
- Narrow ports exist now (contracts.state_types etc.) — the schema consumption shape CHANGED; re-derive the schema census on the new base before splitting. The recon fan-in numbers are pre-ports.
- Facade batch landed: completion_decisions helpers are public APIs now; framework facade rule exists.
- Filesize ratchet exists: the split must not CREATE new >500 LOC modules (baseline may only shrink — a split that fragments properly shrinks entries naturally).

## Acceptance
- _plan root shrinks from 19 root files toward the recon target structure; public facades unchanged in behavior (plan_state/plan_ops/plan_triage surfaces byte-stable API).
- facade baseline may only shrink; filesize baseline may only shrink; no new upward edges; cycles at or under budget.
- plan suites + arch suite + broad sweep green.
