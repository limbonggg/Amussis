# Convoy Agent-UX Audit — fresh-agent contract

Scope: README operating prompt → scan guidance → `next`/`plan` → resolve gates →
SKILL.md Phase 1–4 → review prepare/import → triage `--stage-prompt` → `dev workflow`.
Baseline `bractea-v2-findings.md` friction (F-queue-order, F-rigid-schema, F-skip-tokens,
F-commitlog-order, F-import-evidence, F-enrich-pre-organize, D-enrich, D1 anchor key)
is **not** repeated except where a *new* mechanism extends it (marked †).
All live claims below were reproduced on throwaway fixtures in `/tmp` (`/tmp/uxfix`,
`/tmp/ux2`, `/tmp/uxempty`, `/tmp/uxF1`, `/tmp/uxF1b`) with the repo venv binary
(`AMUSSIS_ROOT=<fixture>`, PIPESTATUS-captured exit codes); repo root was never scanned.
Sentinel advisories were verified firsthand before amending (F1 purge/resurrect
mechanics, F5 single-run triplet, F6.3 85-vs-95 divergence, F4 preceding-stage
auto-confirm, F13.6–7) — rejected items (target "nowhere in JSON", heading-check
"simplification" taken as precise scoping only) are folded into F6/F11 wording.

---

## F1 [HIGH] `plan resolve` on a `subjective::` id transiently purges cluster membership, exits 0, and reconcile resurrects it — state never changes

- **Code**: `amussis/app/commands/plan/override/resolve_cmd.py:54-67` — note/attestation
  validation runs only `if real_patterns or not synthetic_ids`. `subjective::` is a
  synthetic prefix (`amussis/engine/contracts/issues.py:239`), so
  `split_synthetic_patterns` (`amussis/engine/_plan/workflow_resolution.py:213-240`)
  routes it to the workflow half, bypassing the 50-char note and attestation-phrase
  checks every real resolve must pass (`resolve_cmd.py:57-67`). The workflow half
  calls `finalize_workflow_resolution` → `purge_ids`
  (`amussis/engine/_plan/operations/lifecycle.py:73-113`), which removes the id from
  `queue_order`/clusters/skipped, then prints `Resolved: <id>` and returns 0
  (`amussis/app/commands/plan/override/resolve_workflow.py:485-495`). It never touches
  state work items. The next reconcile's `sync_subjective_dimensions`
  (`amussis/engine/_plan/sync/dimensions.py:222+`, invoked from
  `sync/pipeline.py:496`; unscored ids are injected unconditionally at cycle
  boundaries, `dimensions.py:238-246`) re-injects the still-unscored id into
  `queue_order` because the authoritative state item
  (`subjective_review::.::<dim>`) is still `open`.
- **Repro (clean fixture `/tmp/uxF1`, fresh scan, verified firsthand)**:
  before: `queue_len=20, cluster_len=20, naming_in_queue=True` in both.
  `amussis plan resolve "subjective::naming_quality" --note "tiny" --confirm` →
  `Resolved: subjective::naming_quality`, exit 0.
  Immediately after: `queue_len=20` (purge already undone by the resolve's own
  reconcile/save), `cluster_len=19, naming_in_cluster=False`, state still
  `subjective_review::.::naming_quality = open`, `uncommitted_issues=[]`.
  After `next --format json` / `status` / force-rescan: unchanged (`queue_len=20`,
  state `open`). So: cluster membership is transiently purged (19), `queue_order`
  is resurrected by sync (20), and state never changes. A bogus id
  (`totally-bogus-id-xyz`) with the same short note correctly exits 2 — because it
  is a *real* pattern and hits validation; the first `subjective::*` resolve is
  "live" in `queue_order`, so an unknown-id guard alone would **not** stop it.
- **What a fresh agent does wrong**: `next --cluster auto/initial-review` prints member
  ids as `subjective::naming_quality` and the cluster card offers
  `amussis plan resolve "auto/initial-review" --note ... --confirm` as "Resolve all"
  (`amussis/app/commands/next/render_support.py:107-127`). The agent resolves a
  dimension, gets exit 0, moves on — the review item is still open, sync resurrects
  the queue entry, and every counter that joins on the synthetic id drifts (F5).
  The agent has "completed" work that the next `next` will offer again verbatim.
