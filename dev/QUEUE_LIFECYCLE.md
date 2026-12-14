# Queue Lifecycle

The queue is one explicit cycle:

`scan -> review -> workflow -> triage -> execute -> scan`

## Rules

- `scan` is a first-class queue phase.
- `review` covers two entry paths:
  - initial subjective assessment after a fresh scan
  - post-execution non-objective review work after objective execution drains
- `workflow` covers post-review workflow items such as score communication,
  score import, and plan creation.
- `triage` follows workflow and exposes only triage stages.
- `execute` exposes only objective fix work and execution clusters — plus,
  always, judgment findings eligible for execution (see below).
- Purely synthetic meta-items in `queue_order` (`workflow::`, `triage::`,
  `subjective::`, `strategy::` gates that are not themselves objective
  findings) are planning steps, not execution ownership: they never
  gate objective findings out of execution.
- Judgment findings are executable-by-default: a finding from a judgment
  detector (`needs_judgment` or tier >= 4, excluding `auto_queue`
  detectors — for those, queue membership is the execution signal)
  is eligible for execution even when it was never queued (unless
  skipped), because auto-clustering never queues judgment detectors
  and queue membership must never hide them.
- Eligibility otherwise follows the queued-objective branch: if any
  objective finding is in `queue_order` (including a synthetic-prefixed
  ID that is itself an objective finding, e.g. `strategy::`), eligible
  objectives are exactly the queued objectives plus judgment findings;
  if no objective is queued and no substantive (non-synthetic) work
  is queued, every non-skipped objective is eligible; if no objective
  is queued but substantive work is, only judgment findings are eligible.

## Quarantined Disposition (review import)

A holistic review finding that a later re-import of its dimension does not
re-report is **quarantined**, not silently fixed. The
`quarantined` issue status means exactly:

- not `open`: no execution-queue work is generated from it;
- not resolved: it earns no score credit, `resolved_at` stays `None`, and it
  does not count in fixed/auto-resolved tallies. Because nothing was fixed,
  verified, or attested, it still counts *against* the score in every mode,
  exactly like `open` — score-free quarantine would let reviewer omission
  launder open debt out of the strict score;
- recoverable: `amussis plan reopen <id>` returns it to `open`; re-reporting
  the same identifier in a later import also reopens it. Confirming the
  disappearance is deliberate: re-import with `--resolve-missing`, or a
  full-sweep import whose per-dimension coverage meets the gate.

## Deferred Disposition

Deferred disposition is part of the `scan` boundary, not a separate cycle
phase. If deferred temporary skips exist, they block the scan step until the
user reactivates or permanently dispositions them.

## Persisted Phase vs Safety Net

The current lifecycle phase is persisted in `plan.refresh_state.lifecycle_phase`
for debuggability and normal transitions. Queue assembly still re-resolves the
phase from current visible items as a safety net, so stale saved phase state
cannot hide the correct next step after out-of-band changes.

## Completion Authority

Queue-tracked work is completed by explicit user actions such as
`amussis plan resolve`, `plan skip --permanent`, or `plan reopen`.

Scans and review imports may:
- add new work
- reopen previously completed work when it reappears
- corroborate an existing manual resolution

They do not silently complete open queue-tracked issues just because a detector
stopped reporting them in the latest scan.

A bare observe verdict is pending, not a completion: a
`false-positive`/`exaggerated` observe verdict records a pending
`triage_observe_auto` entry. It never flips state status to
`false_positive` and never satisfies triage coverage or completion.
Re-verification is explicit: `amussis plan skip --false-positive <pat>`
(or `--permanent`) completes it, while manually clustering the pending
item instead pops the pending entry and re-queues it as genuine work —
clustering is the re-verification in that direction.

## Provisional-Expiry Scan Path

Manual-override provisional scores expire on every genuine scan
(`scan_count + 1`), deferred or not — expiry is integrity, not a
lifecycle effect, and malformed stamps fail closed to expired. A
plain scan mid-queue refreshes findings but defers the lifecycle
effects — plan-start consumption and phase advance — until the queue
drains and the boundary fires; a queue-empty scan owns that transition.
`--force-rescan --attest "…"` is the attested cycle reset: it ends
the current cycle early and fires the boundary immediately.
