# w8-residual — engine residuals R1–R3 completion report

Worktree `/home/viclatez/w8-residual`, branch `fix/engine-residual-hardening`.
WIP commit `0987acf` (R1–R3 first pass) already on the branch; this
completion pass adds 37 uncommitted files on top (74 files vs base
`49b3736` total; 23 of them test files). Architect integrates; no
push. Leaked-edit audit: every touched file confirmed present in
this worktree via `git status`; the main checkout's CHANGELOG was
reverted by the architect and the entry recreated here with
absolute paths.

## R1 — D-D: retire synthetic `subjective::*` queue ids (landed)

- Dimensions surface only as canonical `subjective_review::.::<dim>`
  assessment requests (state-persisted, synthesized when owed) and
  dimension health in status/score surfaces. Retired ids are stripped
  from `queue_order` at plan load (input-boundary migration).
- `plan resolve`/`skip` on a retired id refuses with a teaching error
  naming the re-review door (no silent exit-0 success).
- Serving correctness restored end-to-end (the retirement initially
  broke several surfaces; all fixed with production-code corrections,
  verified against the real builders):
  - Initial-review items lead the queue ahead of plan-positioned
    objectives (ranking short-circuit + snapshot lane precedence
    scoped to initial lane only).
  - Breakdown counts canonical requests as subjective work
    (`is_subjective_queue_item` recognizes assessment requests).
  - Scan summaries/nudges name the served initial review
    (`subjective_review_head` recognizes canonical requests).
  - Same-cycle trusted-import coverage suppresses synthesized
    requests (`_suppressed_same_cycle_refresh` restored into the
    canonical builder; marker exception only for proven-owed
    uncovered stale dims; legacy covered-id logs translated).
  - Stale synthesis gated to below-target/scoreless (the old
    `_needs_subjective_review` contract; config target honored).
  - `current_stale/under_target/unscored` ids resolve dimension keys
    from display names when detector payloads are absent
    (projection backfills `dimension_key`).
  - Pipeline display phase and snapshot phase agree on canonical
    initial review (fresh-boundary evidence from unscored policy;
    policy fallback when policy=None).
  - Import covered-ids canonicalized; prune handles both spellings.
  - Legacy `subjective_review::<dim>` malformed ids in fixtures
    corrected to canonical shape (deduped at assembly).
- Pins updated across 20 test files to canonical contracts; the
  configured-threshold pin restored verbatim to its original
  expectation (both queues empty at target 85) after an advisory
  caught an invented inverse contract.

### Preflight decision (option A, per architect)

Canonical requests blocked plain rescans exactly as mirrors did,
conflicting with the provisional-expiry contract (scores expire
inside a scan at scan_count+2; taught path is import →
`--scan-after-import` → next scan). Implemented the scoped
extension: a queue consisting solely of stale re-review requests
with a pending provisional expiry clears plain rescan (operator
line explains why). Unassessed/initial reviews, mixed queues, and
stale queues without pending expiry still block; `--force-rescan`
remains the attested door. Both arms pinned fail-pre/pass-post;
precedent test docstring updated to state what it now protects
(cycle churn); `dev/QUEUE_LIFECYCLE.md` gained the expiry-path note.

Owner-direction follow-up (flagged, not decided): whether pending
subjective work should gate mechanical scanning at all.

## R2 — D-P: M1 scan-side `declared_detectors` plumbing (landed)

Scan workflows declare executed detectors through to merge options;
the deselected-detector arm activates and the label-fallback arm
dies in production. The pending-plumbing pin in
`test_merge_precedence_pins.py` inverted into behavioral coverage.
CHANGELOG entry included.

## R3 — D-N: scan-scoped masked/stripped view cache (landed)

Per-scan cache of stripped/masked companions keyed by
(path, mtime/size) plus identity cache for in-memory bodies,
shared across detectors within one scan; scan-scoped (no
cross-scan staleness), lazily populated per first use.

Bench (rustdet worker's frozen 5,001-file corpus, `/tmp/w7agg5k`):
aggregate measured **~15s post-R3** (15.56s / 14.97s runs). The 25s
pre-R3 baseline is the rustdet worker's figure, not re-measured in
this pass — treat the delta as worker-reported, the ~15s absolute
as measured. Memory: cache holds at most one companion per
consulted file for the scan duration; released at scan end.

## Verification

- `make lint typecheck arch ci-contracts`: green.
- Full sweep `.venv/bin/python -m pytest -q amussis/tests/`:
  **11,618 passed, 20 skipped, 1 failed + 1 load-flaky timing pin**.
  - `test_scorecard.py::test_long_project_and_dimension_labels_wrap...`:
    pre-existing PIL failure, reproduced on the main checkout base.
  - `test_utils.py` mask-ratio pin (`optimized < reference/2`):
    failed once under full-sweep load (0.053s vs 0.049s threshold);
    passes isolated (48 mask tests green); `text_utils.py` untouched
    by this branch. Classified load-flake, not a regression.
- Census progression: 70 failures (first sweep) → 4 (second) → 1
  (+flake) final. Every non-pre-existing failure was a
  retired-contract pin or a genuine serving gap fixed in production
  code (enumerated above).

## Honest residuals

1. **Preflight product question** (owner-direction): subjective
   gating of mechanical scans. Option A implemented as scoped
   exception; the general question remains open.
2. **Timing-pin flake**: mask-ratio assertion is load-sensitive;
   consider widening to best-of-5 or a 1.5x factor in a follow-up.
3. **PIL scorecard failure**: pre-existing on this host, untouched.
4. Provisional-expiry path depends on `subjective_assessments`
   payloads carrying `provisional_override`/`provisional_until_scan`;
   legacy states without stamps simply keep blocking (safe default).

## Files changed (completion pass: 37 uncommitted; 74 vs base incl. WIP commit)

Production: `plan_sync.py`, `preflight.py`, `pipeline.py`,
`assessment_refresh.py`, `helpers.py`, `ranking.py`, `selection.py`,
`snapshot.py`, `snapshot_partitions.py`, `synthetic.py`,
`projection.py`, `served_queue.py`. Docs: `CHANGELOG.md`,
`dev/QUEUE_LIFECYCLE.md`. Tests: 23 files (canonical-contract pins,
both-arm preflight pins, restored threshold pin).