- **Fix direction**: refuse `subjective::` ids on the workflow/synthetic path
  outright (exit 3, naming the remedy: `amussis review --prepare` + import), or
  route them through the real resolve path where protected-review refusal applies.
  Do not rely on a liveness check — the id *is* live in `queue_order`. Longer term,
  stop queueing synthetic `subjective::*` ids at all and queue the state ids
  (`subjective_review::.::*`), which also fixes F5/F13.1. Never print `Resolved:`
  for an id whose state item did not change.

## F2 [HIGH] † Queue guard remedy omits `focus` — the one command that makes per-cluster work actually unblocked

Baseline F-queue-order noted the implementor never found `focus()`. The mechanism is
still undiscoverable at the exact moment of need:

- **Code**: `amussis/app/commands/resolve/queue_guard.py:167-168` —
  `if not plan.get("active_cluster"): items = collapse_clusters(items, plan)`.
  With a focus set, members are *not* collapsed, so resolving a focused member passes
  the guard even when it is not the queue head. `_print_queue_order_violation`
  (`queue_guard.py:121-130`) remedies only `reorder <pat> top`, `skip --reason`, `next`.
  `focus` is mentioned nowhere in the guard; in `next` rendering it appears only as
  `plan focus --clear` on the empty-focused-queue path
  (`amussis/app/commands/next/render_support.py:352`) — i.e. only *after* you already
  know about focus and have emptied it. Cluster cards offer `Resolve all` / `Drill in`
  / `Skip cluster` (`render_support.py:107-127,130-142`), never `plan focus <cluster>`.
  (Precision note: `focus` *is* documented once, in SKILL.md Phase 2 shaping —
  `amussis plan focus <cluster>  # scope next to one cluster` (`docs/SKILL.md:90`) —
  and the code honors it. The new finding is narrower than "focus is undocumented":
  at the two moments an executing agent needs it — the exit-3 remedy text and the
  `next` cluster card — only `reorder`/`skip`/`resolve-all` are offered.)
- **What a fresh agent does wrong**: hits exit 3, follows the printed remedy literally,
  and `reorder … top` **every cluster before touching it** — exactly the ~90 blocked
  bursts in the baseline. Worse, `reorder top` on members of a cluster that is not at
  the front still fails the guard for members beyond the front window, so the agent
  reorders repeatedly. `focus` (one command, then resolve members in any order) is
  never suggested.
- **Fix direction**: add `amussis plan focus <cluster>  # work this cluster without reordering` to the guard remedy and to cluster cards in `next`; document in SKILL.md Phase 3 as the per-cluster execution mode (baseline open-question 3).

## F3 [HIGH] Triage guard bypass text names `--attest`; the gate requires `--note` (50+ chars) — and a second gate requires `--attest` 30+

Two different bypass contracts, two different printed remedies, neither matching the other:

- **Gate A (stale triage, `amussis/app/commands/helpers/guardrails.py:226,247`)** prints:
  `To bypass: --force-resolve --attest "I understand the plan may be stale..."`
  `require_triage_current_or_exit` accepts the bypass only when
  `bypass and attest and len(attest.strip()) >= 30` (`guardrails.py:188-195`) — but
  `cmd_plan_resolve` *pre-validates* every real resolve with
  `validate_attestation` requiring the phrases `i have actually` + `not gaming`
  (`amussis/app/commands/plan/override/resolve_cmd.py:62-67`;
  `amussis/app/commands/helpers/attestation.py:18-21`). The printed template
  `"I understand the plan may be stale..."` contains neither phrase, so following the
  remedy verbatim exits 2 before the gate is even reached. `[INFERENCE]` the ellipsis
  template passes today only because agents naturally expand it into the anti-gaming
  sentence; a literal copy-paste fails.
- **Gate B (workflow/triage-stage gate, `amussis/app/commands/plan/override/resolve_workflow.py:196,217,302`)**
  prints the opposite: `--force-resolve --note 'reason for skipping triage'` and
  enforces `--note` ≥ 50 chars (`resolve_workflow.py:211-222`).
