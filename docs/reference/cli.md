# CLI reference

The `amussis` command surface: subcommands, streams, exit codes, and
machine-readable output. For scoring rules see [scoring](../scoring.md);
for what the tool reads from a scanned repository see [trust](trust.md).

## Commands

| Command | What it does |
| --- | --- |
| `scan` | Run all detectors, update state, show the score diff (safe mid-queue: findings refresh, the cycle boundary fires when the queue drains) |
| `status` | Full project dashboard: score, dimensions, progress, coaching |
| `next` | Show the next execution item from the living plan |
| `backlog` | Show broader backlog items not currently driving execution |
| `plan` | Living plan: generate, show, resolve, skip, cluster, triage, apply (bulk payload), schema |
| `show` | Dig into issues by file, directory, detector, or ID |
| `tree` | Annotated codebase tree (text) |
| `viz` | Generate an interactive HTML treemap |
| `detect` | Run a single detector directly, bypassing state |
| `autofix` | Auto-fix mechanical issues |
| `suppress` | Permanently silence issues matching a pattern |
| `exclude` | Exclude paths from scanning entirely |
| `move` | Move a file or directory and update import references |
| `review` | Prepare or import holistic subjective review |
| `zone` | Show, set, clear, or adopt per-file zone classifications |
| `config` | Show, set, or unset project configuration |
| `plugins` | Inspect and manage which plugin files may execute |
| `langs` | List language plugins with depth and tools |
| `dev` | Developer utilities for working on Amussis itself |
| `export` | Export open findings as SARIF 2.1.0 for code-scanning tools |
| `gate` | Evaluate a policy-as-code quality gate against current project state (`--min-strict`, `--min-objective`, `--max-t1`, `--max-open`, `--max-coverage-warnings`, `--policy FILE`) |
| `trend` | Show historical score trends, velocity, and regression analytics (`--window N`) |
| `state` | Manage state storage backend (`migrate --to {sqlite,json}`, `stats`, `verify`). `migrate --to json` writes the JSON file and leaves `state.db` in place, still authoritative while it exists; `AMUSSIS_STATE_BACKEND=json` only forces the JSON mirror and does not deactivate the database, so remove or rename `state.db` to switch backends |
| `skill` | Install the bundled skill document into a harness skills directory (`install`), or print its package path (`path`) |

Run `amussis <command> --help` for that command's flags. `plan`, `config`,
`plugins`, `zone`, `state`, `dev`, and `skill` have subcommands; `review` exposes
its operations as mode flags (`--prepare`, `--import`, `--validate-import`, `--merge`, `--coverage`, `--init-key`, `--trust-dimensions`, `--untrust-dimensions`).

Global flags: `--lang LANG` selects a language, `--exclude PATTERN` adds a
path exclusion for this run (persisted operator exclusions also apply),
`--trust-plugins` loads `./.amussis/plugins/*.py` for this run only,
`--untrusted-project` treats the scanned project as untrusted for this run
(tool execution then needs an explicit capability grant),
`--allow-tool-execution CAPABILITY` grants one capability (repeatable:
`reads_project_config`, `executes_project_tool`, `executes_project_build`,
`network`, `cli`), `--log-level` controls diagnostics, and `--version`/`-V`
prints the version.

On `status`, an explicit `--lang LANG` narrows a multi-language state view
to that language's findings, per-language evidence, and recomputed scores;
the JSON envelope keeps its shape. A language inferred from persisted state
without an explicit `--lang` never scopes the dashboard. Unscoped status,
and an explicit `--lang` on legacy or otherwise unattributed state, keep the
whole-state view. `status --by-language` remains the separate whole-state
per-language view.

Project root: by default the current directory; set `AMUSSIS_ROOT=<project>`
to resolve the project root (and its `.amussis/` state) elsewhere — e.g.
running from a monorepo root against one sub-project. Without it, a scan
target outside the active root is refused with `AMUSSIS_ROOT=…` named as
the remedy. Scans are safe mid-queue: a plain scan refreshes findings
(merge, structural reconciliation, staleness) while lifecycle effects stay
deferred — no plan-start score is consumed and the phase does not advance —
because the cycle boundary fires only when the queue drains; a queue-empty
scan owns the transition. Provisional expiry is not a deferred lifecycle
effect: it runs on every genuine scan, deferred or not, and malformed
stamps fail closed to expired. `--force-rescan --attest "…"` is the attested cycle reset:
it ends the current cycle early, fires the boundary immediately, and
resets the plan-start score.

