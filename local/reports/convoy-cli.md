# Convoy — CLI contract audit (exit codes, streams, `--json`, error taxonomy)

Scope: `reference/cli.md` taxonomy 0/1/2/3/130, `base/output/emit.py` (stdout=payload),
`base/exception_sets.py` (`CommandError` taxonomy), broken-pipe / EDQUOT, colorize/isatty.
Method: source read + live probes in `/tmp/amussis-cli-probe-*` fixtures (never repo root).
Baseline duplicate-avoidance: `bractea-v2-findings.md` D1 (anchor-key dead-end) noted, not re-filed.

## Verified-correct (do not re-fix)

- Success JSON is exactly one document for `status --json`, `next/backlog --format json`,
  `detect --json`, `review --coverage --format json`, `dev workflow --json` (probe: `json.loads` OK).
- No-scan refusals emit one `{"error":{code,exit_code,message,details}}` on stdout + remedy on
  stderr, exit 3 — for all five surfaces above.
- `next/backlog --output FILE`: stdout empty on success, confirmation on stderr; write failure
  → exit 1 + funnel document (JSON mode) / stderr only (terminal). `show --output` same shape.
- Argparse usage errors exit 2 to stderr, stdout empty. `--help`/`-h` exit 0 to stdout.
- Follow-up scan child codes never propagate as our exit (mapped to 1 + `details.child_exit_code`).

## Findings (severity, file:line, violation, correct contract)

### C1 [P0-major] BrokenPipeError / ENOSPC on stdout → raw traceback, exit 1
- `amussis/cli.py:645` funnel catches `CommandError`/`KeyboardInterrupt` only; `except Exception: raise`.
  `amussis/base/output/emit.py:61` `sys.stdout.write` unguarded. ~1,700 bare `print()` sites unguarded.
- Probe: `amussis show . | head -n 2` → `BrokenPipeError` traceback (`show/render.py:81`), PIPESTATUS `1 0`.
  Same for `status`, `langs`, `config show`, `next` (terminal). `status --json > /dev/full` → traceback
  at `emit.py:61`, rc 1 on stderr. (`plan`, `detect large`, JSON-to-`head -n 1` happened to fit buffers.)
- Contract: pipe-close/disk-full on payload write must exit 1 (or 0 for SIGPIPE-class early close per
  Unix convention — pick one, document it) with at most one stderr line, never a traceback. Fix belongs
  in the funnel (`except BrokenPipeError/OSError` → `emit_error`-style one-liner + `sys.exit(1)`,
  redirect stdout to devnull to silence interpreter shutdown flush) + `emit_*` guard. Note:
  `base/output/fallbacks.py:22` already documents this exact hazard for stderr writes — the payload
  side never got the same guard.

### C2 [P0-major] `LockTimeoutError`(3) rewrapped to exit 1 (`code=failure`) at transaction boundaries
- Taxonomy: `base/exception_sets.py:185` `LockTimeoutError` = `EXIT_BLOCKED`(3), `code="blocked"`;
  `base/file_lock.py:192` raises it after 30.0s (`engine/_state/persistence.py:785`, `_plan/persistence.py:108`).
  But `LockTimeoutError < TimeoutError < OSError`, so generic `except OSError` catches it first:
  `app/commands/plan/override/io.py:53` (`plan_state_transaction`), `app/commands/helpers/state_persistence.py:23,30`
  (`mutate_state_or_exit`, `save_config_or_exit`).
- Probe: held `plan.lock`, `amussis plan note <real-id> hello` → 30.5s, rc **1**, stderr
  `could not save plan/state transaction: Could not acquire plan lock within 30.0s…`, no traceback.
  Correct contract per `cli.md`: well-formed but blocked → **3**, retryable after holder releases.
  A wrapper branching on 3 never sees it. Fix: `except LockTimeoutError: raise` before `except OSError`
  in both wrappers (and audit `config.py:309,437,484,503,529` `except OSError → CommandError(...)` sites,
  which have the same shape for operator-config locks). Note: `translate_operator_config_error`
  (`helpers/operator_config.py:21`) itself is safe (catches only `OperatorConfigInTreeError`), but a
  `LockTimeoutError` raised inside its `with` block hits the caller's outer `except OSError` in
  `config.py` — verify one operator-config write path under a held lock before claiming rc 3 there.

