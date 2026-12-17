---
name: amussis
description: >
  Multi-language codebase health scanner. Use when the user explicitly asks
  to run amussis, scan for technical debt, get a health score, or create
  a cleanup plan. Do NOT trigger for general code review, renaming, or
  fixing individual bugs.
---

<!-- amussis-begin -->
<!-- amussis-skill-version: 57 -->

# Amussis

## 1. Your Job

Maximise the **strict score** honestly. Follow the execution queue: the default path is **scan → execute mechanical findings → rescan**. Subjective reviews introduce more work when you request/import them; planning and optional triage stages shape work before execution when needed. Follow the output's **INSTRUCTIONS FOR AGENTS** — don't substitute your own analysis.

**Don't be lazy.** Do large refactors and small detailed fixes with equal energy. If it takes touching 20 files, touch 20 files. If it's a one-line change, make it. No task is too big or too small — fix things properly, not minimally.

## 2. The Workflow

Three phases, repeated as a cycle: scan + review, then plan start (with triage as needed), then execute — back to scan.

### Monorepos and multi-project directories

If the workspace contains multiple programs (e.g., frontend + backend in sibling folders), scan each coherent project separately — do not scan the parent directory. State belongs to the project root, not to `--path`; scanning a sibling from the wrong root mixes `.amussis/state.json` scope. Run from the project directory, or set `AMUSSIS_ROOT=<project>`:

```bash
AMUSSIS_ROOT=./frontend amussis --lang typescript scan --path ./frontend
AMUSSIS_ROOT=./backend amussis --lang python scan --path ./backend
```

Without `AMUSSIS_ROOT`, a scan target outside the active root is refused with "Scan target is outside the active project root" and offers `AMUSSIS_ROOT=…` as the remedy.

For one coherent multi-language project, merge every language into the single project state document and inspect per-language rows:

```bash
amussis scan --by-language --path .
amussis status --by-language
```

`--by-language` refuses `--lang` and `--state` (the view always covers the whole project state); a scan with no detected languages exits `3`. A plain single-language scan prints what other languages it left unscanned.

### Phase 1: Scan and review — understand the codebase

**Prerequisite — set the review anchor key first.** Before the first scan or review, the operator exports `AMUSSIS_REVIEW_ANCHOR_KEY` (32+ characters) in the environment the harness inherits, outside the scanned repository:

```bash
export AMUSSIS_REVIEW_ANCHOR_KEY="<your-secret-32-plus-chars>"   # operator env only, never the repo
```

Without the key, findings still import, but scores from that packet cannot verify via `--attested-external`. Recovery is either provisional (`--manual-override`, expires at scan `N+2`, the second scan after import; a `--scan-after-import` follow-up is `N+1` and survives) or durable but unverified (`--operator-attested --attest "<reason>"` — never certified/independent; see Import paths). Set the key before prepare and keep the same value at import time.

```bash
amussis scan --path .       # mechanical-first; every shipped plugin defaults to objective
amussis status              # scores, dimensions, queue
```

After scanning, **always run `amussis next`** — it tells you exactly what to do, in order. Don't interpret the scan output yourself or ask the user what to do. Just run `next` and follow its instructions.

Default shipped profiles are `objective`; they run the same mechanical detectors as `full` without synthesizing subjective-review placeholders, so `next` leads to real findings. Use `--profile full` to opt into review placeholders (it does not run a review), or request a review directly at any time:

```bash
amussis review --prepare --no-retrospective
# Above: blind packet (score anchors stripped), required for --attested-external.
# Plain `review --prepare` enables retrospective mode by default and is NOT blind;
# it cannot be used for --attested-external (use --no-retrospective to prepare again,
# or recover explicitly with --operator-attested).
# Review every investigation batch in the IMMUTABLE blind packet prepare prints —
# never query.json (a sanitized snapshot that later commands overwrite):
#   - copy the printed SHA-256 (and HMAC/path when printed) into issues.json
#   - write ALL findings to issues.json
amussis review --import issues.json --scan-after-import
```

### Phase 2: Plan — plan start and triage, then shape the queue

After reviews, plan creation (plan start) and any triage stages appear in the execution queue surfaced by `next`. Triage stages are optional tools; bulk `plan apply`, cluster commands, and plain `next` execution proceed without recording stages. `plan resolve` still enforces the triage-current gate when new review findings are untriaged.

