---
name: amussis
description: >
  Codebase health scanner. Use when the user says "run amussis", "amussis next",
  "scan for technical debt", "scan for dead code", "get a health score", or
  asks for a codebase health audit, strict score, or cleanup plan — even if they
  do not name amussis. Not for general code review, renaming, or fixing
  individual bugs outside an amussis workflow.
license: MIT
compatibility: Requires Python 3.11+ and the amussis CLI (the [full] extra is recommended).
---

<!-- amussis-begin -->
<!-- amussis-skill-version: 10 -->

# Amussis

## Prerequisite

Requires Python 3.11+. Install once (Linux/macOS; installs the `[full]` extra by default, bootstraps `uv` into `~/.local/bin` if missing, and never uses sudo):

```bash
curl --proto '=https' --tlsv1.2 -fsSL https://raw.githubusercontent.com/limbonggg/Amussis/main/install.sh | sh
```

Verify with:

`command -v amussis >/dev/null 2>&1 && echo "amussis: installed" || echo "NOT INSTALLED — run the install command above"`

The `[full]` extra matters: without it the binary lacks the optional tree-sitter/Pillow/bandit detectors and runs degraded. The installer pulls from the repository; for a reproducible install pass `--ref <tag-or-commit>` after `sh -s --`, or run a one-off without installing: `uvx --from "amussis[full] @ git+https://github.com/limbonggg/Amussis.git" amussis`. On Windows use WSL, or install uv with PowerShell and run `uv tool install`.

## 1. Your Job

Maximise the **strict score** honestly. Follow the execution queue: the default path is **scan → execute mechanical findings → rescan**. Subjective reviews introduce more work when you request/import them; planning and optional triage stages shape work before execution when needed. Follow the output's **INSTRUCTIONS FOR AGENTS** — don't substitute your own analysis.

**Don't be lazy.** Do large refactors and small detailed fixes with equal energy. If it takes touching 20 files, touch 20 files. If it's a one-line change, make it. No task is too big or too small — fix things properly, not minimally.

## 2. The Workflow

Three phases, repeated as a cycle: scan + review, then plan start (with triage as needed), then execute — back to scan.

### Monorepos and multi-project directories

If the workspace contains multiple programs (e.g., frontend + backend in sibling folders), scan each one separately — do not scan the parent directory:

```bash
amussis --lang typescript scan --path ./frontend
amussis --lang python scan --path ./backend
```

Each `--path` target should be a single coherent project. Scanning a parent that contains multiple programs mixes state and path context, producing unreliable results. If you run commands from a monorepo root instead, set `AMUSSIS_ROOT=<project>` so Amussis resolves the project root (and its `.amussis/` state) there — without it, commands refuse with "Scan target is outside the active project root" and offer `AMUSSIS_ROOT=…` as the remedy.

### Phase 1: Scan and review — understand the codebase

**Prerequisite — initialize the review anchor key first.** Before the first review, initialize the operator-scoped key file outside the scanned repository (mode `0600`), or export `AMUSSIS_REVIEW_ANCHOR_KEY` (32+ characters) in your operator environment:

```bash
amussis review --init-key                                        # creates <operator_config_dir>/review_anchor.key (0600)
# or override per shell:
export AMUSSIS_REVIEW_ANCHOR_KEY="<your-secret-32-plus-chars>"   # operator env only, never the repo
```

Without it, `review --prepare` prints an unauthenticated packet and its assessment scores can never be verified as trusted (--attested-external) scores. Recovery then is either provisional (`--manual-override`, expires on the second scan after import) or durable but operator-gated (`--operator-attested --attest "Manual review completed before anchor key setup."` — see Import paths below). Set the key before the first prepare and keep the same value at import time.

```bash
amussis scan --path .       # mechanical-first; no subjective-review placeholders
amussis status              # check scores — are we at target?
```

After scanning, **always run `amussis next`** — it tells you exactly what to do, in order. Don't interpret the scan output yourself or ask the user what to do. Just run `next` and follow its instructions.

Default shipped scan profiles are `objective`: they run the same mechanical detectors as `full` but do not synthesize subjective-review placeholders. `next` therefore leads to real findings. Use `--profile full` to opt into review placeholders, or request a subjective review directly at any time:
```bash
amussis review --prepare                # writes a blind packet (score anchors stripped)
# review every investigation batch in the blind packet it prints — never query.json,
# which carries the score anchors the blind packet removes (run batches in small groups — see the concurrency limit below),
# copying the printed blind-packet SHA-256 into reviewed_packet.packet_sha256,
# write ALL findings to issues.json, then:
amussis review --import issues.json --scan-after-import
```

### Phase 2: Plan — plan start and triage, then shape the queue

