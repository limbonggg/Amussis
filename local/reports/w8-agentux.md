# W8 Agent-UX Worker Report — `fix/agent-workflow-ergonomics`

Worktree `/home/viclatez/w8-agentux` (branch `fix/agent-workflow-ergonomics`, venv symlink in place; uncommitted, architect integrates). Lens: `convoy-agentux.md`; plan: `amussis-master-dev-plan.md` W8a. Excluded per assignment: F1/F5/F13.7/D-D (deferred).

## Per-finding

### F2 [HIGH] — DONE (owned)
- **Mechanism**: queue-guard remedy (`queue_guard.py:_print_queue_order_violation`) offered only reorder/skip/next; cluster cards (`render_support.py`) offered resolve-all/drill/skip — `plan focus` nowhere at moment of need.
- **Fix**: remedy line added honestly scoped (scope next to this cluster, view only; reorder still unblocks); `cluster_action_commands` gains `focus` key rendered on both card variants; SKILL Phase 3 keeps reorder as the unblocker and focus as view-scoping. **Correction (final-gate review, verified live twice)**: an earlier draft claimed focus unblocks resolves via the uncollapsed-front path — FALSE. With `active_cluster=auto/b` and queue `a,b,c,d`, resolving focused member `c` (and `b`) still returns guard-blocked=True. The original SKILL text was right; shipping discoverability, not a bypass claim.
- **Pins**: `test_f2_*` (3) in `test_agentux_convoy_pins.py` + updated `test_next_helpers_direct.py::test_cluster_action_commands_are_parseable_semantic_fields` (key set now includes `focus`).
- **Live**: `next` terminal shows `Focus: amussis plan focus auto/initial-review`.

### F3 [HIGH] — DONE (owned)
- **Mechanism**: Gate A printed `--force-resolve --attest "I understand…"` but `cmd_plan_resolve` pre-validates phrases (`i have actually`+`not gaming`) before the gate; Gate B printed `--note` 50+. Unified contract chosen: `--force-resolve --note "<50+>" --confirm` (confirm synthesizes the attestation from the note — the only spelling copy-pasteable verbatim through both gates; documented in `guardrails.py` comment).
- **Fix**: `require_triage_current_or_exit` accepts only `bypass + note≥50 + attest == synthesized(note)`; refusal text prints the unified spelling; `note=` wired through the sole production caller (`resolve/cmd.py:_run_guards` — one-line plumbing, both test suites stub the gate with `**kwargs`).
- **Pins**: `test_f3_*` (3).
- **Live**: Gate A exercised end-to-end on a seeded stale-triage fixture (`/tmp/w8f3`): `plan resolve review::src/a.py::seeded --force-resolve --note <50+> --confirm` → bypass banner, exit 0, state `fixed`. Predicate hardened post-review: phrase-valid + note>=50 instead of byte-equality to the synthesized string (pin added for different-joiner attestations).

### F4 [MEDIUM-HIGH] — OWNED HALVES DONE; parser half cross-owner
- **Mechanism**: `--stage-prompt` always `self_record`; printed CLI reference showed `--stage … --attestation` (auto-confirms *preceding* stage, never its own).
- **Done**: reference rewritten two-step (`--stage` record, then `--confirm <stage> --attestation`, with explicit "does NOT confirm this stage" note); `cmd_stage_prompt` honors `stage_prompt_output_only` dest → `mode="output_only"` for non-strategize stages (strategize already hard-codes output_only; consistency preserved).
- **Pins**: `test_f4_cli_reference…`, `test_f4_cmd_stage_prompt_honours_output_only_flag`.
- **Cross-owner dependency (Sentinel partition, not touched)**: register `--stage-prompt-output-only` in `app/cli_support/parser_groups_plan_impl_sections_triage_commit_scan.py:101-117` (mutually-exclusive group with `--stage-prompt`/`--stage-prompt-preview`, dest `stage_prompt_output_only`) AND add the dest to `_TRIAGE_STAGE_DESTS` in `cli.py:399`. Until then the flag is unreachable from the CLI; SKILL.md documents the mode without promising the flag spelling.