- **What a fresh agent does wrong**: learns one bypass spelling from Gate A, applies it
  at Gate B (or vice-versa), fails with a note-length or attestation-keyword error that
  does not name the other flag, and retries blindly. SKILL.md documents neither bypass
  (`docs/SKILL.md:120-125` mentions exit 3 generically only).
- **Fix direction**: one bypass contract everywhere — `--force-resolve --note "<50+>"`
  plus the attestation sentence the pre-validator requires, printed identically by
  both gates; or exempt the bypass attestation from phrase validation and say so.

## F4 [MEDIUM-HIGH] `--stage-prompt` prints a self-record prompt with no way to ask for output-only; its CLI reference shows a `--stage … --attestation` form that does not record-and-confirm

- **Code**: `amussis/app/commands/plan/triage/prompts/stage_prompts.py:584-625` —
  `cmd_stage_prompt` calls `build_stage_prompt(...)` with default `mode="self_record"`.
  There is no CLI flag for `output_only` (parser:
  `amussis/app/cli_support/parser_groups_plan_impl_sections_triage_commit_scan.py:103-114`
  offers only `--stage-prompt` / `--stage-prompt-preview`). The `output_only` preamble
  (`stage_prompts_instruction_shared.py:99-122`, "Do NOT run any amussis commands")
  is therefore unreachable from the CLI a fresh agent actually runs.
- **Printed reference is wrong**: the self-record CLI reference
  (`stage_prompts_instruction_shared.py:133-140`) shows
  `--stage reflect --report "<strategy>" --attestation "<80+ chars>"` (and likewise
  organize/enrich/sense-check). `--stage` with `--attestation` does **not** confirm
  the stage it records; the attestation validates (80+ chars, dimension/cluster-name
  references) and auto-confirms the *preceding* stage — verified across handlers:
  reflect → observe (`stages/reflect.py:305,330` →
  `auto_confirm_observe_if_attested`, `stage_policy.py:120-145`), organize → reflect
  (`stages/organize.py:108-112` → `auto_confirm_reflect_for_organize`,
  `stage_policy.py:154+`; organize also uses `--attestation` ≥40 chars as a
  "fewer mutating ops than expected" override at `organize.py:75-90`), enrich →
  organize (`stages/enrich.py:150,175-178`). The parser help itself says the
  attestation is "used with --confirm" (triage parser), and SKILL.md:65-77 correctly
  shows separate `--stage` then `--confirm` — so an agent following the printed
  prompt reference believes e.g. reflect is confirmed when only observe was. sense-check
  has no `--stage --attestation` handler grepped, so its reference line is the least
  supported of all.
- **Live prompt (fixture)**: `--stage-prompt observe` opens "You are a triage subagent
  with full codebase access and the amussis CLI… Every command you run mutates
  plan.json directly. The orchestrator will review your work and confirm the stage
  after you record it." A fresh orchestrating agent that pastes this into a subagent
  gets a subagent that records stages itself — racing the orchestrator's own
  `--stage`/`--confirm` and double-recording. Strategize is the lone exception: it
  hard-codes `mode="output_only"` (`stage_prompts.py:529`), so the first prompt an
  agent meets behaves differently from every later one.