### Scan profiles

`scan --profile {objective,full,ci}` selects the queue and coverage shape.
The default invocation (omitting `--profile`) is `objective`: mechanical
findings are executable without initial-review/workflow/triage placeholders.
`objective` preserves the full mechanical detector set except optional slow
phases (`--skip-slow`); it does
not skip detectors merely because subjective review was not requested.
`full` additionally synthesizes subjective-review placeholders on queue
pages. `ci` applies objective presentation with slow phases disabled.

A subjective review can be requested directly with `review --prepare` on any
profile; it remains genuine imported review work, not a prerequisite for the
mechanical queue. Mechanical-first presentation does not erase review data.
Changing the presentation profile therefore does not rewrite detector
expectations or rescan provenance. A mid-cycle profile change takes effect at
the next cycle boundary: the boundary profile's queue shape (including `full`
review placeholders) keeps governing until the queue drains, while a first scan
with the new profile or a queue-empty scan takes effect immediately. Requests
already synthesized in `full` retain their canonical identity when hidden by
`objective`; they are not counted as findings resolved by the profile switch. A
separately deferred scan, when present, is cleared by an actual scan rather
than by changing presentation alone. Use `--profile full` only to see and work
the review placeholders.
In particular, an operator-requested `plan triage` remains available, while
automatic mid-cycle triage deferral/escalation is not bypassed by that manual
request.

## Output and exit codes

### Diagnostics and stdout

`--log-level {debug,info,warning,error}` (or `AMUSSIS_LOG_LEVEL`) controls how
much the tool says about itself. All of it goes to **stderr**; stdout carries
only the command's payload, so `amussis status --json | jq` stays valid no
matter how verbose the run is.

### Exit codes

Scripts should branch on these, not on the text of an error message. They mean
the same thing for every command — a command that runs a child process never
forwards the child's code (see the note below the table).

| Code | Meaning | What a script should do |
| --- | --- | --- |
| `0` | The command did what was asked | Continue |
| `1` | It ran and failed, for a reason you cannot fix by changing the invocation | Report the failure; do not retry blindly |
| `2` | The invocation or its input was wrong (bad flag, missing file, malformed payload) | Fix the input and retry |
| `3` | Refused by a workflow or safety gate — well-formed, but not allowed yet (no scan yet on this project, no supported code under the scan path, untrusted state layout, unreadable state document) | Clear the named gate or repair the layout, then retry |
| `130` | Interrupted (SIGINT, `128 + 2`) | Treat as cancelled |
| `141` | Broken pipe — stdout closed early, or stderr is a dead pipe when the command otherwise returns normally (`128 + 13`, shell convention) | Treat the output as truncated; rerun with output redirected to a writable file or terminal |
| `143` | Terminated by SIGTERM during a bounded child run (`128 + 15`, shell convention) | Treat as cancelled |

`2` and `3` carry the useful information: `2` is retryable after correcting
the call; `3` is not retryable until the named workflow gate or safety refusal
is cleared.

One `3` is not a workflow gate: `UntrustedStateDirectoryError` is the state
gate's pre-dispatch refusal (exit `3`) of a `.amussis` layout it cannot
verify: a link that could redirect a state write outside the project, a tree
over the verification budget (depth 32, 4096 directories, 100,000 entries),
or a tree it cannot read. Budget refusals name the exact exceeded limit, and
when an in-project link was followed to reach the offending entry the refusal
names that link as `via:`. Retrying unchanged will not clear it — repair the
state tree, then retry. Workflow-gate `3`s are the retryable kind.

`127` is not a CLI exit code, and neither is `124`: those numbers are the
shell's conventions for "command not found" and "timed out". A review follow-up scan
that cannot start or times out is a failure like any other and exits `1`;
never branch on `127` after an `amussis` invocation, because none exits with
it.