**Bulk organization — use `plan apply`.** When clustering, deferring, and queueing many items at once, compose ONE payload and apply it; do not walk single-item commands one by one:

```bash
amussis plan schema > schema.json            # payload contract — build from this, don't guess
amussis plan apply payload.json --dry-run    # preview; writes no state or plan
amussis plan apply payload.json              # materialize atomically
```

Payload shape (`schema_version: 1`): `{"schema_version": 1, "actions": [...]}` where each action is `{"action": "cluster"|"defer"|"queue", "ids": [...], ...}`. `cluster` takes `cluster: "<name>"` (required) and optional `attestation`; `defer` takes optional `note` and stored `attestation` (more than 5 ids in one action needs `confirm: true` + `reason`); `queue` takes `position: "top"` (required). A payload that defers and clusters the same id is refused. Limits: 1 MiB, 1000 actions, 1000 ids per action, 10000 ids total. `plan schema [--output FILE]` prints the exact contract. Apply validates the whole payload before writing, then materializes in ONE state+plan transaction with one reconcile. Exit **2** = malformed payload (every violation named); exit **3** = well-formed but gate-refused (synthetic id, protected review item). Apply completes nothing: completion authority stays with `plan resolve` / `plan skip --permanent` / `plan reopen`. `defer` is temporary and does not resurface on its own — bring it back with `amussis plan unskip <pat>`.

**Interactive triage — optional stages.** Stages are **strategize → observe → reflect → organize → enrich → sense-check**, then `--complete` as the commit step. `next` shows the current step when triage stages are queued; `plan triage --show-requirements` prints every stage's gates, and `plan triage --stage-prompt <stage>` prints the full prompt (there is no automated stage runner; `plan apply` completes no triage stage):

```bash
amussis plan triage --show-requirements
amussis plan triage --stage-prompt strategize   # then record the JSON briefing
amussis plan triage --stage strategize --report '{"score_trend":"stable","debt_trend":"stable","executive_summary":"...","observe_guidance":"...","reflect_guidance":"...","organize_guidance":"...","sense_check_guidance":"...","focus_dimensions":[{"name":"<dimension>"}]}'
amussis plan triage --stage observe --report-file observe.txt
amussis plan triage --confirm observe --attestation "<statement naming a dimension>"
amussis plan triage --stage reflect --report-file reflect.txt
amussis plan triage --confirm reflect --attestation "<statement naming a dimension or cluster>"
amussis plan triage --stage organize --report-file organize.txt   # after clustering
amussis plan triage --confirm organize --attestation "<statement naming a cluster>"
amussis plan triage --stage enrich --report-file enrich.txt       # after cluster updates
amussis plan triage --confirm enrich --attestation "<statement naming a cluster>"
amussis plan triage --stage sense-check --report-file sense-check.txt
amussis plan triage --confirm sense-check --attestation "<statement naming a cluster>"
amussis plan triage --complete --strategy "same"   # or a required strategy summary
```

Stages must be recorded in order (strategize first; observe after strategize; reflect after observe; organize after observe+reflect; enrich after organize confirmed; sense-check after enrich confirmed). A default `--stage-prompt` gives a recording subagent the CLI; use an analysis-only prompt instead when the subagent must only return a report. Attestations are audit records, not machine-trusted proof: each `--confirm` and `--complete --attestation` needs a **non-empty** statement recorded verbatim, naming the right dimension/cluster where required; no keyword, phrase, or length gate applies. Genuine completion needs the real fix plus rescans. Completion strategy is required (non-empty summary or literal `same`). `--complete --attestation "<statement naming a cluster>"` can auto-confirm recorded organize/enrich/sense-check stages; enrich auto-confirm also requires no underspecified steps.

Observe entries need a recognized verdict (`genuine`/`false-positive`/`exaggerated`/`over-engineering`/`not-worth-it`), non-empty `verdict_reasoning`, `files_read`, and `recommendation`; confirmation must cite at least 10% of issue IDs or 5, whichever is smaller (at least 1 when issues exist). A `false-positive`/`exaggerated` observe verdict is pending only: re-verify at organize with explicit `amussis plan skip --false-positive <pat> --attest "…"` or cluster it as genuine work. Enrich detail must name an existing extension-bearing slashed path (e.g. `src/app.py`; extensionless paths, bare filenames, URLs, and empty detail do not count); every step needs `--issue-refs` and `--effort`, no skipped/wontfixed refs. Sense-check needs real file paths.