- **Fix direction**: add `--stage-prompt-output-only` (or make output-only the CLI
  default, since SKILL.md's model is orchestrator-records); fix the reference block to
  the `--stage` + `--confirm … --attestation` two-step form SKILL.md documents.

## F5 [MEDIUM-HIGH] Queue counters disagree within a single `next --cluster` screen (compounds F1)

Simultaneous evidence — **one** invocation on clean fixture `/tmp/uxF1b`
(fresh scan + one F1 resolve; `next --cluster auto/initial-review --count 3`):

```
Queue: 3 of 20 items
┌─ Cluster: auto/initial-review (3 of 20 remaining) ─┐
…
Focus: `auto/initial-review` — 0/19 items remaining
Queue: 20 items (20 planned · 2 subjective)
```

Same-invocation JSON (`next --format json`, no `--cluster`):
`queue.total=2`, `items[0].member_count=19`. Ground truth on disk at that moment:
`queue_order` length 20 (sync resurrected the purged id, F1), cluster `issue_ids`
length 19, state `subjective_review::.::*` open count 20. Five numbers, one screen:
**20 / 0-of-19 / 20-planned / 2 / 19** — and `0/19` claims nothing remains in a
19-member cluster.

- **Mechanism**: the drill header renders `len(items) of total` from the queued
  work-item list (`render.py:340`-area); the footer `Focus: X — N/M items remaining`
  computes `|cluster.issue_ids ∩ open state work_items|` (`queue_progress.py:320-326`
  via `queue_progress_render.py:54-57`). `queue_order`/cluster hold synthetic ids
  (`subjective::*`) while state holds `subjective_review::.::*`, so the intersection
  is **empty by construction** → `0/19` always, for every subjective cluster, on every
  run. The `queue.total=2` counts collapsed queue *entries* (1 cluster + residual),
  not members. (Earlier drafts mixed sequential probes from a mid-mutation fixture;
  this single-run triplet is the durable evidence — counters also drift non-monotonically
  across successive commands, e.g. `1 item` → `2 items (2 planned · 1 subjective)`
  after one resolve, because each surface re-derives from a different join.)
- **What a fresh agent does wrong**: cannot tell whether the queue is draining, loops
  on `next` forever, or concludes the tool is stuck and starts improvising
  (`--force-resolve`, manual plan edits). README's stop condition is "next reports no
  matching items" — with counters disagreeing, that condition is unverifiable.
- **Fix direction**: retire the synthetic `subjective::` ids from `queue_order` (queue
  the real work-item ids), and derive every "remaining" from the one work-item join.

## F6 [MEDIUM] Machine-output gaps an agent loop actually needs

Verified live (`--format json` / `--json` accepted but prose-only):

1. **`plan resolve` has no JSON mode at all** — no `--json`/`--format` in
   `amussis plan resolve --help`. The polling loop's write command is the one command
   whose outcome (resolved ids, gate, next item) cannot be parsed; agents must scrape
   colored prose whose `Resolved:` line is unreliable per F1.
2. **`review --import/--validate-import/--prepare` ignore `--format json` silently**
   (`reference/cli.md:147` documents only `--coverage` as publishing a document).
   Live: `review --import ok.json --format json` emitted the human report on stdout,
   exit 0, no error document, no warning that the flag was ignored. An agent that
   passes `--format json` expecting the documented single-document discipline gets
   prose and cannot tell success shape from failure shape.
3. **The target an agent branches on is inconsistent across surfaces — and absent from
   `status --json`.** README's stop condition is "strict ≥ target" (`status` shows it;
   CI snippet polls `status --json`). Three distinct defects, verified live on
   `/tmp/uxF1b` with operator config `target_strict_score: 95`:
   (a) `status --json`'s envelope (`amussis/app/commands/status/cmd.py:254-274`)
   carries scores/dimensions/coverage but **no target field at all** (full key-walk
   verified), while terminal `status` resolves it via
   `target_strict_score_from_config` (`status/flow.py:226`) and prints
   `Strict 100.0 — target 95.0 reached!`. A polling agent must scrape prose.
   (b) `next --format json` *does* carry `narrative.strict_target.target` — but with
   the **wrong value**: live `85.0` while the same invocation's terminal north-star
   line says `meets target 95.0`. Cause: both `compute_narrative` call sites in
   `next/queue_flow.py:252-255` and `:463-466` build
   `NarrativeContext(lang=…, command=…, plan=…)` **without `config`**
   (`NarrativeContext.config` defaults `None`, `narrative/core.py:69,83`), so
   `resolve_target_strict_score(None)` falls back to `DEFAULT_TARGET_STRICT_SCORE=85`
   (`narrative/signals.py:57-83`; `base/config/schema.py:14`), while the queue itself
   resolves the operator config at `queue_flow.py:498`. An agent branching on the JSON
   narrative stops at 85 while the tool's own queue logic demands 95 — it declares
   victory 10 points early. (The 95-vs-85 *existence* of an operator override is
   baseline-dispositioned (D-target-95) and not re-filed; the divergence *between
   surfaces of the same invocation* is new.)
   (c) For contrast, `next`/`status`/`backlog` JSON *refusals* are correct
   (single error document on stdout, remedy on stderr, exit 3 — verified on an empty
   project); the gap is specifically `plan resolve` + non-coverage `review` modes
   above, which have no document at all.

