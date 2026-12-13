# Narrative temporality (N1/N2) — report

Worktree: `/home/viclatez/w8-narrative`, branch `fix/narrative-temporality`.
No commit/push (architect integrates). Base: green consolidation tip.

## Root causes

**N1 — reopen provenance invisible in next/queue/plan surfaces.**
State already persisted the distinction (`first_seen`, `reopen_count`,
note text "Reopened (×N) — reappeared in scan"), but:

- Scan/manual/import reopen doors only refreshed `last_seen` (which
  every scan refreshes for every seen item) and rewrote the note. The
  moment of the latest reopen was nowhere in state, so "still open
  since triage" vs "reopened by latest scan" could not be told apart
  from data — only from note prose, which no surface rendered.
- Queue items inherit the persisted fields verbatim
  (`build_issue_items` copies the issue dict), but `next` JSON
  serialization dropped `first_seen`/`last_seen`/`reopen_count`, and
  no terminal surface (item card, compact drill-in, `plan queue`)
  printed any age/provenance line. `show` had a partial
  `reopen_count >= 2` warning only.

**N2 — score temporality unstated.**
Resolves already recompute persisted aggregates immediately
(`resolve_issue_ids` → `recompute_stats`; the frozen/live display in
queue_progress reads the live estimate), so the shown score is not
frozen at scan time — but no surface said what it covers or that
post-scan fixes await scan verification. The narrative headline spoke
of the number as simply live; `status --json`/envelope carried
`last_scan`/`scan_count` with no derived "fixes since scan" fact.

## Changes

### Persisted stamp (additive, no version bump)

`last_reopened_at` stamped beside the existing `reopen_count`
increment at every reopen door:

- `engine/_state/merge_issues.py` — inline scan reopen and deferred
  merged-duplicate reopen (the scan `now`).
- `engine/_state/resolution.py` — manual reopen (`now`).
- `intelligence/review/importing/holistic_issue_flow.py` — holistic
  merged-duplicate reopen (`utc_now()`).

Contract: `engine/contracts/issues.py` (`NotRequired`), queue type
`engine/_work_queue/types.py`. Schema normalization in
`engine/_state/schema.py`: no default seeded (absence must keep
reading as never/legacy reopened), non-string values dropped with a
repair report entry; `validate_work_item` flags a non-string stamp.
Version discipline: additive optional field, `CURRENT_VERSION`
unchanged (3) — old payloads load read-only-equivalent; readers
treat missing as unknown, never as a fabricated date. Scoring math
untouched.

### N1 derivation + surfaces

New single derivation `engine/_work_queue/temporal.py`
(`item_temporal`, `temporal_label`), exported via
`engine/work_queue.py`:

- `provenance`: `"reopened"` iff `reopen_count > 0`, else
  `"never_resolved"`.
- `first_seen`/`last_seen`: as recorded (null when absent/corrupt).
- `last_reopened_at`: persisted stamp; for legacy manual reopens
  without the stamp, the manual-reopen attestation's `attested_at`;
  otherwise null (unknown moment — never back-filled from
  `last_seen`, which would misdate it).
- Label: `Reopened ×N (last <ts>); first seen <ts>` vs
  `Open since <ts> (never resolved)`.

Surfaces:

- JSON: `next`/`backlog` serialization stamps `temporal` on concrete
  issue items and cluster members (`app/commands/next/output.py`);
  synthetic items (workflow/subjective/cluster meta) get no block —
  they have no persisted history to claim.
- Terminal: item card metadata line (`next/render.py`) and compact
  drill-in lines (`next/render_support.py`) print `Temporal: …`;
  `plan queue` rows carry a `[reopened ×N]` suffix tag instead (no
  detached lines, never-resolved rows untagged).

### N2 narrative + status

`compute_score_temporality` (`intelligence/narrative/signals.py`),
returned as `score_temporality` in `NarrativeResult`
(`intelligence/narrative/types.py`, `core.py`), appended to the
headline (`headline.py`):