**Fast-track when the existing plan still holds.** When triage is active and a prior strategy/enriched cluster plan exists:

```bash
amussis plan triage --confirm-existing --note "..." --strategy "same" \
  --confirmed "I reviewed the new issues and the existing plan still holds."
```

**Then shape the queue. The plan shapes most of what `next` gives you** — `next` is the execution queue, not the full backlog — but judgment findings are executable-by-default and reach `next` even when never queued (unless skipped): a judgment detector (`needs_judgment` or tier >= 4, excluding `auto_queue` detectors) never needs queue membership to serve, and purely synthetic meta-items in `queue_order` (`workflow::`/`triage::`/`strategy::` gates) are planning steps, not execution ownership, so they never gate objective findings out. Queue-emptiness previews use the skipped-tolerant empty check (`live_planned_queue_empty`).

```bash
amussis plan                          # living plan details
amussis plan queue                    # compact execution queue view (default top 30)
amussis plan queue --top 0            # full execution queue
amussis plan reorder <pat> top        # reorder — what unblocks the most?
amussis plan cluster create <name>    # group related issues to batch-fix
amussis plan focus <cluster>          # scope to one cluster; members resolve in any order
amussis plan skip <pat>               # defer — hide from next
amussis plan unskip <pat>             # bring a deferred item back
```

### Phase 3: Execute — grind the queue to completion

Trust the plan and execute. Scanning mid-queue is safe — a plain `amussis scan` refreshes findings (issue IDs are position-free) while lifecycle effects stay deferred until the cycle boundary fires when the queue drains: no plan-start score is consumed and the phase does not advance. Provisional expiry is not deferred: it runs on every genuine scan, deferred or not, and malformed/zero stamps fail closed to expired. A queue-empty scan owns the transition: at the boundary its reconcile regenerates auto-clusters, injects workflow synthetic items, prunes stale queue entries, and flips protected triage artifacts, and the scan summary names each effect. Reconcile never completes work items: completion authority stays with `plan resolve` / `plan skip --permanent` / `plan reopen`. (`amussis scan --force-rescan --attest "…"` is the attested cycle reset; it is not a gate bypass.)

**Branch first.** Create a dedicated branch — never commit health work directly to main:

```bash
git checkout -b amussis/code-health    # or amussis/<focus-area>
amussis config set commit_pr 42        # link a PR for auto-updated descriptions
```

**The loop:**

```bash
# 1. Get the next item from the execution queue
amussis next

# 2. Fix the issue in code

# 3. Resolve it (next shows the exact command, including --note and attestation)
amussis plan resolve <pat> --note "what changed" --attest "Why the fix is complete."

# 4. When you have a logical batch, commit and record
git add <files> && git commit -m "amussis: fix deferred_import findings"
amussis plan commit-log record      # moves findings uncommitted → committed, updates PR

# 5. Push periodically
git push -u origin amussis/code-health

# 6. Repeat until the queue is empty, rerun scan/next, then certify
amussis check
```

Score may temporarily drop after fixes — cascade effects are normal, keep going. If `next` suggests an auto-fixer, run `amussis autofix <fixer> --dry-run` to preview, then apply.

`plan resolve` exits **3** when a gate refuses (triage not current, no scan this cycle, cluster guard, protected review item) and **2** when the invocation is wrong (missing `--note`/attestation, unknown pattern); only **0** means the item resolved. Clear a triage gate by finishing the queued stages, fast-tracking with `--confirm-existing` above, or bypassing this resolve with `--force-resolve --note "<reason>" --confirm`. A typed verdict — `amussis plan resolve <pat> --verdict fixed|false_positive --verdict-reason strict-is-corroborated --note "..." --attest "..."` (`strict_is_corroborated` accepted) — requires that exact reason token; strict credit still waits for a covering scan to corroborate the change.