### C3 [P1-major] `status --json` handler-time refusals emit NO document (funnel gated off)
- `amussis/cli.py:353-354`: status/next funnel document only when `not handler_started`.
  `app/commands/status/cmd.py:88-90` raises `UsageError` (`_refuse_flags_by_language_ignores`,
  `_refuse_unknown_explicit_lang`) *after* `handler_started=True` (`cli.py:613`) and never self-emits —
  unlike `_require_scan_inventory` (`cmd.py:135`, self-emits) which the gate comment assumes is the only handler-time path.
- Probe: `amussis --lang klingon status --json` → rc 2, stdout **empty**, stderr prose only.
  `amussis --lang python status --json --by-language` → rc 2, stdout empty. Same invocation class on
  `next/backlog/detect/review-coverage` correctly emits the envelope (funnel owns them).
  `next` self-emits for *all* handler-time `CommandError`s (`next/cmd.py:42`); status does not.
- Correct contract: exactly one JSON document on stdout for every `--json` refusal (per `cli.md`
  “A refusal in JSON mode is answered with one error document on stdout”), or status must self-emit
  in its two pre-gate refusals like it already does for scan-required/by-language-empty. The
  `handler_started` seam assumption (“handler-time refusals are the self-emitting ones”) is false for status.

### C4 [P1-major] Machine `code` lies vs `exit_code` (generic `CommandError(exit_code=…)` keeps `code="failure"`)
- `base/exception_sets.py:66-81`: `code` is a class var (`"failure"` on `CommandError`); passing
  `exit_code=` does not change it. Verified in-process: `CommandError("x", exit_code=2).code == "failure"`;
  `LangResolutionError("Unknown language…")` (`app/commands/helpers/lang.py:22,35`, inherits `CommandError`,
  sets no `code`) → `code="failure", exit_code=2`.
- Probe (JSON stdout document): `--lang klingon next/backlog/detect/review-coverage --format json`
  → `{"code":"failure","exit_code":2,…}`. A consumer branching on `error.code` (the documented machine
  field, `cli.md`) reads “failure / do-not-retry” for a fix-the-input usage error. Same class of bug in
  `app/commands/config.py:232` (`CommandError(..., exit_code=EXIT_USAGE)` for unknown keys — use `UsageError`),
  `app/commands/scan/cmd.py:405,411` (bare `exit_code=2`), plus every `CommandError(str(exc), exit_code=EXIT_USAGE)`
  site (move/detect/show/zone/etc. — exit code right, machine code wrong).
- Correct contract: `code` must derive from `exit_code` when overridden, or all usage sites must raise
  `UsageError`/`PacketValidationError` subclasses. Fix must land in `CommandError.__init__`
  (`exception_sets.py:76-81`, derive/map `code` from final `exit_code`) or in all four payload builders
  (`cli.py:374`, `next/output.py:417`, `status/cmd.py:166`, `review/coverage.py:46` — all read `exc.code`
  directly); a funnel-only remap in `_command_error_document` misses self-emitted documents
  (`next/cmd.py:39-43` emits before the funnel, gated out at `cli.py:355-356` once handler started).

### C5 [P1-moderate] `review --prepare` “no files found” exits 1, identical input class elsewhere exits 2
- `app/commands/review/prepare.py:90-104`: `ValueError` → `CommandError(msg, exit_code=1)` for both
  malformed-packet and `no files found at path … Nothing to review.` Probe: empty dir inside project →
  rc **1**, stderr-only. Compare `scan --path <missing>` → 2 (`scan/cmd.py:373`), `detect --path <missing>`
  → 2, `review --import <missing>` → 2. The prepare code’s own comment distinguishes the two sub-cases
  but assigns both 1. The no-files branch is pure user input (wrong `--path` set last scan, hint says so)
  → contract says **2**. The malformed-context branch plausibly stays 1 — split them.

