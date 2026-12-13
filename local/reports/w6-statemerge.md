# W6b — State-merge precedence (convoy-merge M1..M10)

Status: **done, uncommitted** on `fix/state-merge-precedence` (worktree
`/home/viclatez/w6-statemerge`). Precedence contract (operator disposition >
tree evidence > absence inference) holds in every pin.

Pins: `amussis/tests/state/test_merge_precedence_convoy.py` (26 tests).
Pre-fix run: **15 failed, 6 passed** (the 6 passes were the guard/control
pins). Post-fix: all pass. Final broad sweep on the finished tree
`.venv/bin/python -m pytest -q amussis/tests/`: **11458 passed**, 20
skipped, **1 failed** — only the pre-existing scorecard pin
(`test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`,
PIL/font, fails on main too). An intermediate sweep showed 4 additional
fixture collisions from the M5 behavior change; all were fixed at fixture
sites and the final sweep above is on the corrected tree.

Pre-existing test updates beyond the new pin file (each pins the defective
behavior or builds lang-less fixtures — see M5 note):

- `test_manual_scan_verification.py` — 3 fixtures now pass `lang="python"`.
- `test_scan_verification_idempotence.py` — `_state_with_resolution` stamps `lang="python"`.
- `test_merge_precompute.py` — `test_verify_disappeared_import_only_open_issue_is_excluded_through_second_guard` renamed to `..._is_exempt_from_second_guard` with the M4 contract + mechanical control (the old pin asserted exactly the M4 defect).
- `test_direct_coverage_split_modules.py`, `test_transitive_engine.py`, `test_python_unused_refusal_coverage.py`, `test_app_canonical_skip_freshness.py` — fixture records gain explicit `lang="python"` (production records are lang-stamped; see M5).

## Per finding

### M2 [HIGH] — attested FIXED downgraded verified auto_resolved

Root cause: `resolve_issues(reattribute_auto_resolved=True)` was a dead
parameter; `_resolve_matches` unconditionally wrote `resolution_kind=None`
and `scan_verified=False`. Scoring gates `fixed` on
`resolution_attestation.scan_verified` (`policy/core.py`), so the operator's
highest-precedence disposition strictly worsened the record's honesty state.

Fix (`resolution.py`): the flag is now implemented. When flag + `FIXED` +
previous `auto_resolved` + prior kind ∈ verified kinds
(`file_deleted`/`zone_policy`/`excluded`/`scan_absent`), the new manual
attestation carries `scan_verified=True` plus any prior
`scan_verified_at`/`scan_verification_text`, and `resolution_kind` is
preserved. `resolve_issue_ids` gained the parameter and eligibility widening
(`AUTO_RESOLVED` eligible only under flag + attestation; callers in
`skip.py` never pass it, so their behavior is unchanged).

Pins: verified reattribution stays exempt (`is_failure(...,
"verified_strict") is False`); unverified kind (`scan_excluded`) and
flag-off stays unverified; batch door threads it.

### M1 — clean-zero carryover had no liveness check

Root cause: carryover confirmed every previous-`potentials[lang]` key,
including globally deregistered detectors, with no freshness bound.

Fix (`merge.py`): new `MergeScanOptions.declared_detectors` (default
`None`). Carryover now (a) drops ids not in the global `DETECTORS`
registry — `DetectorMeta` has no lang field, so this arm only proves global
registration, not this language's phase set; (b) when a declared set is
supplied, intersects with it. Legacy pinned contracts
(`test_clean_zero_auto_resolve.py:39-65`, cargo_error/clippy_warning are
registered) pass unchanged; `declared=None` preserves legacy behavior for
direct/review callers.

Remaining arms (not faked with heuristics):

- **Label-fallback (M1a)**: a phase omitting `detector_ids` records crashes
  under its label, so `unconfirmed_detectors` never names the real id.
  Merge has no label→id map. Pinned as characterization
  (`test_label_fallback_crash_path_remains_open_pending_scan_plumbing`).
  Fix belongs scan-side: declare `detector_ids` on phases (or map labels)
  and plumb the declared set through `workflow_reporting.py` →
  `MergeScanOptions.declared_detectors` from the selected phases
  (respecting `include_slow`/profile). That file is outside this packet;
  the merge side is ready and gated by
  `test_declared_detectors_gate_blocks_carryover_for_absent_detector`.
- Direct callers supplying no unconfirmed set keep the pinned default-off
  guard (`test_reduced_coverage_merge.py:251`).

### M3 — `--force-resolve` help overpromised

Fix (`parser_groups.py`, scan `--force-resolve`): help now reads "Bypass
suspect-detector protection for confirmed detectors only (detectors with
reduced coverage or no run evidence stay protected)". The reduced-coverage
arm was pinned-correct and is untouched. The `zone_policy`-for-unconfirmed
taxonomy asymmetry was recorded in the lens as defensible (tree evidence);
no change.

### M4 — scan_excluded chain gaps

Fix (`merge_issues.py`): `_stamp_excluded_resolution` and
`_attest_stranded_scan_exclusions` now clear `suppressed`/
`suppressed_at`/`suppression_pattern`; the second exclusion guard carries
the import-only OPEN exemption with a `continue` (held open, never falls
through to `scan_absent` — the fall-through was caught by the new pin and
fixed). Zone-policy/`scan_absent` stamps clear suppression too, for the
same lifecycle-consistency reason.