- **Fix direction**: add a resolve result document (`resolved`, `gate`, `next`);
  make non-coverage review modes either honor `--format json` or refuse it with the
  standard error document; pass `config` into both `NarrativeContext` constructions
  in `queue_flow.py` and add `target_strict_score` (or the whole `strict_target`
  block) to the `status --json` envelope.

## F7 [MEDIUM] SKILL.md:17 promises a header the scan never prints; agent-env detection gates the whole manual on stderr-only text

- **Doc**: `docs/SKILL.md:17` — "Follow the scan output's **INSTRUCTIONS FOR AGENTS**".
  **Code**: `amussis/app/commands/scan/reporting/agent_context.py:357` prints
  `INSTRUCTIONS FOR LLM`. A grep-driven agent (or a harness that extracts the block by
  the documented name) finds nothing.
- **Gating**: `print_llm_summary` (`agent_context.py:275-295`) prints the full manual
  only `if is_agent_environment()` — env vars `AGENT`, `CLAUDECODE`, `AMUSSIS_AGENT`,
  `GEMINI_CLI`, `CODEX_SANDBOX*`, `CURSOR_TRACE_ID` (`agent_context.py:40-49`).
  Otherwise one stderr line: `set AMUSSIS_AGENT=1 and rescan to print the full agent
  workflow instructions.` Verified live: with all agent vars stripped, stdout carries
  no instructions and the only pointer is that stderr line — invisible to an agent
  harness that captures stdout only (the common case). README:113,166 documents the
  env var, but the *scan itself* in a fresh harness (e.g. OpenAI/Codex-style runners
  without those vars) silently downgrades to scores-only, and SKILL.md Phase 1
  (`docs/SKILL.md:48-53`, "always run next… don't interpret the scan output") assumes
  the block printed.
- **Fix direction**: rename the printed header to match SKILL.md (or vice-versa);
  print the one-line reminder on **stdout** as well, or print a minimal
  `next`-pointer unconditionally.

## F8 [MEDIUM] Import validation errors don't say how to fix the shape (extends baseline F-import-evidence)

Baseline recorded "string evidence rejected; must be array". The *new* fact: the
error text still doesn't teach the fix, and the hint printer covers only
attestation/provenance errors.

- **Code**: `_normalized_non_empty_text_list` returns `None` for any non-list
  (`amussis/intelligence/review/importing/contracts_validation.py:29-33`); the emitted
  error is `issues[0].evidence must contain at least one concrete evidence string`
  (`contracts_validation.py:244`). `_print_import_error_hints`
  (`amussis/app/commands/review/importing/output.py:27-85`) pattern-matches only
  `--attested-external requires --attest` / `requires valid blind packet provenance` /
  `supports runner='claude'` — schema-shape errors get no hint, no example fragment.
- **Live**: `--validate-import` on `{"evidence": "a plain string"}` →
  `Error: issues[0].evidence must contain at least one concrete evidence string`
  + `import payload validation failed`, exit 2. Nothing says "wrap in `[...]`".
  The blind packet's `query.system_prompt` does document the array form, but the
  agent meets the error *after* writing findings from memory/SKILL.md — SKILL.md:227
  shows `"evidence": ["specific code observation"]` correctly, so the failure mode is
  an agent that paraphrases. The error is the last chance to teach; it doesn't.
- **Fix direction**: when a field arrives as a scalar string where a list is required,
  say so (`evidence must be a JSON array of strings, e.g. ["..."]`); add a generic
  "run `--validate-import` and fix the first error" hint line for schema errors.

## F9 [MEDIUM] `commit-log record` with nothing to record exits 0 with no next step

Baseline F-commitlog-order recorded record-before-resolve frustration. New shape:

- **Code**: `_select_commit_issue_ids` (`amussis/app/commands/plan/commit_log/dispatch.py:95-101`)
  prints `No uncommitted issues to record.` and returns `[]`; `_cmd_commit_log_record`
  returns `False`; dispatch still exits 0. No pointer to `plan resolve` / `next`.