### C6 [P2-moderate] Argparse usage errors never emit the JSON envelope (all `--json` surfaces)
- Probe: `status --json --bogus`, `next --format json --bogus`, `detect large --json --bogus`,
  `review --coverage --format json --bogus`, `dev workflow --json --bogus` → rc 2, stdout empty.
  Argparse exits before `args` exists (`cli.py:551-556` re-raises `SystemExit`), so the funnel cannot help.
- Severity note: arguably correct (no invocation was ever accepted; stderr usage text is the POSIX norm,
  and `jq` consumers already branch on rc=2). But it contradicts a strict reading of “a refusal in JSON
  mode is answered with one error document”. If kept, document the exception in `cli.md`; if fixed,
  needs raw-argv sniffing (the `_first_positional_command` helper at `cli.py:478` is prior art).
  `[INFERENCE]` on intent — flag as contract clarification, not silent divergence.

### C7 [P2-moderate] Inconsistent bare-invocation semantics across subcommand groups
- Probe: bare `amussis` / `--log-level debug` / `--exclude x` → rc **0**, help on stdout (`cli.py:557-559`
  `parser.print_help(); return`) — a missing required command succeeding is unusual; most CLIs exit 2.
  Bare `plan/config/zone/plugins/directives/plan triage/plan cluster` → rc 0 with real content (default actions).
  Bare `dev` → rc **2** (`dev_action` required, argparse). Same “no subcommand” shape, three behaviors.
  Pick one rule (content-default groups documented; `dev` should either show help rc 0/2 consistently,
  and bare top-level should be rc 2 with help on stderr, or document rc 0 explicitly).

### C8 [P2-minor] `colorize()` gated on wrong stream at stderr call sites (color lost/leaked by redirection)
- `base/output/colors.py:51` correctly gates on the passed `stream`, and documents the hazard.
  Violations (print to stderr, colorize with default stdout stream): `amussis/cli.py:102,107`
  (`_apply_persisted_exclusions`), `cli.py:268,276,283` (checkout warning),
  `app/commands/helpers/attestation.py:31,105`, `app/commands/helpers/query.py:30`.
  Effect: `amussis status --json >out` (stdout=pipe/file, stderr=TTY) drops stderr color;
  `cmd 2>log` (stdout=TTY, stderr=file) writes ANSI into the log. Correct pattern exists in-repo
  (`fallbacks.py:37,42` pass `stream=sys.stderr`). `NO_COLOR` itself is correct (any value incl. empty
  disables; `FORCE_COLOR`/`CLICOLOR_FORCE` ignored — acceptable, but undocumented).

### C9 [P2-minor] `--format json` silently ignored outside `--coverage` (`review`); warning on stdout
- `review --format json --merge` → rc 0, stdout prose `No review issues open.`; `review --json
  --validate-import <missing>` → rc 2, stdout empty (no envelope); `review --format json` (prepare) →
  rc 0 with the anchor-key WARNING printed to **stdout** (`prepare.py:111`). `cli.md` does say “The other
  review modes ignore `--format` and stay prose-only” — so behavior matches docs, but the help text
  (`parser_groups_admin_review.py:36` bare `--format` with no mode scoping, `core.py` `--coverage`
  help hints only) invites the mistake, and a warning about unusable scores on the payload stream is
  exactly the corruption class `emit_warning` exists to prevent. Either scope help (“only with
  --coverage”) or refuse `--format` on other modes (2). Warning → stderr regardless.

### C10 [P3-minor] Help/flag inconsistencies across the 20 commands
- `--lang` accepted after subcommand only for `scan` (`parser_groups.py:78` duplicate flag); on
  `status/next/detect/review` post-subcommand `--lang` → argparse rc 2 (global flag must precede
  command). Global `--lang` help copy is shared correctly (`_lang_option_help`), placement is not discoverable.
- `plan` help advertises `--output FILE` but `plan queue` routes guardrail advisories to stderr only
  when `--output` set (`queue_render.py:268`) while other plan views write advisories to stdout —
  inconsistent within one command family. [INFERENCE: by design (stdout is payload when file mode), but `show`
  does this correctly and universally via `stream=sys.stderr if opts.output_file` — plan default view has no machine surface, so stdout advisories are harmless; still worth one rule.]