**Working a cluster out of queue order:** if the item `next` surfaces is not the cluster you are working, the resolve guard refuses with exit 3 ("Queue order violation"). `amussis plan focus <cluster>` scopes work to one cluster — its members resolve in any order while focus is set (clear with `amussis plan focus --clear`); everything else stays guarded. `amussis plan reorder <cluster-or-item> top` moves it to the front of the persisted queue order when the priority itself was wrong. Everywhere, the explicit triage bypass spelling is `amussis plan resolve <pat> --force-resolve --note "<reason>" --confirm` (`--confirm` records your non-empty note as the attestation audit record; no length or keyword rule applies; there is no `--attest`-only bypass).

**Stop only when certified:** when the queue is clear, go back to Phase 1. Stop only when `amussis next` reports no matching items and `amussis check` exits `0`. `amussis check` recomputes evidence (stored scores are never authority) and lists blockers on exit `3`; `amussis status --json` exposes the same `certification` and `strict_target` fields (`met`, `certified`, `policy`, `blockers`) as data. The default `certified` policy requires complete mechanical and subjective evidence with verified provenance (`verified_blind_packet` or `trusted_internal`; `operator_attested_unverified` and `self_declared` are never certified review evidence). The `certified` policy also requires a drained work queue: open items block it with `queue_not_drained`. `amussis check --policy mechanical-only` gates mechanical evidence only, does not require a drained queue, and is labeled mechanical-only, never certified. Report genuine blockers instead of working around them.

## 3. Reference

### Key concepts

- **Tiers**: T1 auto-fix → T2 quick manual → T3 judgment call → T4 major refactor. A dimension's tier in `status`/`plan` is the maximum detector tier among its findings, not a per-issue tier.
- **Auto-clusters**: related findings are auto-grouped in `next`. Drill in with `next --cluster <name>`.
- **Zones**: production/script (scored), test/config/generated/vendor (not scored). Fix with `zone set` (scoped to current project); legacy global entries need `zone adopt` or `zone clear --global`. `script` is scored but finding-removing (skips coupling/single_use/orphaned/facade), so `zone set <f> script` requires `--attest` like excluded zones.
- **Wontfix cost**: widens the lenient↔strict gap. Challenge past decisions when the gap grows.

### Scoring

Scores blend two pools whose weights adapt to what has actually been reviewed; `amussis status` prints the live split under **Score recipe**:

- **Mechanical pool**: auto-detected issues — duplication, dead code, smells, unused imports, security, and self-admitted debt markers (TODO/FIXME/HACK/XXX in comments). Fixed by changing code and rescanning.
- **Test health is static**: coverage maps test files to production files by imports and naming; the scan never runs tests. Sub-path scans may use project-root test directories and `test_roots` globs outside the path; the reported external-test count is discovery, not proof of mapping.
- **Subjective pool**: design quality review — naming, error handling, abstractions, clarity. Unassessed dimensions carry zero weight until reviewed; partial reviews scale the subjective share and renormalize the remainder to mechanical. No subjective assessment yet prints `Score recipe (objective-only): overall = 100% mechanical`; a full review applies the configured `25% mechanical + 75% subjective` budget.
- **Strict score** is the north star: accepted debt (`wontfix` or suppression) stays charged, and self-reported resolutions require scan corroboration before they improve strict. No automatic target-match reset exists — a fresh assessment replaces the stored one and is scored as written.
- **Score types**: overall (lenient), strict (wontfix/suppression and unsupported resolutions count), objective (mechanical only), verified (same confirmation rules as strict after full recompute; cached channels can differ). A `fixed`, `false_positive`, or merge-unverified `auto_resolved` does not improve strict or verified until the scan establishes it.

### Reviews

The review flow is deterministic; the reviewing agent is yours to choose:

- **Prepare**: `amussis review --prepare` writes an immutable blind packet (score anchors stripped, allowlisted) under `.amussis/review_packets/` and a sanitized `query.json` snapshot. Only the printed blind packet is reviewer input — `query.json` is mutable and later `status`/`next`/import commands can overwrite it. Plain `--prepare` enables retrospective mode by default and is **not blind**: `--attested-external` refuses it, so use `--prepare --no-retrospective` for attested-external review. Batches sharing evidence collectors are consolidated into one family batch; evaluate every entry in its `dimensions`. Read each dimension's `evidence_by_dimension[dimension]` list and `evidence_truncated_by_dimension[dimension]` disclosure (legacy single-dimension batches keep `evidence_files`/`evidence_files_truncated`). Report files actually read per dimension under `dimension_coverage`. Copy the printed blind-packet SHA-256 (and HMAC/path when printed) into `issues.json`.
- **Import**: `amussis review --import issues.json` adds findings; `--scan-after-import` refreshes scores immediately. Import is fail-closed on invalid findings unless `--allow-partial` is passed. `--validate-import issues.json` renders the outcome without mutating state.
- **Trusted scores**: a bare `--import` imports issues only. `--manual-override --attest "..."` applies provisional scores that expire at the second scan after import (`scan_count + 2`: a `--scan-after-import` follow-up is `N+1` and survives; scan `N+2` expires them whether or not a follow-up ran). `--attested-external --attest "..."` applies durable **verified** scores from a blind `--no-retrospective` packet with valid contract, `packet_sha256`, `packet_hmac`, and matching `AMUSSIS_REVIEW_ANCHOR_KEY`. `--operator-attested --attest "..."` is explicit unverified durable recovery (never certified/independent; conflicts with `--manual-override`, `--attested-external`, and `--allow-partial`). All `--attest` flags are presence-only audit statements: any non-empty text passes and is recorded verbatim, with no magic phrase or length check — write a real reason anyway. `--resolve-missing` also requires `--attest`; its text is recorded on each confirmed finding as unverified `operator_resolve_missing` provenance. Provenance labels: `verified_blind_packet`, `trusted_internal`, `operator_attested_unverified`, `self_declared`, `none`.
- **Coverage**: `amussis review --coverage` (or `--format json`) inspects self-reported coverage: per dimension expected files, files read, overlap percentage, whether a real assessment exists, and last import. Coverage is a self-reported hint, never evidence of reading, understanding, or assessment trust. Its sole consumer beyond the display is the quarantine auto-resolve heuristic: a full-sweep import whose per-dimension coverage meets the gate may stamp an omitted finding fixed instead of quarantined — still self-reported, never proof. That coverage-gated path is separate from `--resolve-missing` and keeps automatic unverified `agent_import` provenance counted as `auto_resolved`.
- **Subagent parallelism limit:** Do not launch every review batch at once. Run subagents in small waves, usually **3-5 concurrent agents**, and wait for a wave to finish before starting the next. If agents return empty, partial, or rate-limit-shaped results, reduce the wave size and retry only failed batches. Launching 20+ subagents at once can exhaust API quota and produce no usable review output.
- Import first, fix after. Even moderate scores (60-80) dramatically improve overall health. Stale dimensions auto-surface in `next` — just follow the queue.

**Integrity rules:** Score from evidence only — no prior chat context, score history, or target-threshold anchoring. When evidence is mixed, score lower and explain uncertainty. Assess every requested dimension; never drop one.

#### Review output format

Return machine-readable JSON for review imports:

```json
{
  "reviewed_packet": {
    "packet_sha256": "<sha256 printed by prepare for the blind packet>"
  },
  "provenance": {
    "kind": "blind_review_batch_import",
    "blind": true,
    "runner": "external",
    "packet_sha256": "<same sha256 as above>",
    "packet_hmac": "<hmac printed by prepare when the anchor key was set>",
    "packet_path": "<blind packet path printed by prepare>"
  },
  "assessments": {
    "<dimension_from_query>": 0
  },
  "dimension_coverage": {
    "<dimension_from_query>": {
      "files_read": ["relative/path/to/file.py"]
    }
  },
  "runner_usage": {
    "<batch name>": {
      "model": "your-model",
      "tokens_in": 12000,
      "tokens_out": 800,
      "wall_seconds": 42.5
    }
  },
  "findings": [
    {
      "dimension": "<dimension_from_query>",
      "identifier": "short_id",
      "summary": "one-line defect summary",
      "related_files": ["relative/path/to/file.py"],
      "evidence": ["specific code observation"],
      "suggestion": "concrete fix recommendation",
      "confidence": "high|medium|low"
    }
  ]
}
```

