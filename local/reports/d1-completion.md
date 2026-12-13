# D1 completion — `scan --measure-only`

Branch `feat/measure-only-scan` in worktree `/home/viclatez/w-d1`, commits
`f005315` (lane) + `18f750c` (folded marker stamps). Not pushed.

## What shipped

`amussis scan --measure-only` refreshes mechanical truth mid-cycle without
lifecycle semantics:

- Preflight exempts the explicit lane flag (never a silent full scan).
- Structural reconciliation still runs (`apply_plan_reconciliation`:
  rekey/resurface of mechanical ids), so mechanical resolution is recorded.
  The boundary pipeline (`reconcile_plan`) does not run in-lane: its
  subjective pruning/triage-artifact resets wait for the next full scan.
- Lifecycle ticks are skipped: plan-start seed/clear, postflight mark,
  the boundary pipeline (`reconcile_plan`: synthetic injection + persisted
  phase rewrite), and provisional override expiry.
- Conflicts refused before preflight (exit 2): `--force-rescan`,
  `--reset-subjective`. The reset is also skipped in `prepare_scan_runtime`
  for library callers that bypass validation.
- Completion records a distinct `measure_only_scan_completed` progression
  event (no `scan_complete`, no `postflight_scan_completed`, no checkpoint,
  no entered-planning).
- Scan metadata: `last_measurement_scan` + `measure_only_scans_since_baseline`
  in `scan_metadata`, carried through the schema load round-trip by
  `carry_measurement_metadata` (contracts `state_reads`); a full scan clears
  both. `scan_history` rows carry `measure_only: true` only in the lane.
- `last_scan` stays at the last full scan. `scan_count` still advances
  (cadence consumers — progression trim, skip age, wontfix decay, fresh-
  assessment window — key off it; the detector cache invalidates on file
  fingerprints, never on this counter).
- Lifecycle readers fold measurements back out via
  `engine._plan.operations.lifecycle_scan_count` (facade: `engine.plan_ops`):
  the scan gate (`scan_gate_status` current side only — folding both sides
  cancels), the postflight-marker comparison in `sync/workflow.py`
  (equality on the folded count), skip resurfacing in `reconcile.py`, and
  the synthetic-workflow review reader. All three marker writers (triage
  completion, trusted import, scan postflight) stamp the folded count —
  markers are equality-compared, so a raw stamp after a measurement would
  read stale with no lifecycle scan having run. Pinned by
  `test_marker_stamped_after_measurement_reads_current`.
- `status` prints one freshness line when the last measurement is newer
  than the last full scan; `status --json` carries `last_measurement_scan`;
  the scan query payload carries `measure_only`.
- Docs: SKILL v38→39 (stamp + `SKILL_VERSION` + `make sync-docs`),
  `reference/cli.md`, `CHANGELOG.md`. Ratchets kept green without blessing
  growth: builder split to `engine/_state/progression_measure.py` (door:
  `amussis.state_ops`, umbrella pin 51→52 reviewed as a one-name diff);
  refusal helper extracted to `scan/workflow.py`; metadata carry extracted
  to contracts; grandfathered oversized modules net-shrunk or unchanged.

## Invariant pins (`amussis/tests/commands/scan/test_scan_measure_only.py`, 22 tests)

Written first; pins 1–2 passed on the unmodified tree (8 passed / 8 lane
tests red before implementation — fail-pre/pass-post verified).

1. Subjective scores + subjective work items byte-stable across a scan.
2. Staleness markers move per `marks_dims_stale` (orphaned →
   `design_coherence`): `needs_review_refresh` / `stale_since` /
   `refresh_reason=mechanical_issues_changed`, score untouched.
3. `plan_start_scores` never consumed in the lane (normal-scan seeding
   control included).
4. No postflight event / checkpoint; display phase identical before/after.
5. Provisional expiry skipped in the lane (normal-scan expiry control).
6. Structural reconciliation runs (dead mechanical id superseded).
7. Lifecycle ticks skipped (no seed/clear log entries).
Plus: gate exemption + unflagged-still-blocks, `--force-rescan` and
`--reset-subjective` conflicts, metadata last-full-scan preservation and
full-scan clearing, history-row marking, load round-trip byte-identity,
scan-gate blocked-stays-blocked, postflight-marker currency, skip
non-resurfacing.

## Live fixture proof

Invocation (worktree code; the editable install otherwise resolves to the
main checkout):

```bash
PYTHONPATH=/home/viclatez/w-d1 /home/viclatez/w-d1/.venv/bin/python \
  -m amussis.cli scan --path /tmp/d1-fixture            # baseline (full)
PYTHONPATH=/home/viclatez/w-d1 /home/viclatez/w-d1/.venv/bin/python \
  -m amussis.cli scan --measure-only --path /tmp/d1-fixture
```

Observed on the persisted fixture state/plan/progression:

- Mechanical findings refreshed and resolved by the lane
  (`unused::dead.py::*` → `auto_resolved`; new `facade::imp.py`,
  `orphaned::orphan_big.py` open).
- Subjective assessment `design_coherence` score stayed 80.0 while
  `needs_review_refresh=True`, `refresh_reason=mechanical_issues_changed`,
  `stale_since` stamped (orphaned churn) — markers move, score does not.
- `plan_start_scores` byte-identical (`strict 93.8` before and after).
- Phase unchanged; progression holds `measure_only_scan_completed`
  events only (0 postflight, no lane `scan_complete`).
- `scan_gate_status` folded: `(False, 4, 4)` — still blocked.
- `status`: `Mechanical findings measured … (last full scan: …); lifecycle
  unchanged.` and `last_scan` remains the full scan's timestamp.
- `--measure-only --force-rescan` refused, exit 2.

## Gates

- `make lint`: pass. `make typecheck` (618 files): pass. `make arch`: pass.
- `tools/arch` pytest: 60 passed.
- Focused suites (scan/state/plan/bundled-sync): 2303 passed.
- Broad sweep: 13522 passed, 20 skipped, 1 failed —
  `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  (PIL/font rendering). Verified pre-existing: fails identically on the
  clean tree with this change stashed. Exempt per packet.