- **Live (fixture, 20 items still open)**: `plan commit-log record` →
  `No uncommitted issues to record.`, exit 0. In a non-git dir it is worse:
  `Cannot detect HEAD. Use --sha to specify.` exit 2 — even though "nothing to record"
  would be findable without HEAD.
- **What a fresh agent does wrong**: reads exit 0 as "commits recorded", pushes, and
  only later discovers via `next` that nothing was resolved/recorded. SKILL.md:145-152
  loop (`commit` → `record`) makes this ordering the *documented* happy path, so the
  failure presents as success.
- **Fix direction**: when the selection is empty *and* open queue items exist, print
  `Resolve items first (amussis next), then commit, then record` and exit 3; check
  emptiness before HEAD detection.

## F10 [LOW-MEDIUM] Strategize accepts invented focus-dimension names; trends are silently overridden

- **Code**: validation checks presence + trend enums
  (`amussis/app/commands/plan/triage/stages/strategize.py:92-98`) but never checks
  `focus_dimensions[].name` against the dimension registry. A valid-but-wrong trend is
  then *overridden* with a warning (`strategize.py:371-388`).
- **Live**: briefing with `"focus_dimensions":[{"name":"nope_not_a_dimension"}]` →
  `Strategize stage recorded and auto-confirmed. Focus dimensions:
  nope_not_a_dimension`, exit 0. With `"score_trend":"banana"` → exit 2 (enum works);
  with a valid-but-disagreeing trend → silent replacement + yellow warning on stdout.
- **What a fresh agent does wrong**: typo'd dimension names propagate into every
  downstream prompt (`_format_strategize_focus_lines`) and are never flagged; the
  agent believes its strategic judgment was recorded when the engine substituted its
  own trend. SKILL.md:65 shows `{"name":"<dimension>"}` with no enumeration to copy.
- **Fix direction**: validate names, error listing valid keys (or nearest matches);
  on trend override, say "your value was replaced" in the refusal-style summary line
  an agent parser will read, not only a yellow warning.

## F11 [LOW-MEDIUM] `--show-requirements` overstates two gates that are vacuous at zero issues (and understates one that isn't)

`format_validation_requirements` (`stage_prompts_validation.py:20-75`) is presented by
SKILL.md:61,79 as "exactly what the validator accepts" (a test even pins that claim:
`test_output_score_truth.py:146`). Live checks on the fixture (0 open review issues):

- **Observe**: requirements demand "cite ≥10% of issue IDs" and per-entry verdicts.
  `--stage observe --report "<150 x's>"` → `Observe stage recorded (no issues to
  analyse).`, exit 0 (`stages/observe.py:77` early-return path). Confirm with a
  90-char attestation of pure `a`'s → confirmed, exit 0: the dimension-name check
  (`confirmations/basic.py:49-55`) is skipped when `dimensions` is empty
  ("if found or not dimensions").
- **Reflect**: requirements demand "`## Coverage Ledger` section" + "account for every
  open review issue exactly once" (`stage_prompts_validation.py:42`). Precisely scoped:
  the engine validator never checks heading presence at all — it checks token
  accounting only (`validate_reflect_accounting`, `reflect_accounting.py:379-397`:
  passes iff no missing/no duplicates). With zero review issues that passes vacuously
  and a 150-char filler records cleanly (arguably correct empty-cycle behavior); with
  issues present, a report containing every token but **no `## Coverage Ledger`
  heading** also passes, contradicting the requirements text, and the expected-format
  guidance (`stages/rendering.py:72`) only prints when ids are missing. Likewise
  `## Backlog Decisions` (prompt-side, `stage_prompts_instruction_blocks.py:176`) is
  warning-only at record time (`stages/reflect.py:190-196` prints warnings, never refuses).
- **Vice-versa**: enrich's "No bad file paths (must exist on disk)" is listed as
  blocking in `--show-requirements` text, which matches enforcement — but SKILL.md
  Phase 2 (:73) compresses enrich to "--detail (80+ incl. a file path), --issue-refs,
  --effort" and omits the on-disk-existence and no-skipped-refs rules an agent will
  hit at confirm time with no advance warning in the skill.

