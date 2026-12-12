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
- `execute` exposes only objective fix work and execution clusters.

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

## Provisional-Expiry Scan Path

Manual-override provisional scores expire inside a scan at
`scan_count + 2`. A queue reduced to stale canonical re-review
requests (`subjective_review::.::<dimension>`, reason `stale`) does
not block that scan when a provisional expiry is pending — the
operator sees a line explaining why the scan proceeded. Unassessed
(initial) reviews, mixed queues, and stale queues without a pending
expiry still block a plain rescan; `--force-rescan` remains the
attested door for everything else.