- `guardrails.py:109,115,177`: `print_triage_guardrail_info`/`print_triage_state_line` default
  `stream=None` → **stdout** (“historical stdout default”). Callers in `next/backlog/status` correctly
  gate on terminal format, but any future JSON path reusing them inherits stdout pollution. Default
  should flip to stderr or require explicit stream. Concrete live variant: `next/cmd.py:65` and
  `backlog/cmd.py:43-44` print guardrails to stdout whenever `format=terminal`, without the
  `output_file` check that `show/cmd.py:148` and `plan/queue_render.py:268` apply — so
  `next/backlog --output FILE` (terminal format, payload in file, stdout contracted empty) with stale
  triage pollutes stdout. Fix: `stream=sys.stderr when opts.output_file`, mirroring `show`.

### C12 [P1-major] Dead stderr on refusal path masks taxonomy exit (2/3 → 1)
- `base/output/emit.py:73` (`emit_error`) and `:88` (`emit_warning`) are unguarded `print(..., file=sys.stderr)`,
  unlike `stderr_best_effort` (`fallbacks.py:22ff`) which exists precisely for this hazard. The CLI funnel
  (`cli.py:620ff`) calls `emit_error` *after* any `emit_document`, with no guard.
- Probe: `--lang klingon status --json 2>/dev/full` → rc **1** (contract: 2; stdout empty per C3).
  `--lang klingon next/detect --format json/--json 2>/dev/full` → envelope on stdout carries
  `"exit_code": 2` but process rc is **1**. Healthy-stderr control exits 2 with correct prose.
  Mechanism: `OSError(ENOSPC)` from `emit_error` escapes the `except CommandError` handler →
  `except Exception: raise` (`cli.py:645`) → interpreter rc 1 (traceback itself lands on dead stderr,
  invisible). Closed-pipe stderr (`2>&1 | head`) preserved rc 2 in probe (buffering luck, not a guarantee).
- Correct contract: swallow dead-stderr diagnostics (`emit_*` guarded like `stderr_best_effort`, or
  funnel `try/except OSError` around `emit_error`), preserve taxonomy exit code. Payload on stdout
  must survive a dead stderr; stderr prose is best-effort by definition.

### C11 [P3-minor] `dev workflow --json` has no refusal surface (not in funnel)
- `_wants_error_document` (`cli.py:305`) covers detect/backlog/status/next/review-coverage only.
  Probe: `dev workflow --json` success is clean JSON, but any handler-time failure would emit prose-only
  (untested failure mode exists? handler is read-only metrics; `load_plan` failure is swallowed at
  `dev_workflow.py:283`). Low risk today; add `dev` to the funnel when next touched.

## Positive confirmations (spot-checked, no action)

- Taxonomy classes themselves are sound and well-documented (`exception_sets.py` dual-inheritance
  notes for `LockTimeoutError`/`ForwardIncompatibleWriteRefused` are load-bearing and correct).
- `emit_document` serializes before writing (no half-documents); `emit_error`/`emit_warning` correctly
  pass `stream=sys.stderr` to colorize.
- SIGINT → 130 on stderr (pinned by e2e test); logging handler is stderr-only
  (`logging_setup.py:110`), `--log-level debug` tracebacks stay off stdout.
- `AMUSSIS_LOG_LEVEL=bogus` silently ignored → WARNING (documented in code, reasonable).

## Prioritized top-5

1. **C1** — Funnel-level BrokenPipe/ENOSPC handling (evidence: 5 commands traceback on `| head`).
2. **C2** — Stop rewrapping `LockTimeoutError` to rc 1 (live probe: 30.5s → rc 1, contract says 3).
3. **C12** — Dead stderr must not mask 2/3 → 1 (probe: envelope says 2, process exits 1).
4. **C3** — `status --json` handler-time refusals must emit the envelope (probe: empty stdout, rc 2).
5. **C4** — Machine `code` must match `exit_code` (probe: `code=failure, exit_code=2` documents; fix in `__init__`/all builders, not funnel only).