- **What a fresh agent does wrong**: trusts `--show-requirements` as the contract,
  writes a ledger heading and tokens, then discovers the heading was never checked —
  or, conversely, writes a hollow reflect on a *previous* cycle that zero-issue vacuity
  let through. The vacuity itself is defensible; the sin is requirements text claiming
  a heading check that does not exist.
- **Fix direction**: either check for the `## Coverage Ledger` heading in
  `validate_reflect_accounting` or strike "must include a section" from the
  requirements text; note vacuity at zero issues; promote `## Backlog Decisions` to
  blocking or demote its wording in prompts to advisory; add the two missing enrich
  rules to SKILL.md:73.

## F12 [LOW] `dev workflow` is useful but its labels need a decoder ring

- **Code**: `render_workflow_table` (`amussis/app/commands/dev_workflow.py:255-275`)
  prints per-stage `attempts/done/retry-ratio`, `blocked (exit 3) by error_code:
  blocked=N`, `by stage+code: plan:triage/reflect|blocked=N`, and
  `bookkeeping: productive=… bookkeeping=… ratio=…`. The stage-qualified key exists
  precisely because `error_code` collapses to the constant `"blocked"`
  (`dev_workflow.py:97-105` comment admits this). `focus` counts as *bookkeeping*
  (`dev_workflow.py:20-28`) alongside `reorder` — so the F2 workaround inflates the
  "waste" metric, discouraging the very behavior that unblocks execution.
- **Live (fixture)**: `plan:triage/reflect 2 attempts 0 done n/a` + `blocked=2` tells
  an agent *that* reflect was refused twice but not *why* (no message, no remedy) —
  it must re-run the failing command to learn the gate. JSON mode exists
  (`--format json`, verified in parser) but is undocumented in SKILL.md/README/CLI
  reference table; `reference/cli.md` machine-output table omits `dev workflow`
  entirely.
- **Fix direction**: carry the gate's short message (or `details`) into the attempt
  event and render top blocker text per stage; reclassify `focus` as productive (or
  its own bucket); add one line to `reference/cli.md` documenting
  `dev workflow --format json`.

## F13 [LOW] Miscellaneous discoverability gaps verified live

1. **`amussis resolve` does not exist** — top-level commands have no `resolve`
   (`amussis/cli.py` dispatch; live error suggests `review`). SKILL.md and `next`
   consistently say `plan resolve`, but the Hermes/resolve render path and older
   muscle memory (`amussis resolve <pat> --fixed --attest …` appears in
   `amussis/app/commands/resolve/messages.py:18`) teach the bare form. Argparse's
   "maybe you meant 'review'?" will happily send an agent to the wrong command.
   *Fix*: add `resolve` as an alias or a did-you-mean hint naming `plan resolve`.
2. **`AMUSSIS_ROOT` is load-bearing but undocumented** in README/SKILL/CLI reference
   (grep: zero hits). It is also the only remedy the outside-root scan refusal offers
   besides `cd`. Agents scanning a sub-project from a monorepo root hit
   `Scan target is outside the active project root` with three remedies, one of which
   (`AMUSSIS_ROOT=…`) appears in no doc they were given. *Fix*: one line in SKILL.md
   monorepo section + `reference/cli.md`.
3. **Bare `amussis scan` (no `--path`) with a non-empty queue** exits 3 with an
   excellent message (`preflight.py:155-165`, names `--force-rescan` remedy) — but
   `--force-rescan`/`--attest` appear in neither SKILL.md nor `reference/cli.md`;
   the only place an agent learns the escape hatch is by failing first. Acceptable
   gate design, but SKILL.md Phase 3's "don't rescan mid-queue" should name the hatch
   it forbids using, as the queue guard does for reorder.