Child processes never propagate: `review --import issues.json
--scan-after-import` runs a follow-up scan as a child process and, if that
child fails, exits `1`. The child's own code stays out of this taxonomy — it
is carried on the error's `details.child_exit_code` and printed in the
message — so a crashed follow-up scan surfaces as `1`, not as the child's
code.

`--state FILE` is accepted before or after any `plan` action (including nested
actions such as `plan cluster ...`); both spellings select the same file.

`plan resolve` uses `3` for every gate refusal — triage not complete, no scan
this cycle, cluster guard, protected review item — so a script can branch on
the code alone. A malformed `--note` or `--attest`, an unknown pattern, or a
missing file is `2`. Neither `2` nor `3` means the command silently succeeded:
a script that only checks `== 0` will not mistake a refusal for a completed
resolve. The gate that blocked it is reported on **stderr**, so stdout stays
a clean payload — that is what lets `next --format json` emit nothing but its
JSON even while refusing. (`plan resolve` additionally prints the remedy on stdout
because its gate guidance is prose the human reads, not a machine payload.)

For `plan resolve`, an explicit `--verdict fixed|false_positive` requires
`--verdict-reason strict-is-corroborated` (alias `--reason`; the exact
snake-case spelling is also accepted). The change alone earns no
strict/verified credit: a covering scan must corroborate it. `auto_resolved`,
`file_deleted`, and `duplicate_of` names are reconciliation outcomes, not
free user-completion flags; malformed or unrecognized reasons are rejected
as input errors. Bulk `plan apply` rejects completion actions and verdict
fields; a corroboration reason cannot turn it into a completion door.

`plan apply` splits the same way: a malformed payload (bad
`schema_version`, unknown action or id, missing field, or a payload
over the published limits) is exit `2` with every violation named,
while a well-formed payload refused by a gate (synthetic id, protected
review item) is exit `3`. The payload is validated whole before
anything is written, and materialization runs in one state+plan
transaction — both documents save or neither does. Known ids come from
the plan document (`queue_order`, `skipped`, `deferred`, cluster
memberships): state-only ids are unknown, cluster-only ids are
queueable. `plan schema` publishes the limits, refusal catalog, and
known-id universe. `plan apply --dry-run` previews the same summary
with a `dry_run` marker and writes no state or plan; loading a legacy
or corrupt document may still preserve a pre-repair copy or consolidate
legacy state siblings. Applying completes nothing: the reconcile it
runs may regenerate auto-clusters, inject workflow synthetic items,
prune stale queue entries, and flip protected triage artifacts, but
completion authority stays with `plan resolve` / `plan skip
--permanent` / `plan reopen`.

### Machine-readable output

| Surface | Output |
| --- | --- |
| `status --json` | Scores, per-dimension health, coverage, and scan metadata on stdout |
| `next --format json` | The current execution items and their primary commands |
| `backlog --format json` | The backlog items and their commands |
| `plan queue --format json` | Execution queue items, scores, plan context, and filters on stdout |
| `detect --json` | Findings from one detector |
| `review --coverage --format json` | Self-reported review coverage per dimension, runner metadata, and scan metadata |
| `dev workflow --format json` (alias `--json`) | Per-cycle friction metrics: attempts/completions/retry ratios per stage, blocked-by-stage counts with the top blocker message, and the productive/bookkeeping ratio |
| `plan resolve --json` | The resolved issue ids, gate state, and next command |
| `plan schema` | The version-1 `plan apply` payload contract (`schema_version`, `actions`, `payload`, `action_fields`, `limits`, `known_ids`, `dry_run`, `refusals`, `exit_codes`); `--output FILE` writes it to a file instead of stdout |
| `plan apply` | The applied-action summary (count applied, per-action counts); `--dry-run` adds `dry_run: true` and writes no state or plan |
| `status --json` target | `strict_target: {target, current, gap, state, blocking_open, warning}` — the pass mark an agent polls; stop only when `state` is `at`/`above` AND `blocking_open` is `0` (a met target with blockers warns instead) |
| `status --json` score evidence | `score_evidence` reports complete measured checks `M` and verified detector coverage `K` as a 0–1 ratio. Missing declarations leave it `null`; partial/unconfirmed results never claim complete coverage |
| `show --json` / `show --output FILE` | JSON issue detail on stdout or written to a file |
| `export --format sarif` | SARIF 2.1.0 document with one result per open, unsuppressed finding; `--output FILE` writes it to a file instead of stdout |
| `gate --json` | Policy-as-code gate evaluation verdict, active thresholds, and violations |
| `trend --json` | Historical score series, velocity, and regression analytics over the requested window |
| `state stats --json` | Active state backend (`json` or `sqlite`), file sizes, and record counts |
| `langs --json` | Registered language plugins with integration tier (`deep`, `standard`, `adapter`) and tools |
| `skill install --json` | `{action, path, version, changed, scoring_changed}` — the installed target, whether the skill bytes were written, and whether the scoring reference was refreshed |
| `skill path --json` | `{action, path, version}` — the bundled skill document's package path |
| `.amussis/query.json` | The latest payload, rewritten by whichever payload-emitting command ran last: `scan`, `show`, `next`/`backlog` (every output mode), `status` (default terminal dashboard only; `status --json` and `status --by-language` do not), `review` prepare/import/merge, `autofix`, `suppress`, and `resolve apply`. `review --coverage` never writes it. Never treat it as stable across commands |