### F6.3b — DONE (owned). F6.1/F6.2/F6.3a — other workers by assignment
- Both `NarrativeContext` constructions in `next/queue_flow.py` now pass `config=inv.config`; `QueueViewInvocation` carries `config` (single construction site updated). Live: `next --format json` narrative target **95.0** (operator config) vs pre-fix simulation **85.0** (no-config path preserved for comparison). `status --json` target field: CLIContractWorker's — not implemented here.

### F7 [MEDIUM] — DONE (owned)
- Header renamed `INSTRUCTIONS FOR AGENTS` (matches SKILL.md); non-agent path prints minimal stdout pointer (`Agent workflow: run amussis next… Set AMUSSIS_AGENT=1…`) in addition to stderr reminder.
- Existing pins updated (they pinned the defects): `test_agent_context_channels.py` (stdout `==""` → pointer asserts; header), `test_scan_reporting_direct.py` (header).
- Live: scan header `INSTRUCTIONS FOR AGENTS`; non-agent print shows stdout pointer + stderr reminder.

### F8 [MEDIUM] — NOT IMPLEMENTED (cross-owner, Sentinel partition)
- Locus `intelligence/review/importing/contracts_validation.py:244` + hint printer `app/commands/review/importing/output.py:27-85` — neither in my ownership; not edited. dependency handed to architect: error text should teach array shape (`evidence must be a JSON array of strings, e.g. ["…"]`) + generic validate-first hint for schema errors. SKILL.md already states the list-type rule (wave-5 docs fix), so the doc half is covered.

### F9 [MEDIUM] — DONE (owned)
- Empty selection now raises `PlanGateBlockedError` (exit 3) naming remedy order (`Resolve items first (amussis next), then commit, then record`), checked **before** HEAD detection in `_cmd_commit_log_record`; clean-queue variant names `amussis next` confirmation. `_cmd_commit_log_record` bool return preserved (False path now unreachable via empty — kept for type compatibility).
- Pins: `test_f9_*` (2) + updated `test_commit_log.py::test_record_no_uncommitted_warns` + new `test_exit_codes_end_to_end.py::test_exit_3_commit_log_record_empty_refusal`; the exit-2 matrix row now uses the `plan` fixture (uncommitted present) so the HEAD refusal still pins through the correct path.
- Live: exit 3 with remedy on fixture (20 open items, and non-git clean case).

### F10 [LOW-MEDIUM] — DONE (owned)
- `_validate_focus_dimensions` wired after `_parse_briefing` with `strategist_input.current_dimension_scores` (fallback `state.dimension_scores`); refusal (exit 2) lists unknown names + valid keys. **Semantics decision (Sentinel-flagged, resolved honestly)**: registry = scored-dimension keys only (both machine keys and display names); mechanical `DIMENSIONS` union rejected because pre-assessment `dimension_scores` is empty and every valid subjective focus name would false-refuse — verified against existing fixtures (`naming` + empty scores pass vacuously; all 23 strategist/locked-rmw tests green unmodified). Trend replacement now prints a permanent `Trend override: your value was replaced — …` summary line.
- Pins: `test_f10_*` (3).

### F11 [LOW-MEDIUM] — DONE via rewording-toward-truth (owned)
- Requirements reworded: Coverage Ledger heading marked advisory/not heading-checked; zero-issue vacuity stated (observe + reflect); enrich detail rule corrected to AND-semantics + on-disk existence. SKILL.md enrich rules verified already complete (line ~98: existence, refs, effort, no skipped refs) — no SKILL change needed there.
- Pins: `test_f11_*` (3).

### F12 [LOW] — DONE (owned halves). Funnel half cross-owner
- `focus` → `PRODUCTIVE_ACTIONS`; `_aggregate` carries `blocked_by_stage{stage:{count,code,message}}` (first-line, ≤200 chars, sanitized by truncation only — message is engine-generated gate text recorded by the funnel, not repo text); table renders `top blocker <stage> (Nx): <message>`; cli.md gains the `dev workflow --format json` row.
- **Cross-owner dependency (writer side, exact change)**: `build_command_attempt_event` (`engine/_state/progression_events.py:155`) needs an optional `message` param; `record_command_attempt` (`engine/_state/progression_io.py:220`) threads it; `cli.py` passes the exception message first line. Verified live: current progression events carry NO `message` key (grep 0), so renderer lines fire only on hand-crafted events today — NOT live-populated. Privacy note: the event docstring promises no content fields; `message` is gate prose already printed to stderr, but adding any free-text field to progression.jsonl needs architect/owner blessing.
- Pins: `test_f12_*` (2).