4. **`next --cluster` focus line lies about counts** even without F1 involved:
   `Focus: auto/initial-review — 0/19 items remaining` where 19 members remain
   (covered in F5's single-run triplet). *Fix*: with F5's single join.
5. **`status` terminal tail disagrees with `next`** on subjective-remaining counts
   (same F5 root; listed here because `status` is the command whose tail agents trust
   for the stop decision).
6. **Prepare warning omits the durable recovery path.** The unkeyed-prepare warning
   (`amussis/app/commands/review/prepare.py:111-126`, verified live) says scores
   "will never verify… the score-import queue item becomes unresolvable (a
   `--manual-override` import would only apply provisional scores…)". It never mentions
   `--operator-attested`, yet `reference/trust.md` ("Operator-attested recovery for
   unsigned batches") and `docs/SKILL.md` Import paths document exactly that durable
   recovery for exactly this case — unprepared-key packets that can never verify.
   The prepared workflow text likewise offers only `--scan-after-import` (issues-only)
   and "`--manual-override`… (provisional; expires)". A fresh agent that prepared
   without the key reads "unresolvable" and either re-prepares (discarding the review)
   or settles for provisional scores that reset on rescan — never learning the
   operator-attested route exists. *Fix*: one clause in the warning + workflow step 8:
   "…or recover durably with `--operator-attested --attest …` (see SKILL.md Import
   paths)". (Baseline D1 flagged the missing key in README/`next` Action; this
   omission — of the recovery path *inside the warning itself* — is new.)
7. **Two id key-spaces for the same subjective item, with no canonical-id guidance.**
   `backlog` prints the state id `subjective_review::.::abstraction_fitness`
   (verified live); `next`/plan queue print the synthetic `subjective::abstraction_fitness`.
   Neither form resolves the other: `show subjective::naming_quality` → "No open
   issues matching" while `show subjective_review::.::naming_quality` → 1 match
   (verified live). An agent copying the id from `backlog` into `next --cluster` /
   `plan queue`, or from `next` into `show`, gets a silent no-match. *Fix*: normalize
   both surfaces to the state id (the F1/F5 direction), or accept both spellings in
   `show`/`resolve` pattern matching.

## Verified-correct (checked, no finding)

- Exit-code discipline on the paths tested: scan-mid-queue 3, no-scan `next` 3 with a
  clean single JSON error document on stdout + remedy on stderr, unknown-pattern
  resolve 2, short-attestation confirm 2, enum-invalid strategize 2.
- `next --format json` / `backlog --format json` / `status --json` payloads are
  parseable and carry `agent_notes` with the skip warning; JSON refusals on an empty
  project are a single clean error document (verified correct — F6.3(c)). `next`
  JSON includes `narrative.strict_target`, but with the default-85 value (F6.3(b)).
- `--show-requirements` exists, needs no plan state, and its strategize enums match
  enforcement exactly; trend *enum* validation works (F10 is about names + override).
- Review prepare warning for unset `AMUSSIS_REVIEW_ANCHOR_KEY` is exemplary
  (baseline D1 knows it; the gap is only that `next`/`README` never mention the key
  before prepare — still true, already tracked, not re-filed).
- Scan-mid-queue gate message (`preflight.py:155-165`) is the model others should
  follow: states the rule, the consequence, the normal path, and the escape hatch.

---

## Prioritized top-5

1. **F1 — `plan resolve` on `subjective::` ids: transient purge + sync resurrection,
   exit 0, state unchanged.** Fix by refusing synthetic `subjective::*` on the
   workflow path (a liveness guard will not stop it — the id is live in
   `queue_order`); queue state ids instead. The only defect that makes the core loop
   lie to the agent driving it. Fix first.
2. **F2 — queue-guard remedy + `next` cluster cards omit `focus`** (SKILL.md:90
   documents it; the exit-3 text and cards offer only reorder/skip/resolve-all).
   One printed line converts ~90 blocked bursts per cycle into one command per cluster.
3. **F4 — `--stage-prompt` self-record default + false `--attestation` reference**
   (preceding-stage auto-confirm, verified reflect/organize/enrich). Every subagent
   handed the printed prompt races the orchestrator; output-only mode exists in code
   but is unreachable from the CLI.
4. **F3 — contradictory `--force-resolve` bypass spellings (`--attest` vs `--note`).**
   The documented remedy for one gate fails validation at the other.
5. **F5 — disagreeing queue counters within a single `next --cluster` screen**
   (20 / 0-of-19 / queue.total=2 / member_count=19). The stop condition ("next
   reports nothing") is unverifiable. (F6.3's 85-vs-95 target divergence is the
   runner-up: an agent branching on `next` JSON stops 10 points early.)
