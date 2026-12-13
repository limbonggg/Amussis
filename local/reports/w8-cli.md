# W8 CLI contract — delivery report (fix/cli-contract)

**Status: done (final-gate corrections applied).** All findings C1–C12 + agentux F6 machine-output items implemented, pinned, and verified. Not committed (architect integrates). This revision corrects four overclaims found by the final gate (see "Final-gate corrections" below); the guardrail-default change in `helpers/guardrails.py` was **reverted** as an ownership breach — C10 is now implemented only at owned call sites.

**Mechanism note:** one early false trail cost several turns — my pin module's `REPO_ROOT` was one `parents[]` short, so subprocess probes imported the main checkout instead of the worktree (Sentinel caught it). After the one-line fix, results below are the real worktree behavior. Pre-fix evidence was captured *before* the root fix as well as after; both runs are reported where they differ.

## Probe-by-probe disposition

| Finding | Pre-fix probe | Post-fix behavior | Pin |
|---|---|---|---|
| C1 [P0] BrokenPipe/ENOSPC traceback | `status --json >/dev/full` → traceback, rc 1, multi-line stderr | rc 1, exactly one stderr line (`Could not write output: …`), no traceback; stdout dup2'd to devnull so shutdown flush stays quiet | `TestC1BrokenPipe`, `TestC1Enospc` |
| C2 [P0] LockTimeoutError rewrapped to 1 | wrappers raised `CommandError("could not save…")` rc 1 | `LockTimeoutError` re-raised before `except OSError` at **all 15 locked-write sites**: `state_persistence` (×2), `plan/override/io`, `config.py` (×5), `exclude.py`, `directives.py` (×2), `suppress.py`, `plugins.py` trust/untrust, `zone_impl/operator_write.py`; taxonomy rc 3 preserved | `TestC2LockTimeout` (5 pins) |
| C12 [P1] dead stderr masks 2/3 → 1 | `--lang klingon … 2>/dev/full` → rc 1 (envelope said 2) | `emit_error`/`emit_warning`/`emit_interrupted` swallow dead-stderr failures; funnel preserves taxonomy exit; envelope on stdout intact. **Success-path hole found by final gate:** `plan resolve --json` with `stderr=/dev/full` exited 1 with empty stdout — the core query writer's `print(…, file=sys.stderr)` confirmation (and the app-layer warning twin) raised ENOSPC through the best-effort contract. Both writes now guarded (`_stderr_best_effort` / `contextlib.suppress`); prose replay guarded; pinned rc 0 + exactly one document | `TestC12DeadStderr` (3), `TestResolveJsonDocument::test_resolve_json_dead_stderr_keeps_document` |
| C3 [P1] `status --json` refusals emit no document | `--lang klingon status --json` → rc 2, stdout empty | both pre-gate refusals self-emit `_status_error_payload` exactly once (funnel stays gated off post-handler) | `TestC3StatusJsonRefusals` (2), updated `test_status_flag_contracts` |
| C4 [P1] machine `code` lies vs exit_code | `CommandError(exit_code=2).code == "failure"`; `--lang klingon next --format json` → `code:"failure", exit_code:2` | `CommandError.__init__` derives instance `code` from final exit code for failure-default classes (incl. `LangResolutionError`); bespoke subclasses keep category (`ScanQueueBlockedError(exit_code=9)` stays `blocked`); verdict shapes `code:"usage", exit_code:2` in all four builders; `config._usage_error` now returns `UsageError` | `TestC4CodeDerivation` (8) |
| C5 prepare no-files exit | rc 1 | no-files → `UsageError` rc 2; malformed packet stays `CommandError` rc 1 (split preserved) | `TestC5PrepareExitCodes` (2) |
| C6 argparse JSON exception | undocumented divergence | documented in `reference/cli.md` (argparse exception paragraph); no raw-argv sniffing added | probe: rc 2, stdout empty, usage on stderr |
| C7 bare invocation | bare `amussis` rc 0 help on stdout; bare `dev` rc 2 | bare top-level rc 2, help on **stderr**; `--help` still rc 0 stdout. **Corrected claim:** only bare `config`/`plugins`/`directives` exit 0; bare `plan`/`zone` dispatch to scan-gated views and refuse exit 3 unscanned (live-verified), bare `dev` exits 2 | `TestC7BareInvocation` (2), `TestBareGroupDefaults` (6) |
| C8 colorize stream | stderr sites gated on stdout | `stream=sys.stderr` at: `cli.py` exclusions (2) + checkout warning (3), `attestation._emit_warning` + example line, `query.QueryWriter` warning; `prepare` anchor warning also routed `file=sys.stderr` with stderr gating (C9 stream half) | `TestC8ColorizeStream` (3 spies) |
| C9 review `--format` ignored | prose on stdout rc 0 | non-coverage modes refuse `--format json` rc 2 naming `--coverage` **and emit the standard error document on stdout** (`document_emitted=True` self-emit, F6.2); coverage mode still honors it; prepare warning moved to stderr | `TestC9ReviewFormatRefusal` (7) |
| C10 guardrail stream | stdout pollution with `--output FILE` | `guardrails.py` is AgentUXWorker-owned and **untouched** (default stays `None`→stdout): owned call sites pass stderr when `output` set else stdout explicitly — `next/cmd.py`, `backlog/cmd.py` (mirror `show`). Terminal flows keep stdout via the preserved default | `TestC10GuardrailStreams` (3) |
| C11 dev workflow funnel | no refusal surface | `dev workflow --json` registered in `_wants_error_document` (handler_started-independent); `scaffold-lang` stays out | `TestC11DevWorkflowFunnel` (2) |
| UX-F6.1 resolve JSON | no flag (argparse rc 2) | `plan resolve --json` emits one document `{resolved, count, gate: null, next}` on stdout built from the inner flow's **actual outcome** (threaded ids — workflow-handled path included; never a stale query entry); prose replayed to stderr best-effort; refusals emit the standard error document, then raise | `TestResolveJsonDocument` (4) |
| UX-F6.2 review | (same as C9) | same fix + envelope | same pins |
| UX-F6.3 status target | no field; `next` narrative 85-vs-95 divergence owned by AgentUXWorker (`queue_flow.py`, out of scope) | `strict_target: {target, current, gap, state, warning}` in **both** `status --json` forms (by-language form computes from the aggregate strict + settings — live-verified `target 95.0, current 84.0, gap 11.0, state below`); `target_strict_score: 95` operator config → `target == 95.0` | `TestStatusTargetField` (2) |