`provenance` is required for trusted score imports (`--attested-external`; `runner` is self-reported metadata — any lowercase harness token passes, and trust comes from the blind packet's hash/HMAC plus its blind, non-retrospective provenance; `--attest` is a presence-only audit note, never a trust source). For attested trust the hard requirements are a valid `packet_sha256`, a verifiable `packet_hmac` with the same `AMUSSIS_REVIEW_ANCHOR_KEY` at import time, and a retained blind packet prepared with `--no-retrospective` whose retrospective contract is present and false; missing/invalid contract or HMAC fails closed. `packet_path` is recommended (copy the block prepare prints verbatim) but omitted `packet_path` falls back to retained blind packets matched by SHA. Omit `provenance` only for an issues-only import.

`findings` MUST match `query.system_prompt` exactly (including `related_files`, `evidence`, `suggestion`). Use `"findings": []` when no defects found. Import is fail-closed: invalid findings abort unless `--allow-partial` is passed. Assessment scores are applied only by the trusted import modes.

- **List-type rule:** `evidence` and `related_files` must each be a non-empty list of strings (a bare string normalizes with a recorded warning, but write lists). Caps: at most 100 entries per list, each `evidence` entry at most 4000 chars (summaries 2000, suggestions 4000, identifiers 256). Write `evidence` as `["specific code observation, file:line"]`.
- **Score keys are canonical:** use `assessments`; legacy `scores` normalizes with a warning, other spellings refuse loudly, and carrying both spellings refuses.
- **Identifier is identity:** a finding's `identifier` is its durable identity within its dimension; re-importing the same identifier updates/reopens the same issue, a different identifier is new even with the same summary. Keep identifiers stable and never reuse one for different defects; cross-dimension reuse warns.
- **Entry kind:** set `"kind": "positive"` (or `"observation"`) to record a praise note; it is skipped at build time. There is no summary-prefix heuristic.
- **Packet extras:** the packet prompt asks for `dimension_judgment` (per assessed dimension: any one of `dimension_character`, `score_rationale`, or `strengths`) and `context_updates` (per dimension: `{header, description, positive?, settled?}`); it may also carry an optional `issues_preventing_higher_score` note in `dimension_notes` when a genuine residual issue caps a dimension's score. In trusted/attested import modes (`--attested-external`, `--operator-attested`, trusted-internal), a non-empty `dimension_judgment` is **required at import** for every assessed dimension; `--manual-override` keeps its waiver. No score band forces a finding, feedback evidence, or the higher-score note: a high score with no findings needs no note. `context_updates` stays optional.
- **Unreported findings quarantine:** when a covered dimension re-import stops reporting a finding, the finding is **quarantined** (held, not fixed, no score credit) instead of stamped fixed. Confirming disappearance needs either the explicit operator bypass `--resolve-missing --attest "..."` or a full-sweep import whose per-dimension coverage — self-reported by the reviewer payload and only a heuristic hint, never proof of reading — meets the gate; without either it stays quarantined. `--resolve-missing` requires a non-empty `--attest` (a missing or empty attestation is a usage refusal before any state mutation), stamps covered-dimension findings fixed regardless of sweep or coverage, records unverified `operator_resolve_missing` provenance (attestation text, timestamp, `scan_verified: false`), and writes a note that the operator confirmed the omission via `--resolve-missing` — never that a scan proved it fixed. It is counted as `operator_resolved`, never `auto_resolved` or `agent_import`; the coverage-gated full-sweep path stays distinct and unverified (`agent_import`, counted `auto_resolved`). Re-reporting reopens it, and the import outcome lists quarantined ids.
- `reviewed_packet`, `dimension_coverage`, `runner_usage`, `dimension_judgment`, and `context_updates` are optional top-level keys. A packet prepared before evidence lists existed must be re-prepared.

- `reviewed_packet.packet_sha256`: binding to the exact immutable blind packet under `.amussis/review_packets/`; the importer joins expected evidence from the one packet whose bytes hash to that value — never from `query.json`, which other commands rewrite. A superseded packet still joins its own evidence. Absent value leaves coverage expectation unknown; malformed, conflicting, or unmatched values record unknown expected evidence with a warning, and `--validate-import` refuses them (exit 2). Trusted provenance's `provenance.packet_sha256` is reused the same way. Without HMAC, the join is self-report, not packet authenticity (the directory is inside the scanned tree and can be planted).
- `provenance.packet_hmac` (also `reviewed_packet.packet_hmac`): with `AMUSSIS_REVIEW_ANCHOR_KEY` (32+ chars, operator env) set at prepare, prepare prints an HMAC alongside SHA-256; the importer recomputes it over exact retained packet bytes with the key (never an `.hmac` sidecar) and joins only when it verifies. A mismatching HMAC, or any supplied HMAC while the key is unset, degrades to unknown with a warning. The HMAC binds evidence only — not proof of reading and no score authority.
- `dimension_coverage`: per scored dimension, `files_read` lists project-relative posix paths actually read. Paths validate fail-closed (absolute, `..`, escaping paths refuse); valid paths canonicalize to resolved file identity. With `--allow-partial`, only invalid entries drop with warnings.
- `runner_usage`: optional metadata keyed by printed batch name; known fields (`model`, `tokens_in`, `tokens_out`, `wall_seconds`) are type-checked, unknown fields dropped, display-only.
- Evidence manifest: mapped batches carry `evidence_collector`, `evidence_files_truncated` when entries dropped, and `evidence_collector_error` only on collection failure. Custom/unmapped dimensions have no evidence keys. The full-sweep batch declares `evidence_scope: "all_scoped_files"` and `scoped_file_count`. Absence of imports is honest empty output, not an error.
- Import annotates near-identical same-file findings filed under different dimensions with `cross_dimension_flags` in `detail` and a `Warning:` line; both import unchanged, scoring treats them independently, and only explicit `review --merge` decides duplicates (it never merges across dimensions).

#### Import paths

- Issues only (default): `amussis review --import issues.json` — findings enter state; no subjective scores move.
- Provisional scores: `amussis review --import issues.json --manual-override --attest "<reason>"` — provisional until the **second** scan after import (`scan_count + 2`: a `--scan-after-import` follow-up is `N+1` and survives; scan `N+2` expires them whether or not a follow-up ran). Any non-empty attest string passes and is recorded; write a real reason.
- Attested external: `amussis review --import issues.json --attested-external --attest "<reason>"` — durable verified scores; requires a blind packet prepared with `--no-retrospective` and valid contract/HMAC provenance (see above). Provenance label: `verified_blind_packet`.
- Operator-attested recovery: `amussis review --import issues.json --operator-attested --attest "<reason>"` — durable but **unverified** scores on the operator's vouching alone, for a blind review whose provenance cannot verify (for example prepared without `AMUSSIS_REVIEW_ANCHOR_KEY`). It is never provisional, never certified or independent evidence, records `operator_attested_unverified` and the unverified reason, and conflicts with `--manual-override`, `--attested-external`, and `--allow-partial` (partial import is a usage error). Prefer anchored `--attested-external` whenever the packet was prepared with the key.

#### Reviewer agent prompt

Create a dedicated, context-isolated reviewer agent per batch. Use this system prompt:

```
You are a code quality reviewer. You will be given a codebase path, a set of
dimensions to score, and what each dimension means. Read the code, score each
dimension 0-100 from evidence only, and return JSON in the required format.
Do not anchor to target thresholds. When evidence is mixed, score lower and
explain uncertainty.
```

The orchestrating harness — not the isolated reviewer model — should copy the blind-packet SHA-256 printed by prepare into the final `issues.json`. A reviewer that cannot see that value should leave `reviewed_packet` absent rather than inventing one; expected coverage then remains honestly unknown.

### Plan commands

```bash
amussis plan reorder <cluster> top       # move all cluster members at once
amussis plan reorder <a> <b> top         # mix clusters + findings in one reorder
amussis plan reorder <pat> before -t X   # position relative to another item/cluster
amussis plan cluster reorder a,b top     # reorder multiple clusters as one block
amussis plan resolve <pat> --note "removed unused import" --attest "Removed the unused import."  # mark complete
amussis plan resolve <pat> --verdict false_positive --verdict-reason strict-is-corroborated --note "not a finding" --attest "Read the call sites."  # typed verdict; strict credit waits for a covering scan
amussis plan reopen <pat>                # reopen
amussis plan schema [--output FILE]      # print the plan apply payload contract as JSON
amussis plan apply payload.json [--dry-run]  # bulk-organize from a payload (one transaction)
amussis backlog                          # broader non-execution backlog
```

### Commit tracking

```bash
amussis plan commit-log                      # see uncommitted + committed status
amussis plan commit-log record               # record HEAD commit, update PR description
amussis plan commit-log record --note "why"  # with rationale
amussis plan commit-log record --only "smells::*"  # record specific findings only
amussis plan commit-log history              # show commit records
amussis plan commit-log pr                   # preview PR body markdown
amussis config set commit_tracking_enabled false  # disable guidance
```

After resolving findings as `fixed`, the tool shows uncommitted work, committed history, and a suggested commit message. After committing externally, run `record` to move findings from uncommitted to committed and auto-update the linked PR description.

### Quick reference

```bash
amussis check                                  # certification gate (exit 0 pass, 3 unmet with blockers)
amussis check --json                           # machine-readable certification verdict
amussis check --policy mechanical-only         # mechanical-only gate (labeled mechanical-only, not certified)
amussis next --count 5                         # top 5 execution items
amussis next --cluster <name>                  # drill into a cluster
amussis backlog --count 5                      # top 5 backlog items outside execution
amussis show <pattern>                         # filter by file/detector/ID
amussis show '*' --status open --no-budget     # all open findings (bypasses the noise budget)
amussis export --format sarif --output findings.sarif # SARIF 2.1.0 for code-scanning integrations
amussis plan skip --permanent "<id>" --note "reason" --attest "..." # accept debt
amussis exclude <path> --attest "Reviewed <path>; excluding it because <reason>"  # exclude a directory
amussis config show                            # show all config including excludes
amussis config set certification_policy certified --attest "Why this certification standard." # operator-scoped policy (default certified)
amussis config set test_roots 'apps/*/__tests__/**' # extra test-zone globs; coverage is static and never runs tests
amussis scan --path . --reset-subjective       # reset resettable subjective assessments to unmeasured; reset_on_scan:false survive
```

Document `--output` flags (`plan`, `export`, `next`, `backlog`, `show`) refuse an existing file with exit `2` and leave it untouched — choose a new filename or move the existing file aside; there is no `--force`.

## 4. Fix Tool Issues Upstream

When amussis itself appears wrong or inconsistent — a bug, a bad detection, a crash, confusing output — **fix it and open a PR**. If you can't confidently fix it, file an issue instead.

### Fix and PR (preferred)

Clone the tool repo to a temp directory, make the fix there, and verify it works against the project you're scanning before pushing.

```bash
git clone https://github.com/limbonggg/Amussis.git /tmp/amussis-fix
cd /tmp/amussis-fix
git checkout -b fix/<short-description>
```

Make your changes, then run the test suite and verify the fix against the original project:

```bash
python -m pytest amussis/tests/ -q   # from the checkout root (/tmp/amussis-fix) — tests ship only in a checkout, not the wheel
python -m amussis scan --path <project-root>   # the project you were scanning
```

Once it looks good, push and open a PR:

```bash
git add <files> && git commit -m "fix: <what and why>"
git push -u origin fix/<short-description>
gh pr create --title "fix: <short description>" --body "$(cat <<'EOF'
## Problem
<what went wrong — include the command and output>

## Fix
<what you changed and why>
EOF
)"
```

Clean up after: `rm -rf /tmp/amussis-fix`

### File an issue (fallback)

If the fix is unclear or the change needs discussion, open an issue at `https://github.com/limbonggg/Amussis/issues` with a minimal repro: command, path, expected output, actual output.

## Prerequisite

Amussis installs from source; there is no package index release. Requires Python 3.11+. The repository is public, so no Git authentication is needed. Pin a full commit SHA in CI or other untrusted environments.

`command -v amussis >/dev/null 2>&1 && echo "amussis: installed" || echo "NOT INSTALLED — run: uvx --from \"amussis[full] @ git+https://github.com/limbonggg/Amussis.git\" amussis"`

The `[full]` extra matters: without it the binary lacks the optional tree-sitter/Pillow/bandit detectors and runs degraded. If `uvx` is not available: `pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"` — then run `amussis` directly.

<!-- amussis-end -->
