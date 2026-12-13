# D1 implementation packet — scan --measure-only

Worktree /home/viclatez/w-d1, branch feat/measure-only-scan. ABSOLUTE paths. Report to local/reports/d1-completion.md. Design doc (REQUIRED READING, contains the invariant rationale and spike evidence): local/reports/d1-design.md + local/reports/d1-invariant-spike.md.

## What this is

A scan lane that refreshes mechanical truth mid-cycle WITHOUT lifecycle semantics. Justified use case: operator in execution phase with dozens of mechanical items wants scan-verified proof of partial progress without draining the queue or force-rescan (which resets plan_start as penalty).

## Invariants (spike-proven, pin FIRST before implementation)

Write the invariant pin test FIRST and watch it pass on unmodified tree (these already hold):
1. Subjective assessment SCORES + subjective work items byte-stable across any scan.
2. Staleness markers (needs_review_refresh/stale_since/refresh_reason) mutate per marks_dims_stale mapping — this is BY DESIGN and the lane keeps it.

Then implement so these hold for --measure-only specifically:
3. plan_start_scores NEVER consumed/cleared in the lane.
4. No lifecycle progression: no postflight_scan_completed mark, display phase identical before/after.
5. Provisional override expiry does NOT run in the lane.
6. Structural reconcile (apply_plan_reconciliation — rekey/resurface/queue structure) DOES run — mechanical resolution is measurement's point.
7. Lifecycle ticks `_clear_plan_start_scores_if_queue_empty` and `_mark_postflight_scan_completed_if_ready` (app/commands/scan/plan_reconcile_scores.py) are SKIPPED in the lane.

## Surface decisions (architect-fixed)

- Flag: `scan --measure-only` (NOT --mechanical-only; measurement semantics is the honest name). Incompatible with --force-rescan (usage error — they contradict).
- Output schema identical to normal scan; progression event distinct: measure_only_scan_completed.
- Gate: preflight exempts the lane but the flag must be explicit — never silently full-scan.
- status/next: if last measurement-scan is newer than last full scan, surface it (mechanical truth freshness visibility) — investigate how last_scan is consumed before deciding the exact display; minimal honest version: progression/query carries the distinction, terminal status notes it in one line.
- reference/cli.md + CHANGELOG entries required (user-visible). SKILL.md: scan semantics documented there? check and bump if touched.

## Implementation shape (from recon)

- preflight: app/commands/scan/preflight.py::scan_queue_preflight exempt.
- merge path: app/commands/scan/workflow_reporting.py::_merge — the reconcile call must propagate the lane; skip provisional expiry (_expire_provisional_overrides at the top of the same function).
- lifecycle split: app/commands/scan/plan_reconcile.py::reconcile_plan_post_scan and plan_reconcile_scores.py — pass the lane down; skip the two tick functions only, keep structural reconciliation.
- Record the lane in scan metadata (scan_completeness or a new scanned-as field) so consumers can tell measurement scans from full scans.

## Acceptance

- Invariant pins 1-7 as automated tests (1-2 on normal scan, 3-7 on the lane).
- Live fixture proof in report: mid-cycle measure-only scan refreshes mechanical findings, subjective scores byte-stable, staleness markers updated, plan_start intact, phase unchanged.
- scan/plan suites + arch suite + broad sweep green (PIL failure exempt); CHANGELOG + cli.md updated.
