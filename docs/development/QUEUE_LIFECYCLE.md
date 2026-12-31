# Queue Lifecycle

The queue is one explicit cycle:

`scan -> review -> plan start -> triage -> execute -> scan`

## Rules

- `scan` is a first-class queue phase.
- `review` covers two entry paths:
  - initial subjective assessment after a fresh scan
  - post-execution non-objective review work after objective execution drains
- `plan start` (the workflow/plan-creation step) covers post-review
  workflow items such as score communication, score import, and plan
  creation.
- `triage` follows plan start and exposes only triage stages. Its stages
  (strategize/observe/reflect/organize/enrich/sense-check, then commit
  via `--complete`) are optional intermediate tools invoked as needed,
  not a mandatory serialized ceremony: bulk `plan apply`, cluster
  commands, and execution proceed without recording them. A stage you
  do invoke enforces its prerequisites (strategize first; observe after
  strategize; reflect after observe; organize after observe+reflect;
  enrich after organize is confirmed; sense-check after enrich is
  confirmed), and `--complete` still requires the recorded/confirmed
  chain it folds (organize/enrich/sense-check may be auto-confirmed
  inline by a non-empty `--complete --attestation` naming a cluster;
  strategize need only be recorded; enrich auto-confirm additionally
  requires no underspecified steps).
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
- Queue-emptiness previews use the skipped-tolerant empty check
  (`live_planned_queue_empty`): a queue holding only skipped work reads
  as empty there, matching execution eligibility, so previews stay
  consistent with execution and do not re-deadlock on a skipped-only queue.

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

## Skip and Wontfix Counters

- A temporary skip's `skipped_at_scan` stamp is the folded
  `lifecycle_scan_count`, not the raw per-language scan total. Resurfacing
  compares that same folded count against `skipped_at_scan + review_after`,
  so deferred mid-queue scans neither advance the stamp nor age the skip.
- A scan that re-detects a `wontfix` finding does not reopen it. The scan
  keeps the operator's disposition and raises a `stale_wontfix` advisory
  issue for re-triage; reopening remains an explicit operator action.
- Wontfix decay keys off the raw per-language scan counter: a deferred scan
  refreshes mechanical truth and counts toward decay, while lifecycle ticks
  (skip resurfacing and the cycle boundary) wait for a boundary scan.
- The project lifecycle count is the sum of the per-language folded
  counters. Two languages each scanned once read as two lifecycle scans;
  skip/resurface thresholds use that project-wide cadence. Per-language
  display reads the most-scanned language's ledger.

## Cluster Absence Evidence

- The scan path establishes a cross-state union (`known_ids`) from the
  scanned state and every readable sibling state. A cluster member absent
  from that union is scan-verified absence evidence, including a member
  dropped by load repair; the cluster may complete around it.
- Without the union (`known_ids=None`), or when a sibling state is
  unreadable, absence alone is not evidence (a supersession pointing at a
  live record still counts): the member needs an explicit disposition
  before the cluster may complete.
- An empty active cluster whose members carry unverified resolution kinds
  (for example `scan_out_of_scope`) stays active until an explicit
  operator disposition resolves the members; no time-out or janitor pass
  is applied.

## Persisted Phase vs Safety Net

The current lifecycle phase is persisted in `plan.refresh_state.lifecycle_phase`
for debuggability and normal transitions. Queue assembly still re-resolves the
phase from current visible items as a safety net, so stale saved phase state
cannot hide the correct next step after out-of-band changes.

## Completion Authority

Queue-tracked work is completed by explicit user actions such as
`amussis plan resolve`, `plan skip --permanent`, or `plan reopen`. This is the
completion authority for arbitrary open queue work: a detector merely stopping
reporting an item never silently closes it. Separately, the scan merge may
auto-resolve a finding only when it checks a concrete fact (`file_deleted`,
`zone_policy`, `excluded`, `scan_absent`, or `lang_absent`), and scan
reconciliation may then mark a manual cluster done when every member is
resolved; these are evidence-backed state transitions, not a silent
completion path for arbitrary queue-tracked work.

Scans and review imports may:
- add new work
- reopen previously completed work when it reappears
- corroborate an existing manual resolution
- apply the evidence-backed auto-resolution cases above

Attestations are per-door audit records, recorded verbatim:
- Shared operator attestation doors (for example resolve, skip, exclude,
  suppress, config writes, and review imports) validate through
  `amussis.base.attestation.validate_substantive_attestation`: at least 10
  characters, not an unedited placeholder, and not repeated padding.
- Triage `--confirm` and `--complete --attestation` require a non-empty
  statement and validate that it names the relevant dimension/cluster; they do
  not impose the shared 10-character gate. The recorded prose is not verified
  as true.
Genuine completion still requires the real fix plus a rescan — attestation
text alone completes nothing.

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