## Pins (fail-pre / pass-post)

New module `amussis/tests/security/test_cli_contract_pins.py` — **52 tests**.

- Pre-fix (worktree imports, after REPO_ROOT correction): **34 failed / 8 passed** of the original 42 (passes are control pins: default codes, subclass categories, emit passthrough, terminal-mode unaffected, scaffold-json rejection).
- Post-fix: **52 passed** (42 original + 10 final-gate pins: C9 envelope, resolve dead-stderr, resolve workflow-handled, by-language target, bare-group defaults ×6).
- Existing pins updated because they asserted the defective behavior (declared):
  1. `test_review_process_guards_prepare_and_packets.py` — zero-files prepare `exit_code 1 → 2` (C5).
  2. `test_review_coverage_json_refusals.py` — `test_non_coverage_review_refusal_keeps_stdout_empty` → `…_emits_error_document`: asserts the standard error envelope instead of empty stdout (C3/C9 class).
  3. `test_status_flag_contracts.py` — unknown-lang JSON now asserts the error document instead of empty stdout (C3).
  4. `test_review_prepare_provenance_block.py` harness — returns stdout+stderr so the anchor warning assertion reads the channel it moved to (C9 stream).
- **Reverted incidental touches:** the first cut flipped `guardrails.py` defaults and pinned `stream=sys.stdout` at seven unowned call sites (`plan/cmd.py`, `plan/queue_render.py` ×3, `show/cmd.py`, `status/flow.py` ×2, `resolve/render.py`). All reverted clean (`git checkout`) after the final gate flagged the ownership breach; terminal placement is preserved by the helper's original `None`→stdout default, and C10 routing lives only at `next/cmd.py` + `backlog/cmd.py`.

## Gates

- `make lint` — pass. `make typecheck` — pass (610 files; `code` became an instance attribute to satisfy mypy — subclasses keep their class-level values as instance defaults). `make arch` — 3 kept. `make ci-contracts` — pass.
- Scoped suites post-correction: resolve/review/status/plan/next/backlog/config/cli + taxonomy/e2e/diagnostics/lock-taxonomy — **1,457 passed** (includes the 52-pin module). E2E exit codes 64 ✓ (earlier run, unchanged surface).
- Broad sweep **re-run after all final-gate fixes**: `.venv/bin/python -m pytest -q amussis/tests/` — **11,484 passed, 20 skipped, 1 failed**. The sole failure is `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` (PIL/font, Fedora host) — **verified pre-existing by running it at HEAD in a temp worktree: identical failure** (zero scorecard files in this diff). The earlier sweep (11,470p/5f) predated the stream/config fixes and is superseded by this run.