- `measured_at`/`scan_count`: last completed scan (`last_scan`).
- `resolved_since_scan`: distinct issue ids with a *fixed* resolution
  after that scan — `fixed`/`auto_resolved` items stamped by
  `resolved_at`, plus plan execution-log entries under the canonical
  fixed-resolve rule (action `resolve`, no explicit non-fixed
  `detail.status`). Wontfix/false-positive dispositions never count.
  Timestamps parsed (`parse_review_timestamp`, naive = UTC), never
  lexicographically compared. No parseable scan boundary → zero
  counted, no recommendation, no message.
- `message`: "Live estimate reflects N fixes recorded since the scan
  at T; rescan recommended to verify they stay fixed." — honest
  about resolves already moving the estimate; the rescan verifies.
- `status --json`: `score_temporality` added to the one envelope
  (default `None` for the by-language form); single-state payload
  computes it over the path-scoped population with the loaded plan.
  Terminal status carries the message via the headline (once); the
  status query payload carries the block too.

No scoring-math changes. SKILL.md untouched (no agent-facing workflow
truth change — labels are additive display; version stays 38).

## Pins (fail-pre / pass-post)

`amussis/tests/narrative/test_temporal_surfaces.py` (12 tests):

- Reopened item serializes `temporal.provenance == "reopened"` with
  stamp/count; never-resolved item reads `never_resolved`; labels
  differ in the expected words.
- Legacy reopen (count > 0, no stamp) → provenance reopened, moment
  unknown (null).
- Compact + plan-queue rendering prints the temporal line.
- Temporality counts only fixed/auto_resolved + canonical log fixes
  after the scan (3), excludes wontfix/false-positive and pre-scan
  fixes; no-boundary case counts nothing and recommends nothing.
- `compute_narrative` and `_status_json_payload` both expose
  `score_temporality`; envelope default `None`; under a scan-path
  scope both agree on the scoped count.
- Scan-merge reopen and manual reopen stamp `last_reopened_at`.

Fail-pre verified: with the implementation stashed, the pin module
fails behaviorally (8 failed: missing `temporal` block on the
existing `serialize_item` surface, missing stamps, missing label);
pass-post green (12/12).

## Gates

- `make lint` — pass.
- `make typecheck` — pass (609 files).
- `make arch` — 3 contracts kept.
- `make ci-contracts` — pass.
- Scoped suites (next cmd/flow, narrative tree, state merge/batch)
  — 562 passed.
- Test integrity (`test_test_integrity.py`) — pass.
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/` —
  **11665 passed**, 20 skipped, **1 failed**: the pre-existing
  scorecard PIL failure only, on both the initial run and the
  post-review-fix re-run. No new failures.

## Review dispositions (post-acceptance)

- Status terminal duplication: the explicit `Score temporality:` line
  was dropped; the message appears once, appended to the headline
  (shared next+status surface).
- `plan queue` flooding: detached per-item Temporal lines removed.
  Reopened rows now carry a `[reopened ×N]` suffix tag on Summary;
  never-resolved rows stay untagged in the compact table. Full
  provenance remains in `next` detail/compact drill-in and JSON.
- Scope consistency: `status --json` now computes temporality over
  the same path-scoped population as `compute_narrative`
  (`scoped_issues`), pinned by a `scan_path`-scoped test asserting
  both values agree.
- Fail-pre evidence strengthened: pin imports of new symbols are
  deferred, so the stashed pre-fix run fails behaviorally
  (8 failed — missing `temporal` block, missing stamps, missing
  label) rather than at collection.

## Honest residuals

- Legacy (pre-stamp) scan/import reopens: provenance reads
  `reopened` from the count, but the moment stays unknown (`null`)
  until the next reopen stamps it. Deliberate — back-filling from
  `last_seen` would fabricate a date.
- `resolved_since_scan` counts recorded fixes only; fixes whose
  `resolved_at`/log evidence predates the stamp era or was pruned
  from the capped execution log are not claimed.
- Frozen plan-start display (queue_progress) is unchanged and still
  coexists with the live-estimate temporality message; the two
  describe different numbers (frozen baseline vs live estimate) and
  both now say so in place.
- `show` command was not given the new label (assignment scoped
  next/plan surfaces for N1); its existing `reopen_count >= 2`
  warning remains.