After reviews, plan creation (plan start) and any triage stages appear in the execution queue surfaced by `next`. The triage stages below are optional intermediate tools — invoke only the ones you need; bulk `plan apply`, cluster commands, and plain `next` execution all proceed without recording stages.

**Bulk organization — use `plan apply`.** When you are clustering, deferring, and queueing many items at once as an agent, compose ONE payload and apply it; do not walk the single-item commands one by one:

```bash
amussis plan schema > schema.json            # the payload contract — build from this, don't guess
amussis plan apply payload.json --dry-run    # preview; writes no state or plan
amussis plan apply payload.json              # materialize atomically
```

Payload shape (`schema_version: 1`): `{"schema_version": 1, "actions": [...]}` where each action is `{"action": "cluster"|"defer"|"queue", "ids": [...], ...}` — `cluster` also takes `cluster: "<name>"` (required) and optional `attestation`; `defer` takes optional `note`, and a stored `attestation`; deferring more than 5 ids in one action needs `confirm: true` + `reason` (the interactive bulk-skip threshold), and a payload that defers and clusters the same id is refused — pick one disposition; `queue` takes `position: "top"` (required). Payloads are capped (1 MiB, 1000 actions, 1000 ids per action, 10000 ids total); `amussis plan schema [--output FILE]` prints the exact contract (`schema_version`, `actions`, `payload`, `action_fields`, `limits`, `known_ids`, `dry_run`, `refusals`, `exit_codes`) — copy its shape. Apply validates the whole payload before writing anything, then materializes inside ONE state+plan transaction (both save or neither) with one reconcile. Exit **2** = malformed payload (bad `schema_version`, unknown action/id, missing field — every violation is named; fix the input and retry). Exit **3** = well-formed but refused (synthetic id, protected review item — clear the named gate). Apply completes nothing: the reconcile it runs may regenerate auto-clusters, inject workflow synthetic items, prune stale queue entries, and flip protected triage artifacts, but completion authority stays with `plan resolve` / `plan skip --permanent` / `plan reopen`, and `defer` is a temporary skip that does not resurface on its own — bring it back explicitly with `amussis plan unskip <pat>`.

**Interactive triage — optional stages.** The triage stages (**strategize → observe → reflect → organize → enrich → sense-check**, then `--complete` as the commit step) are intermediate tools you may invoke as needed for human-paced triage; they are not a mandatory ceremony on every cycle. `next` shows the current step when triage stages are queued; `--show-requirements` prints every stage's gates:

```bash
amussis next                                        # shows the next execution workflow step
amussis plan triage --show-requirements             # per-stage validation gates

# Optional: record a stage only when you invoke it. A stage you invoke must
# satisfy its prerequisites (strategize first; observe after strategize;
# reflect after observe; organize after observe+reflect; enrich after
# organize is confirmed; sense-check after enrich is confirmed). Strategize
# records the JSON briefing (every string field non-empty; focus_dimensions
# names 1+ scored dimensions); recording it does not fabricate a confirmation.
# The five later stages each need --confirm with a non-empty attestation
# naming a dimension/cluster (see below). Run
# `amussis plan triage --stage-prompt <stage>` first and follow its template.
amussis plan triage --stage-prompt strategize   # JSON briefing contract (every string field non-empty; focus_dimensions 1+ entries naming scored dimensions)
# For a reviewer that must NOT record: hand it an analysis-only prompt (output-only mode: the reviewer returns a report, you record + confirm it yourself) instead of the default --stage-prompt, which gives the reviewer the CLI to record its own stage.
amussis plan triage --stage strategize --report '{"score_trend":"stable","debt_trend":"stable","executive_summary":"<big-picture analysis>","observe_guidance":"<guidance>","reflect_guidance":"<guidance>","organize_guidance":"<guidance>","sense_check_guidance":"<guidance>","focus_dimensions":[{"name":"<dimension>"}]}'
amussis plan triage --stage-prompt observe      # REQUIRED block per issue: - hash: <full issue ID> / verdict: / verdict_reasoning: / files_read: / recommendation:
amussis plan triage --stage observe --report-file observe.txt   # cite at least 10% of issue IDs or 5, whichever is smaller, in that block
amussis plan triage --confirm observe --attestation "<statement naming a dimension>"
amussis plan triage --stage-prompt reflect      # REQUIRED `## Coverage Ledger` — every open review issue exactly once: - <issue-id> -> cluster "<name>" or -> skip "<reason>"
amussis plan triage --stage reflect --report-file reflect.txt
amussis plan triage --confirm reflect --attestation "<statement naming a dimension or cluster>"
amussis plan triage --stage-prompt organize     # blueprint contract: what to create, skip, promote and depend on
amussis plan triage --stage organize --report-file organize.txt   # after clustering (commands below): name the clusters created
amussis plan triage --confirm organize --attestation "<statement naming a cluster>"
amussis plan triage --stage-prompt enrich       # every step needs --detail, --issue-refs and --effort via `plan cluster update --add-step/--update-step`
amussis plan triage --stage enrich --report-file enrich.txt      # after enriching every step; a mutating cluster update since organize is required
amussis plan triage --confirm enrich --attestation "<statement naming a cluster>"
amussis plan triage --stage-prompt sense-check  # REQUIRED `## Decision Ledger` — one `- <target> -> keep|tighten|skip` line per live queue target, plus real file paths
amussis plan triage --stage sense-check --report-file sense-check.txt   # enrich must already be confirmed
amussis plan triage --confirm sense-check --attestation "<statement naming a cluster>"
amussis plan triage --complete --strategy "same"   # or a required strategy summary describing order, clusters and verification
```

Attestations are an audit record, not machine-trusted proof: each `--confirm` (and `--complete --attestation`) requires a non-empty statement, recorded verbatim. For the optional triage stages, validation checks that the statement names the right thing (observe: a dimension; reflect: a dimension or cluster; organize/enrich/sense-check: a cluster), never that the prose is true; these triage doors do not impose a length quota. Operator attestations and notes on shared doors elsewhere must be at least 10 characters, not an unedited placeholder (`...`, `<reason>`, `<why>`, `TBD`, etc.) and not repeated padding tokens; no magic phrase is required. Genuine completion still requires the real fix plus a rescan — attestation text alone verifies nothing and completes nothing. The completion strategy is **required** — a non-empty summary or the literal `same`. `--complete --attestation "<statement naming a cluster>"` can auto-confirm organize/enrich/sense-check if you recorded those stages but skipped their `--confirm` steps (enrich auto-confirm additionally requires no underspecified steps). `--stage-prompt <stage>` prints the full prompt for a stage — follow its template; there is no length gate on reports (see below).

Stage reports are simply required (non-empty where a report is taken); there is no character-count gate. Observe entries that lack a recognized verdict (`genuine`/`false-positive`/`exaggerated`/`over-engineering`/`not-worth-it`), non-empty `verdict_reasoning`, non-empty `files_read`, or non-empty `recommendation` are refused at record time, and observe confirmation requires citing at least 10% of issue IDs or 5, whichever is smaller (at least 1 when issues exist). Enrich detail is refused when it **names no file path** (a slashed path to an extension-bearing file such as `src/app.py`; extensionless paths, bare filenames, and URLs do not count, and empty detail never counts); every path in a detail must exist on disk, every step needs `--issue-refs` and `--effort`, and no step may reference a skipped/wontfixed issue. `--report-file FILE` reads a long report from a file (`--report` takes precedence).

A `false-positive`/`exaggerated` observe verdict is pending only (`triage_observe_auto`): it does not complete the issue, flip its state to `false_positive`, or satisfy triage coverage. Re-verify each at organize with an explicit operator skip — `amussis plan skip --false-positive <pat> --attest "Observed false positive after rechecking parser behavior."` (or `--permanent` where appropriate) — or cluster it, which re-queues it as genuine work (clustering is the re-verification).

Triage, when invoked, is a manual staged workflow: `--stage-prompt <stage>` prints the full prompt for that stage, and the stage commands above record and confirm what you produced. There is no automated stage runner — `plan apply` above is not one: it materializes bulk organization only and completes no triage stage, which is exactly why the stages remain optional tools rather than a gate on planning or execution.

Then shape the queue. **The plan shapes most of what `next` gives you** — `next` is the execution queue, not the full backlog — but judgment findings are executable-by-default and reach `next` even when never queued (unless skipped): a judgment detector (`needs_judgment` or tier >= 4, excluding `auto_queue` detectors, for which queue membership is the execution signal) never needs queue membership to serve, and purely synthetic meta-items in `queue_order` (`workflow::`/`triage::`/`subjective::`/`strategy::` gates that are not themselves objective findings) are planning steps, not execution ownership, so they never gate objective findings out. (If a synthetic-prefixed ID is itself queued as an objective finding, the queued-objective branch applies instead: eligible objectives are the queued ones plus judgment findings.) Queue-emptiness previews use the skipped-tolerant empty check (`live_planned_queue_empty`): a queue holding only skipped work reads as empty there, matching execution eligibility, so previews stay consistent with execution and don't re-deadlock on a skipped-only queue. Don't skip this step.

```bash
amussis plan                          # see the living plan details
amussis plan queue                    # compact execution queue view
amussis plan reorder <pat> top        # reorder — what unblocks the most?
amussis plan cluster create <name>    # group related issues to batch-fix
amussis plan focus <cluster>          # scope to one cluster; its members resolve in any order
amussis plan skip <pat>              # defer — hide from next
amussis plan apply payload.json      # bulk-organize (cluster/defer/queue) in one transaction — see Phase 2 above
```

### Phase 3: Execute — grind the queue to completion

Trust the plan and execute. Scanning mid-queue is safe — a plain `amussis scan` refreshes findings (issue IDs are position-free) while lifecycle effects stay deferred until the cycle boundary fires when the queue drains: no plan-start score is consumed and the phase does not advance. Provisional expiry is not a deferred lifecycle effect: it runs on every genuine scan, deferred or not, and malformed stamps fail closed to expired. A queue-empty scan owns the transition: at the boundary its reconcile regenerates auto-clusters and injects workflow synthetic items (both boundary-only), prunes stale queue entries, and flips protected triage artifacts (prunes and flips run on every `reconcile_plan` pass), and the scan summary names each effect that occurred (`Plan: reconcile — …`). Reconcile never completes work items: completion authority stays with `plan resolve` / `plan skip --permanent` / `plan reopen`. (The attested cycle reset still exists — `amussis scan --force-rescan --attest "…"` ends the current cycle early and fires the boundary immediately; it is not a gate bypass.)

**Branch first.** Create a dedicated branch — never commit health work directly to main:
```bash
git checkout -b amussis/code-health    # or amussis/<focus-area>
amussis config set commit_pr 42 --attest "Track fixes in PR 42"  # PR whose description `record --update-pr` rewrites
```

**The loop:**
```bash
# 1. Get the next item from the execution queue
amussis next