### F13 [LOW] — owned items done; F13.1 cross-owner (see F4 pattern)
- Done: SKILL monorepo `AMUSSIS_ROOT` paragraph + cli.md project-root paragraph (F13.2); SKILL Phase 3 names `--force-rescan --attest` hatch (F13.3).
- Not done: F13.1 did-you-mean for bare `amussis resolve` — no owned locus (parser dispatch in `cli.py`/`cli_support`, CLIContractWorker territory). Ledgered as cross-owner dependency: add alias or hint naming `plan resolve` at argparse error path.
- F13.4/F13.5/F13.7 excluded (F5/D-D deferred wave).

### Docsdrift residuals in owned files — DONE
- Install fallback `[full]`: verified already correct in this base (`docs/SKILL.md:394,396` quoted `"amussis[full] @ git+…"`), no change needed. Stale public-repo line: verified already fixed (`SKILL.md:392` "The repository is public…"). Remaining P2s applied: parallel-batch wave guidance now at the prepare call site with pointer to the limit (SKILL ~57); checkout-root qualifier on the upstream-fix test command (SKILL ~365); README scan exit-3 non-queue note (no supported code under scan path).
- Not owned / not touched: trust.md/ci.md rows, cli.md query.json row (already correct in base), SKILL zone/tiers (already correct), docsdrift P0/P1 rows owned by other workers.

## SKILL discipline
SKILL_VERSION 33 → **35** (34 was the pre-correction draft; 35 ships the F2 truth fix) (`amussis/app/skill_docs.py` + stamp), `make sync-docs` run, `test_bundled_sync.py` green (10 passed). **Collision flag**: ReviewImportWorker may also touch docs/SKILL.md — bump is +1 from my base; architect resolves at integration.

## Honesty correction (F2/SKILL) — reversed on verification
An earlier draft of this wave rewrote SKILL Phase 3 to claim focus unblocks resolves. Live guard execution (two-cluster fixture, `active_cluster=auto/b`, resolving `c`/`b`) proved the opposite: blocked=True both times. The paragraph was reverted to reorder-first truth (skill v35), the remedy line re-scoped, and this note records the correction rather than the claim.

## Files touched (worktree, uncommitted)
Code: `helpers/guardrails.py`, `resolve/queue_guard.py`, `resolve/cmd.py` (note= wiring), `next/render_support.py`, `next/queue_flow.py`, `plan/commit_log/dispatch.py`, `plan/triage/prompts/{stage_prompts.py,stage_prompts_instruction_shared.py,stage_prompts_validation.py}`, `plan/triage/stages/strategize.py`, `scan/reporting/agent_context.py`, `dev_workflow.py`.
Docs: `docs/SKILL.md` (+`amussis/data/global/SKILL.md` via sync), `reference/cli.md`, `README.md`, `CHANGELOG.md`, `amussis/app/skill_docs.py`.
Tests: new `tests/commands/test_agentux_convoy_pins.py` (21 pins); updated defect-pinning tests in `test_commit_log.py`, `test_agent_context_channels.py`, `test_scan_reporting_direct.py`, `test_next_helpers_direct.py`, `tests/security/test_exit_codes_end_to_end.py`.

## Gates
- `make lint typecheck arch ci-contracts`: green.
- Scoped suites (pins + guard/render/commit-log/guardrails/agent-context/strategist/fencing/dev-workflow/resolve/bundled-sync/security e2e): green.
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/`: **11452 passed**, 20 skipped; failures: (1) known pre-existing `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` (PIL/font, fails on main too — per contract, not mine); (2) F9 matrix row — fixed (above), re-run green. No count-semantics changes anywhere (queue counters untouched).

## Deferred / rejected
- F4 parser flag, F8 error-text/hints, F13.1 did-you-mean, F12 funnel message capture: cross-owner dependencies (explicit loci above) — architect to route.
- F1/F5/F13.7/D-D, F6.1/F6.2/status-target: per assignment, other waves/workers.
- SKILL_VERSION collision with ReviewImportWorker: flag above.