## Files touched (25 + 1 new)

Production: `amussis/cli.py`, `amussis/base/exception_sets.py`, `amussis/base/output/emit.py`, `amussis/base/search/query.py` (guarded stderr confirmations), `amussis/app/commands/{config.py, exclude.py, directives.py, suppress.py, plugins.py, backlog/cmd.py, next/cmd.py, status/cmd.py}`, `amussis/app/commands/helpers/{state_persistence.py, attestation.py, query.py}`, `amussis/app/commands/plan/override/{io.py, resolve_cmd.py}`, `amussis/app/commands/review/{cmd.py, prepare.py}`, `amussis/app/commands/zone_impl/operator_write.py`, `amussis/app/cli_support/{output_options.py, parser_groups_plan_impl_sections_annotations.py}`.
Docs: `reference/cli.md` (C6/C7 corrected claims/C9/F6 rows + broken-pipe/colour paragraphs), `CHANGELOG.md` `[Unreleased] ### Fixed`.
Tests: new pin module + 4 declared pin updates above.
Out-of-scope files respected: `next/queue_flow.py`, `next/render*.py`, **`helpers/guardrails.py` untouched** (AgentUXWorker-owned; the earlier default flip was reverted — see Final-gate corrections). `backlog/cmd.py` C10 routing is the one adjacent-file touch (same stream-mirror as owned `next/cmd.py`, declared here).

## Residual risk / notes for integration

- **SKILL_VERSION:** `docs/SKILL.md` untouched — no bump needed (my doc edits are in `reference/cli.md` only). No collision to flag.
- **UX-F6.1 `gate` field** is `null` on the success document (room reserved per the F6 shape; no gate blocks a *successful* resolve). Refusals carry the gate reason in the standard error document instead.
- **UX-F6.3(b)** (next narrative 85-vs-95 via missing `config` in `queue_flow.py`) remains AgentUXWorker's file; my status block uses the same resolver the terminal status uses, so the two surfaces now agree there.
- **C1 scope:** funnel + `emit_*` guarded; the ~1,700 bare `print()` sites still raise `BrokenPipeError` into the funnel handler (one line, rc 1) — that is the contracted funnel behavior, not per-site guards.
- **Color pins** spy at the `colorize` seam rather than asserting ANSI bytes through fake streams (the hermetic capture swaps `sys.stdout`/`sys.stderr` objects, which makes byte-level assertions harness-dependent).
- **C12 success-path scope:** dead stderr now cannot move exit codes on the probed surfaces (funnel emitters, resolve `--json` replay, core/app query confirmations). Other unguarded `print(file=sys.stderr)` sites on success paths elsewhere in the tree remain possible holes of the same class — the funnel's `except OSError` bounds their worst case to rc 1 + one line, but a per-site audit was out of this wave's scope.
- **Resolve document source:** `resolved` comes from the flow's actual outcome (query entry read only where `cmd_resolve` just wrote it — the entry carries the flow's own next-command derivation; if that best-effort write fails, `resolved` degrades to `[]` while `next` defaults — the mutation itself has already landed and the exit code stays 0).

## Final-gate corrections (this revision)

1. **Ownership:** reverted `guardrails.py` default flip + 7 unowned stream pins; C10 reimplemented at owned call sites only. Report's earlier "owned list" claim corrected.
2. **C12 hole on new surface:** dead-stderr resolve `--json` now rc 0 + one document (root cause: unguarded confirmation prints inside best-effort query writes, traced to `base/search/query.py:271`).
3. **Stale-query document:** resolve doc built from the threaded outcome; workflow-handled path synthesized from its own ids (pinned).
4. **Overclaims:** by-language `strict_target` now computed (was `null`); cli.md bare claims corrected to live truth (plan/zone rc 3 unscanned).
5. **C2 audit completed:** re-raises added at the remaining 6 locked-write sites (15 total, grep-verified), each now failing loudly at import if the class moves.
6. **Sweep freshness:** broad suite re-run post-fix (11,484p/1f, scorecard failure HEAD-verified pre-existing).