Commands with both spellings accept `--json` as an alias for `--format json`;
`plan resolve` and `skill` expose only `--json`.

For `show`, `next`, and `backlog`, `--status` accepts `all`, `open`, `fixed`,
`auto_resolved`, `wontfix`, `deferred`, `triaged_out`, `quarantined`, and
`false_positive`.
These are persisted issue-state filters; `fixed`, `auto_resolved`, and `wontfix`
remain auditable rather than silently disappearing.

`next` and `backlog` also accept `--format md` and `--output FILE`. A refusal
in JSON mode is answered with one error document on stdout — `error.code`,
`error.exit_code`, `error.message`, `error.details` — and the human-readable
remedy on stderr, so a consumer never has to scrape prose. This single-document
discipline also applies to `review --format json` refusals (including the
refusal of non-coverage modes), `plan resolve --json` refusals,
`plan queue --format json` refusals, `dev workflow --format json` refusals,
and `skill --json` refusals.
`status --json` answers refusals the same way, including its flag-combination
refusals (`--lang` with `--by-language`, an unknown `--lang`, an explicit
`--lang` absent from a language-attributed state) and handler-time
refusals such as an invalid `AMUSSIS_UNTRUSTED_PROJECT` value. `export
--format sarif`, `plan apply`, and `plan schema` keep their refusal prose on
stderr with empty stdout; `show --output FILE` writes its payload to the file.

**Argparse exception:** a *syntax* error that argparse rejects before any
command runs (an unknown flag, a missing required argument) never emits the
JSON envelope — exit `2` with usage text on stderr and empty stdout, on every
surface including the `--json` ones. No invocation was ever accepted, so there
is no document to refuse; branch on the exit code. For the JSON-output
commands that accept `--json` or `--format json`, the envelope covers every
refusal raised *after* argument parsing succeeds.

**Broken pipe / full disk:** when the payload channel itself fails, the exit
code follows the failure. A closed stdout (`BrokenPipeError`) exits `141`
(`128 + SIGPIPE`, shell convention) after flushing any healthy stdout and
silencing the dead streams so interpreter shutdown cannot emit a traceback or
a second error. A dead *stderr* pipe also exits `141` after flushing healthy
stdout when the command returns normally; a non-zero `SystemExit` already in
flight (for example `2` usage or `3` gate) is preserved, with stdout flushed
under that taxonomy code. A full disk (`ENOSPC`) or another non-pipe
stdout/payload write failure exits `1` with at most one stderr line naming the
dead destination; while a taxonomy `SystemExit` is already in flight, a
refusal-document or stdout flush failure keeps that code instead of forcing
`1`. Stderr diagnostic failures such as `ENOSPC` are swallowed by the
best-effort emitter: a normally successful return still exits `0`, and an
in-flight taxonomy code stays `2` or `3`. Neither path presents a half-written
document as success, and the taxonomy code and any stdout document still carry
the contract.