### M5 — scope predicate divergence + lang-less records

Fix (`merge_issues.py`): the narrowed-scope branch treats `file == "."` as
in-scope, matching `scope.issue_in_scan_scope`. Lang guard is now total:
`if lang and previous.get("lang") != lang: skip`. **Decision: skip, do not
assign.** `DetectorMeta` carries no lang, so no owning language can be
derived for a lang-less record; assigning one from the detector would be a
guess. Production records are always lang-stamped (`scan.py:177`
`_stamp_issue_context`, upsert backfill), so the only lang-less population
is legacy/import records — exactly the records M5 flagged. They are now
skipped (counted in `skipped_other_lang`) by every lang-scoped scan and
processed only by lang-less merges. This is a documented behavior change
(CHANGELOG + `dev/ARCHITECTURE.md`); 8 test fixtures were updated to name
their owning lang explicitly (listed above). Sweep evidence: 52
`MergeScanOptions(lang=` call sites in tests; only the 4 broad-sweep
failures + 3 idempotence/manual pins collided, all fixture-side.

### M6 — wontfix corroboration invisible, note clobbered

Fix (`merge_issues.py`): `_mark_scan_verified` no longer overwrites a
wontfix record's `note`; the operator rationale survives and the evidence
lives on the attestation (`scan_verified=True` + text/timestamp), readable
by every consumer. No `resolution_kind` is stamped for wontfix — scoring
charges it in every mode and no consumer reads a verified kind for that
status (pin asserts kind stays `None`). The two duplicate upsert strip
sites on reappearance were left as-is (identical effect, merging them
would touch the deferred-merge control flow for no behavior gain); the
reappearance pin covers the outcome.

### M7 — backfill manufactured VERIFIED kinds from free text

Fix (`merge_issues.py`): `_backfill_auto_resolution_kind` recovers a kind
only with evidence cross-check — attestation carrying `scan_verified`
with timestamp+text, or the note matching the exact merge-written
boilerplate prefix. Free-text fragments no longer exempt a record. The
pinned legacy case (`test_clean_zero_auto_resolve.py:122`, exact
boilerplate note) still recovers `scan_absent`.

### M10 — semantic-corrections scope test

Fix (`merge_issues.py`): `scan_path not in (None, "", ".")` is narrowed;
`None`/`""`/`.` are full scope, matching `verify_disappeared` and
`scope.py`. Pinned for all three spellings.

### M8/M9 — documented (no behavior change beyond M9's fix)

`dev/ARCHITECTURE.md` Merge bullet now documents: partial-scan potentials
only grow (per-detector `max` until a full scan re-measures) and full-scan
wholesale replace dropping clean-zero denominators; the suspect guard's
detector-granular seeding vs record-granular exemptions.

M9 fix (`merge_issues.py`): scan-origin records of a mixed-origin detector
(`concerns` unconfirmed verdicts) lift the wall per record when the
detector is confirmed — **never on `import_merge`** (holistic imports
publish `concerns` potentials at `importing/holistic.py:179-192`; without
the clause an import would absence-resolve scan-origin records). Import-
only records stay behind the wall on both doors. Pins cover both doors.

## Gates

- `make lint` — clean. `make typecheck` — clean (610 files).
  `make arch` — 3 contracts kept. `make ci-contracts` — 11 passed.
- `test_bundled_sync.py` — 10 passed (no `docs/SKILL.md` touched; no
  SKILL_VERSION bump needed).
- Scoped suites (state/, resolve, scan-unconfirmed, queue-count, parser,
  review-coverage, plan exact-matching, scan-workflow-integration): green.
- Broad sweep (final tree): 11458 passed, 20 skipped; sole failure is the
  known pre-existing scorecard PIL/font pin.

## Files touched

- `amussis/engine/_state/resolution.py` (M2)
- `amussis/engine/_state/merge.py` (M1 gate), `merge_issues.py` (M4–M7, M9, M10)
- `amussis/app/cli_support/parser_groups.py` (M3 help)
- `amussis/tests/state/test_merge_precedence_convoy.py` (new pins, 26 tests)
- test fixture updates (8 files, listed above)
- `dev/ARCHITECTURE.md` (M8/M9 + M5/M1 notes), `CHANGELOG.md` `[Unreleased]` ### Fixed

## Follow-ups (outside this packet)

Status honesty (final-gate review): the `declared_detectors` gate is
**merge-side only — no production supplier exists yet**, so live scans
still use legacy carryover for the deselected-detector arm, and the
label-fallback arm remains live (`unconfirmed={"Rust build"}` still
confirms `cargo_error` → `scan_absent`). M1 is therefore **partially
landed**: deregistered arm + gate mechanism + pins are in; production
activation is the follow-up below, not done.

1. Scan-side: plumb `declared_detectors` from selected phases through
   `workflow_reporting.py`, and declare `detector_ids` on phases lacking
   them (closes M1 label-fallback arm).
2. QueueAuthorityWorker's `scan_issue_reconcile.py` was not touched; no
   coordinated change needed there — the merge-side interfaces it consumes
   (`verify_disappeared` signature, `MergeScanOptions`) are backward
   compatible (`declared_detectors` defaults to `None`).