# 2. Fix the issue in code

# 3. Resolve it (next shows the exact command including required attestation)

# 4. When you have a logical batch, commit and record
git add <files> && git commit -m "amussis: fix 3 deferred_import findings"
amussis plan commit-log record      # moves findings uncommitted → committed
amussis plan commit-log record --update-pr  # ... and rewrites the linked PR description

# 5. Push periodically
git push -u origin amussis/code-health

# 6. Repeat until the queue is empty
```

Score may temporarily drop after fixes — cascade effects are normal, keep going.
If `next` suggests an auto-fixer, run `amussis autofix <fixer> --dry-run` to preview, then apply.

A `plan resolve` that exits **3** was refused by a gate, not completed: triage is
unfinished, no scan has run this cycle, a cluster guard or a protected review
item blocked it. Read the printed gate, clear it, then run the resolve again.
Exit **2** means the invocation itself was wrong (missing note/attestation, unknown pattern);
exit **0** is the only code that means the item was resolved.
A typed verdict — `amussis plan resolve <pat> --verdict fixed|false_positive --verdict-reason strict-is-corroborated` (`strict_is_corroborated` accepted) — requires that exact reason token, and strict credit still waits for a covering scan to corroborate the disappearance.

**Working a cluster out of queue order:** if the item `next` surfaces is not the
cluster you are working, the resolve guard refuses with exit 3
("Queue order violation"). Two unblockers, by scope:
`amussis plan focus <cluster>` scopes the work to one cluster — its members may
then resolve in **any order** while the focus is set (clear with
`amussis plan focus --clear`); everything outside the focused cluster stays
fully guarded. Use focus when you intend to work that cluster to completion.
`amussis plan reorder <cluster-or-item> top` instead moves the cluster's members
(or the named item) to the front of the persisted queue order — use reorder when
the plan's priority itself was wrong, since it rewrites the queue for everyone.
If triage is stale and a gate refuses with exit 3, the one bypass spelling
everywhere is `amussis plan resolve <pat> --force-resolve --note "Resolved after fixing the parser and rescanning" --confirm`
— `--confirm` records your own substantive `--note` (at least 10 characters, not a placeholder) as the attestation audit record (or an explicit substantive `--attest` if supplied); a substantive `--attest` can stand in for `--note` on a non-forced resolve, but `--force-resolve` always requires `--note`, and the tool never fabricates attestation prose. (The note/attestation is an audit record, not verified proof — genuine completion still requires the real fix plus a rescan.)

**When the queue is clear, go back to Phase 1.** New issues will surface, cascades will have resolved, priorities will have shifted. This is the cycle.

## 3. Reference

### Exit codes and machine output

Every command shares one taxonomy: `0` success, `1` failure, `2` usage, `3`
blocked by a workflow gate or a safety refusal (read the printed reason and
recovery hint), `130` interrupt, `141` broken pipe (stdout closed early, or
dead stderr pipe on a normal return; an in-flight non-zero exit such as `2` or
`3` is preserved), `143` terminated by SIGTERM during a bounded child run. A
scan that runs exits `0` regardless of what it finds and is never gated on
queue contents; queue state comes from `next`/`status`.

- `amussis status --json` -> `strict_target {target, current, gap, state, blocking_open, warning}`; stop only when `state` is `at` or `above` AND `blocking_open` is `0` (or every blocker is explicitly skipped/wontfix). A met target with `blocking_open > 0` is a warning, not a stop: the strict score is a saturated per-detector pass rate that can stay high while tier-4 or security findings remain open. Scoring-excluded detectors (for example `review`, `concerns`, `clippy_pedantic`) never count as blockers.
- `amussis next --format json` / `amussis backlog --format json` -> the queue items.
- `amussis plan resolve --json` -> the resolve outcome.

### Key concepts

- **Tiers**: T1 auto-fix → T2 quick manual → T3 judgment call → T4 major refactor. A dimension's tier in `status`/`plan` is the **maximum** detector tier among its findings, not a per-issue tier — a T3 dimension can still hold T1 findings.
- **Auto-clusters**: related findings are auto-grouped in `next`. Drill in with `next --cluster <name>`.
- **Zones**: production/script (scored), test/config/generated/vendor (not scored). Fix with `zone set` (scoped to the current project); legacy global entries need `zone adopt` or `zone clear --global`. `script` is scored but **finding-removing**: it skips coupling/single_use/orphaned/facade detectors, so `zone set <f> script` requires `--attest` like the excluded zones — zoning a file `script` without an attestation is refused, because findings silently leaving a score is exactly what the attestation gate exists to prevent.
- **Wontfix cost**: widens the lenient↔strict gap. Challenge past decisions when the gap grows.

### Scoring

The full scoring model ships beside this skill as `scoring.md`; this section is
the summary you need to act.

Scores blend two pools whose weights adapt to what has actually been reviewed. `amussis status` prints the live split under **Score recipe**:

- **Mechanical pool**: auto-detected issues — duplication, dead code, smells, unused imports, security, and self-admitted debt markers (TODO/FIXME/HACK/XXX in comments). Fixed by changing code and rescanning.
- **Test health is static**: coverage maps test files to production files by imports and naming; the scan never runs tests. A sub-path scan can also use the language's project-root test directories and `test_roots` globs outside the scan path. The coverage summary reports how many external test files were considered; that count is discovery, not proof that each file mapped to a module.
- **Subjective pool**: design quality review — naming, error handling, abstractions, clarity. Dimensions you haven't reviewed carry **zero weight**, not 0% — they don't count against you until assessed. The scan tells you when a review is needed.
- **No subjective assessment yet**: `Score recipe (objective-only): overall = 100% mechanical` — the overall score is just the mechanical pool average.
- **After a subjective review**: `overall = 25% mechanical + 75% subjective` (both pool averages printed). If the mechanical pool is empty, it prints `overall = 100% subjective`.
- **Strict score** is the north star: accepted debt (`wontfix` or suppression) stays charged, and self-reported resolutions require scan corroboration before they improve strict.
- **Score types**: overall (lenient), strict (wontfix/suppression and unsupported resolutions count), objective (mechanical only), verified (the same confirmation rules as strict after a full recompute; cached channels can differ beforehand). A `fixed`, `false_positive`, or merge-unverified `auto_resolved` does not improve strict or verified until the scan establishes it.

### Reviews

The review flow is deterministic; the reviewing agent is yours to choose:

- **Prepare**: `amussis review --prepare` writes `query.json` and announces a blind packet (score-anchoring fields stripped) plus its SHA-256. Review every batch in the blind packet only — do not open `query.json`, because its score anchors contaminate the review. Batches sharing evidence collectors are consolidated into one family batch; evaluate **every** entry in that batch's `dimensions`, not just the first. Read each dimension's own `evidence_by_dimension[dimension]` list and `evidence_truncated_by_dimension[dimension]` disclosure; legacy single-dimension batches retain `evidence_files`/`evidence_files_truncated`. Report per-dimension files actually read under `dimension_coverage`; batch-level collector errors omit only the affected dimension's expected coverage, not its siblings. Copy the printed blind-packet SHA-256 into `reviewed_packet.packet_sha256` so the import can bind coverage to the exact packet reviewed. Write ALL findings to one `issues.json` in the documented format.
- **Import**: `amussis review --import issues.json` adds the findings to state; add `--scan-after-import` to refresh scores immediately. Import is fail-closed on invalid findings unless `--allow-partial` is passed.
- **Trusted scores**: a bare `--import` imports issues only (no subjective scores). `--manual-override --attest "Manual review after inspecting the findings."` applies provisional scores that expire at the second scan after import. `--attested-external --attest "Review completed without access to prior scores."` remains supported for an externally run review that carries valid blind-packet provenance.
- **Validate first**: `--validate-import issues.json` renders the outcome without mutating state.
- **Coverage**: `amussis review --coverage` inspects what reviewers self-reported: per dimension the packet's expected files, files read, their overlap percentage, whether a real assessment exists, and the last import. Add `--format json` for the machine document. Coverage is self-reported, display-only metadata — not evidence of reading, understanding, or assessment trust.

**Review concurrency limit:** Do not launch every review batch at once. Run batches in small groups, usually **3-5 concurrent agents**, and wait for a group to finish before starting the next. If agents return empty, partial, or rate-limit-shaped results, reduce the group size and retry only failed batches. Launching 20+ agents at once can exhaust API quota and produce no usable review output.

- Import first, fix after — import creates tracked state entries for correlation.
- Target-matching scores trigger auto-reset to prevent gaming. Re-review with the manual path above: a fresh, context-isolated agent per batch, using the blind packet the dry-run prints.
- Even moderate scores (60-80) dramatically improve overall health.
- Stale dimensions auto-surface in `next` — just follow the queue.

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

`provenance` is required for trusted score imports (`--attested-external`; `runner` is self-reported metadata — any lowercase harness token passes, and trust comes from the packet hash/HMAC plus the attestation, not from the runner name). For attested trust the hard requirements are a valid `packet_sha256`, a verifiable `packet_hmac`, and the same `AMUSSIS_REVIEW_ANCHOR_KEY` set at import time — without a verifiable `packet_hmac` the packet is unauthenticated and trust fails closed. `packet_path` is the one optional field: when absent the importer falls back to the legacy retained blind packet, so copy the block prepare prints verbatim (including `packet_path`) whenever it is printed, but an omitted `packet_path` alone does not reject an otherwise valid attested import. Omit `provenance` only for an issues-only `--import` (findings land without subjective scores).


`findings` MUST match `query.system_prompt` exactly (including `related_files`, `evidence`, and `suggestion`). Use `"findings": []` when no defects found. Import is fail-closed: invalid findings abort unless `--allow-partial` is passed. Assessment scores are applied only by the trusted import modes.

**List-type rule:** `evidence` and `related_files` must each be a non-empty JSON **list** of strings. A bare string (`"evidence": "saw X"`) is normalized to a one-element list at the parse boundary with a recorded coverage warning — it no longer refuses the import, but write lists anyway: the warning names the entry. Caps: at most 100 entries in each list, and each `evidence` entry at most 4000 characters (summaries cap at 2000, suggestions at 4000, identifiers at 256). Write `evidence` as `["specific code observation, file:line"]`, never as a prose string.

**Score keys are canonical:** the score block key is `assessments`. The legacy spelling `scores` is normalized to `assessments` with a recorded warning (a payload spelling it something else entirely — `subjective_scores`, `ratings` — now refuses loudly instead of silently importing issues only; that silent drop once lost a full re-review cycle while the import reported success). A payload carrying both spellings refuses.

**Identifier is identity:** a finding's `identifier` is its durable identity within its dimension — the same identifier re-imported is the same issue (updated/reopened), a different identifier is a new issue even when the summary matches. Keep identifiers stable across cycles for the same defect, and do not reuse one identifier for two different defects: the import warns when the same identifier is filed under multiple dimensions in one payload (the defect may be charged more than once — confirm one primary dimension).

**Entry kind:** to record a praise note instead of a defect, set `"kind": "positive"` (or `"observation"`) on the entry — it is skipped at build time. A defect whose summary merely starts with a praise word ("Clean code violation …") imports as a defect; there is no summary-prefix heuristic anymore.

**Packet extras the packet prompt asks for:** the packet's system prompt additionally asks for `dimension_judgment` (per assessed dimension: `dimension_character` + `score_rationale`, both required by the prompt for every assessed dimension, plus optional `strengths`) and `context_updates` (per dimension, the Phase-1 characteristics: `{header, description, positive?, settled?}`). In the trusted/attested import modes (`--attested-external`, `--operator-attested`, trusted-internal), a `dimension_judgment` (non-empty `strengths`, `dimension_character`, or `score_rationale`) is **required at import for every assessed dimension** — a bare score with no judgment refuses. There is no score-contingent forced note: a dimension scoring high needs no `issues_preventing_higher_score`, and a clean dimension needs no forced finding. `--manual-override` keeps its attest waiver (provisional scores). `context_updates` stays optional everywhere. Emit them whenever the packet prompt asks for them; do not invent diagnoses to fill them.

**Unreported findings quarantine:** when a re-import of a covered dimension no longer reports a finding, the finding is **quarantined** (held, not fixed, no score credit) instead of silently stamped fixed. Confirm disappearance deliberately with `--resolve-missing`, or via a full-sweep import whose per-dimension coverage meets the gate. Re-reporting a quarantined finding reopens it. The import outcome lists quarantined ids per dimension.

`reviewed_packet`, `dimension_coverage`, `runner_usage`, `dimension_judgment` and `context_updates` are optional top-level keys. Since batch bytes changed, a packet prepared before this addition must be re-prepared; its blind packet does not carry the evidence lists.

- `reviewed_packet.packet_sha256`: the SHA-256 printed by `review --prepare` for the exact blind packet the reviewer read. It is a binding, not proof of reading: the importer treats it as a content address over the immutable blind packets prepare retains under `.amussis/review_packets/` and joins expected evidence from the one packet whose bytes hash to exactly that value — never from `query.json`, which `status`, `next`, and other commands rewrite, so an everyday command between prepare and import cannot break the join. A packet a later prepare has superseded still joins its own evidence list: the measurement describes the exact packet the reviewer read rather than silently switching to a newer one. If the value is absent, coverage expectation is unknown without fuss; if it is malformed, conflicts with provenance (two disagreeing valid-format values never cancel into a pass), or names no retained packet, coverage is honestly recorded with unknown expected evidence (`null` count and an empty list) and a stderr warning says why — `--validate-import` refuses such a payload (exit 2) instead of reporting a pass, and `--import` never overwrites a previously measured expectation with an unknown join. Trusted provenance's `provenance.packet_sha256` is reused the same way when present. The binding is to those exact bytes, not to a prepare the operator ran: `.amussis/review_packets/` sits inside the scanned tree — and can even arrive committed inside a clone — so anyone who can write that directory can plant bytes whose hash they control. Without the HMAC below, the join is self-report, not packet authenticity.
- `provenance.packet_hmac` (also accepted as `reviewed_packet.packet_hmac`): when `AMUSSIS_REVIEW_ANCHOR_KEY` (at least 32 characters, set in the operator's own environment outside the scanned repository) was set at prepare time, prepare prints an HMAC alongside the SHA-256. Copying it here is what turns the binding into packet authenticity: the importer recomputes the HMAC over the exact retained packet bytes with the operator key (it never reads the `.hmac` sidecar or any mutable artifact) and joins only when the digest verifies — planted bytes whose hash the writer controlled cannot produce that digest without the key. A mismatching HMAC, or any supplied HMAC while the key is unset at import time, degrades to the same honest unknown with a warning. Supplying no HMAC at all leaves the unkeyed content-address join working as usual — setting the key does not make it mandatory. The HMAC binds evidence only — it is never proof of reading and carries no score authority.
- `dimension_coverage`: per scored dimension, `files_read` lists the project-relative posix paths you actually read. Paths are validated fail-closed — absolute paths, `..` segments, and paths that resolve outside the project refuse the import. Valid spellings are canonicalized to the resolved file identity, so a symlink alias or doubled separator for a file you read measures as that file rather than as a miss. With `--allow-partial`, only the invalid entries are dropped (each with a stderr warning) and the valid ones import.
- `runner_usage`: optional machine-local metadata keyed by the batch name as printed in the packet. Known fields (`model`, `tokens_in`, `tokens_out`, `wall_seconds`) are type-checked when present; unknown fields are dropped. It is display-only — never scored, never interpreted as a quality signal.
- Batches for mapped scored dimensions also carry `evidence_collector` (the collector that produced the list) and, when entries were dropped, `evidence_files_truncated` — the count of collector-pool files this dimension did not receive, whether dropped by the 100-file family cap or by the per-dimension quota (half the pool, at most 25) after rubric reranking; `evidence_collector_error` appears only when collection failed, with an empty list. Custom/unmapped dimensions have no evidence keys. The full-sweep batch lists no files: it declares `evidence_scope: "all_scoped_files"` and `scoped_file_count`. Use `amussis review --coverage` to review the persisted self-report; absence of imports is honest empty output, not an error.
- At holistic import, findings on the same file filed under different dimensions with near-identical summaries are annotated (`cross_dimension_flags` in the finding's `detail`) with a `Warning:` line in the import output. This is warn-only visibility: both findings import unchanged, storage and scoring treat them independently, and only an explicit `review --merge` decides duplicates — which never merges across dimensions. If the warning names your entries, confirm one primary dimension or differentiate the summaries to state the distinct defects.

#### Import paths

- Issues only (default): `amussis review --import issues.json` — findings enter state; no subjective scores move.
- Provisional scores: `amussis review --import issues.json --manual-override --attest "Manual override after reviewing the findings."` — provisional until the **second** scan after import (the importing command's own `--scan-after-import` follow-up scan does not expire them; the next independent scan does). All attested modes require a substantive `--attest` statement (at least 10 characters, rejecting empty strings, unedited placeholders like `...`, `<reason>`, `<why>`, or `TBD`, and repeated padding tokens); no magic phrases are required, and the text is recorded verbatim in the audit log.
- Attested external: `amussis review --import issues.json --attested-external --attest "This review was completed without seeing prior scores."` — requires valid blind-packet provenance.
- Operator-attested recovery: `amussis review --import issues.json --operator-attested --attest "This review was completed without seeing prior scores."` — durable scores on the operator's vouching alone, for a blind review prepared without `AMUSSIS_REVIEW_ANCHOR_KEY` whose provenance cannot verify; audit-distinct from HMAC-verified imports, never provisional, and conflicts with `--manual-override`, `--attested-external` **and `--allow-partial`** (operator-attested score imports require fully valid payloads — a partial import is a usage error). Prefer the anchored `--attested-external` path whenever the packet was prepared with the key.

#### Reviewer agent prompt

Create a dedicated, context-isolated reviewer agent per batch and give it the
packet's `query.system_prompt` verbatim (sourced from
`amussis/languages/_framework/review_data/dimensions.json`). Do not substitute
a shortened prompt — the output contract is defined there, and `findings`
MUST match it exactly (see Review output format above).

The orchestrating harness — not the isolated reviewer model — should copy the blind-packet SHA-256 printed by prepare into the final `issues.json`. A reviewer that cannot see that value should leave `reviewed_packet` absent rather than inventing one; expected coverage then remains honestly unknown.

### Plan commands

```bash
amussis plan reorder <cluster> top       # move all cluster members at once
amussis plan reorder <a> <b> top        # mix clusters + findings in one reorder
amussis plan reorder <pat> before -t X  # position relative to another item/cluster
amussis plan cluster reorder a,b top    # reorder multiple clusters as one block
amussis plan resolve <pat> --note "Resolved after extracting the shared parser and rescanning." --confirm  # mark complete (--note + --confirm or --attest)
amussis plan resolve <pat> --verdict false_positive --verdict-reason strict-is-corroborated --attest "Confirmed false positive after checking the parser invariants."  # typed verdict; strict credit waits for a covering scan
amussis plan reopen <pat>               # reopen
amussis plan schema [--output FILE]     # print the plan apply payload contract as JSON
amussis plan apply payload.json [--dry-run]  # bulk-organize from a payload (one transaction)
amussis backlog                          # broader non-execution backlog
```

### Commit tracking

```bash
amussis plan commit-log                      # see uncommitted + committed status
amussis plan commit-log record               # record HEAD commit
amussis plan commit-log record --update-pr   # also rewrite the linked PR description
amussis plan commit-log record --note "why"  # with rationale
amussis plan commit-log record --only "smells::*"  # record specific findings only
amussis plan commit-log history              # show commit records
amussis plan commit-log pr                   # preview PR body markdown
amussis config set commit_tracking_enabled false  # disable guidance
```

After resolving findings as `fixed`, the tool shows uncommitted work, committed history, and a suggested commit message. After committing externally, run `record` to move findings from uncommitted to committed; pass `--update-pr` to also rewrite the linked PR description.

### Quick reference

```bash
amussis next --count 5                         # top 5 execution items
amussis next --cluster <name>                  # drill into a cluster
amussis backlog --count 5                      # top 5 backlog items outside execution
amussis show <pattern>                         # filter by file/detector/ID
amussis show '*' --status open --no-budget     # all open findings (bypasses the noise budget)
amussis export --format sarif --output findings.sarif # SARIF 2.1.0 for code-scanning integrations
amussis plan skip --permanent "<id>" --note "Accepted debt until the scheduled parser rewrite" --attest "Accepted debt until the scheduled parser rewrite." # accept debt
amussis exclude vendor/generated --attest "Reviewed vendor/generated; excluding generated third-party output from source fixes."  # exclude a directory from scanning
amussis config show                            # show all config including excludes
amussis config set test_roots 'apps/*/__tests__/**' # additional test-zone globs outside the scan path; coverage is static mapping and never runs tests
amussis scan --path . --reset-subjective       # reset subjective baseline to 0
```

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
python -m pytest amussis/tests/ -q   # from the checkout root (/tmp/amussis-fix) — test modules ship only in a checkout; the wheel carries just amussis/conftest.py (pytest scaffolding)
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

<!-- amussis-end -->