**Bare invocation:** `amussis` with no command prints help to **stderr** and
exits `2` (a missing required command is a usage error, like `amussis dev`
with no action). `amussis --help` still exits `0` on stdout. A few groups
have a documented default action instead — bare `config` and `plugins`
print their default view and exit `0`. Bare `plan` and bare
`zone` dispatch to their default views too, but those views require a
completed scan, so on an unscanned project they refuse with exit `3`
(no scan yet) rather than exiting `0` — the default action exists, the
scan gate fires first.

**Colour:** colour is gated on the stream the line is written to (stderr
lines look at stderr's TTY state, not stdout's). `NO_COLOR` (any value,
including empty) disables colour everywhere. `FORCE_COLOR`/`CLICOLOR_FORCE`
are not honoured.

### Review coverage

`amussis review --coverage` prints the coverage reviewers self-reported at
import time: per dimension, the packet's expected file count, how many files
the reviewer said they read, the overlap percentage, whether a real
(non-placeholder) assessment exists, and the import timestamp. The header
labels it self-reported — it is not proof that the files were opened or
understood. Expected evidence is joined only when the import payload named a
retained blind packet (normally `reviewed_packet.packet_sha256`, or trusted
provenance's `packet_sha256`). The join is content-addressed against the
immutable packets prepare leaves under `.amussis/review_packets/` — never
against `query.json`, which read-only commands rewrite — so a packet a later
prepare superseded still joins its own exact evidence, while an absent
identity, a malformed or conflicting one, or one naming no retained packet
records unknown expected evidence instead of measuring against the wrong
packet. The address binds exact bytes, not a prepare the operator ran:
`.amussis/` is input, not authority, so anyone who can write that directory —
including a repository that commits it into a clone — controls what a bare
SHA-256 joins; packet authenticity requires the operator-keyed HMAC described
in [trust](trust.md). A percentage appears only when the import recorded both
a positive expected count and the packet's evidence list; otherwise the
column shows `—`.
Runner metadata (per-batch model, token, and wall-time fields) is summarized as
one count line; `--format json` carries the full per-batch document plus
`scan_metadata`. Passing `--format json` to any other review mode is refused
with exit `2` (it publishes no document; `--coverage` is the only JSON mode).

The command is read-only: it never scans and never writes state, plan, or
`query.json`. Once project/language resolution succeeds, it exits `3` when
the project has no scan yet (an unsupported-language invocation is still a
pre-dispatch usage refusal), and exits `0` with an honest empty table
(`No coverage imports recorded yet.`) when scans exist but no review has
imported coverage — absence of imports is data, not a gate.

Review import trust flags: a bare `--import` applies issues only.
`--manual-override --attest "..."` applies provisional scores that expire on
the second scan after the import (the importing command's own
`--scan-after-import` follow-up does not count).
`--attested-external --attest "..."` applies durable scores when the payload
carries valid HMAC-anchored blind-packet provenance.
`--operator-attested --attest "..."` (substantive statement of at least 10
characters, not an unedited placeholder) applies durable scores on the operator's
explicit attestation alone, without verified provenance — the recovery
path for reviews prepared without `AMUSSIS_REVIEW_ANCHOR_KEY`; it conflicts
with `--manual-override`, `--attested-external` **and `--allow-partial`**
(operator-attested score imports require fully valid payloads, so a partial
import is a usage refusal), and the audit records the unverified provenance
reason. See [trust](trust.md).

### `config set` operator levers

Operator-scoped keys (`trust.md`) are deny-by-default in operator scope: a
repository-local `.amussis/config.json` cannot set them, and `config set`
writes them only to the operator's own configuration, never the project file.
The attestation-gated levers — including `allow_jscpd_npx`, which lets the
pinned `npx jscpd` fallback run when no installed `jscpd` resolves — require
`--attest "..."`; without a valid attestation the set is refused (exit `2`)
and nothing is written. The remaining operator-scoped keys are refused by name
in favour of their dedicated commands (`plugins trust`, `suppress`, `zone`).

## Related

- [Trust model](trust.md) — operator-scoped settings, zones, plugins.
- [CI usage](ci.md) — profiles, badge control, thresholds.
- [Changelog](../../CHANGELOG.md) — user-visible behavior changes.
- [Agent workflow](../SKILL.md) — the operating skill; copy it into your harness's skills directory.
