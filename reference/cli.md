# CLI reference

The `amussis` command surface: subcommands, streams, exit codes, and
machine-readable output. For scoring rules see [scoring](../docs/scoring.md);
for what the tool reads from a scanned repository see [trust](trust.md).

## Commands

| Command | What it does |
| --- | --- |
| `scan` | Run all detectors, update state, show the score diff (safe mid-queue: findings refresh, the cycle boundary fires when the queue drains) |
| `status` | Full project dashboard: score, dimensions, progress, coaching |
| `check` | Certification gate: recompute evidence and exit `0` only when the target and active certification policy pass (`3` lists blockers) |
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
| `skill` | Install the bundled skill document into a harness skills directory (`install`), or print its package path (`path`) |

Run `amussis <command> --help` for that command's flags. `plan`, `config`,
`plugins`, `zone`, `dev`, and `skill` have subcommands; `review` exposes
its operations as mode flags (`--prepare`, `--import`, `--validate-import`, `--merge`, `--coverage`).

Global flags: `--lang LANG` selects a language, `--exclude PATTERN` adds a
path exclusion for this run (persisted operator exclusions also apply),
`--trust-plugins` loads `./.amussis/plugins/*.py` for this run only,
`--log-level` controls diagnostics, and `--version`/`-V` prints the version.

Project root: by default the current directory; set `AMUSSIS_ROOT=<project>`
to resolve the project root (and its `.amussis/` state) elsewhere — e.g.
running from a monorepo root against one sub-project. Without it, a scan
target outside the active root is refused with `AMUSSIS_ROOT=…` named as
the remedy. State belongs to the project root, not to `--path`: scanning
sibling projects from one monorepo root shares the wrong `.amussis/state.json`
unless the project root changes.

For one coherent multi-language project, `amussis scan --by-language` scans
every detected language into the one project state document (refusing `--lang`
and `--state`; exit `3` when no languages are detected). A plain single-language
scan discloses the other languages it left unscanned, and `amussis status
--by-language` reports per-language rows plus the whole-document aggregate
(refusing `--lang` and `--state` because it always covers the whole project
state).

Scans are safe mid-queue: a plain scan refreshes findings
(merge, structural reconciliation, staleness) while lifecycle
effects stay deferred — no plan-start score is consumed, the phase does
not advance, and deferred lifecycle effects wait — because the cycle
boundary fires only when the queue drains; a queue-empty scan owns the
transition. Provisional expiry is **not** deferred: it runs on every genuine
scan, deferred or not, and a malformed or zero expiry stamp fails closed to
expired. `--force-rescan --attest "…"` is the attested cycle reset:
it ends the current cycle early, fires the boundary immediately, and
resets the plan-start score.

### Scan profiles

`scan --profile {objective,full,ci}` selects the queue and coverage shape.
Every shipped language plugin defaults to `objective` when `--profile` is
omitted; the default invocation is mechanical-only and has no initial-review,
workflow, or triage placeholders. `objective` preserves the full mechanical
detector set except optional slow phases (`--skip-slow`); it does
not skip detectors merely because subjective review was not requested.
`full` additionally synthesizes subjective-review placeholders on queue
pages and does not run a review itself. `ci` applies objective presentation
with slow phases disabled; it is not a queue-gate bypass because there is no
mid-cycle scan queue gate.

A subjective review can be requested directly with `review --prepare` on any
profile; it remains genuine imported review work, not a prerequisite for the
mechanical queue. Mechanical-first presentation does not erase review data.
Changing the presentation profile therefore does not rewrite detector
expectations or rescan provenance. Requests already synthesized in `full`
retain their canonical identity when hidden by `objective`; they are not counted
as findings resolved by the profile switch. A separately deferred scan, when
present, is cleared by an actual scan rather than by changing presentation
alone. Use `--profile full` only to see and work the review placeholders.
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
| `3` | Refused by a workflow, certification, or safety gate — well-formed, but not allowed yet (unmet `amussis check`, no scan yet on this project, no supported code under the scan path, untrusted state layout) | Clear the named gate or repair the layout, then retry |
| `130` | Interrupted (SIGINT, `128 + 2`) | Treat as cancelled |

`2` and `3` carry the useful information: `2` is retryable after correcting
the call; `3` is not retryable until the named workflow gate, certification
blocker, or safety refusal is cleared. A `scan` that runs exits `0` regardless
of what it finds — findings and remaining queue items do not change its exit
code; scan exit `3` means no supported code under the scan path (or another
workflow/safety gate), never "issues found". `status` is a report and exits `0`
below target. `amussis check` is the failing gate: exit `0` when certification
passes, `3` when unmet.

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
the code alone. Triage stages are optional tools, but `plan resolve` enforces a
triage-current gate when new review findings have not been triaged. Clear it by
completing the queued triage stages, fast-tracking with
`amussis plan triage --confirm-existing --note "..." --strategy "same"
--confirmed "I reviewed the new issues and the existing plan still holds."`
(when a prior strategy and existing enriched cluster plan exist), or bypassing
this resolve with `--force-resolve --note "..." --confirm`. A malformed
`--note` or `--attest`, an unknown pattern, or a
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

### Certification gate

`amussis check [--state FILE] [--policy certified|mechanical-only]
[--format terminal|json] [--json]` is the failing gate. It recomputes measured
evidence from the persisted scan rather than trusting stored scores, then exits
`0` only when the target is met under the active policy and `3` when unmet with
the blockers and remedies listed. It is read-only and writes no state. Stored
scores in `.amussis/state.json` are never authority: tampering with them cannot
make an unmet gate pass.

The policy comes from `--policy`, otherwise from the operator-scoped
`certification_policy` configuration key (default `certified`). Under
`certified`, both mechanical and subjective evidence must be complete and
verified, verified review provenance means `verified_blind_packet` or
`trusted_internal` — `operator_attested_unverified` and `self_declared` are
never certified review evidence — and the work queue must be drained: any
work item whose status is `open` blocks certification with
`queue_not_drained` (details carry the open count and a bounded sample of
ids). Under `mechanical-only`, subjective blockers
move to `certification.advisory` and the result is labeled `mechanical-only`,
never `certified`; `mechanical-only` does not require a drained work queue. An
invalid `--policy` value is a usage error (exit `2`); an
invalid configured policy falls back to `certified` with a warning combined
into `strict_target.warning`. `check --json` / `--format json` emits one check
document with the same `strict_target` and `certification` fields
`status --json` exposes.

### Machine-readable output

| Surface | Output |
| --- | --- |
| `status --json` | Scores, per-dimension health, coverage, scan metadata, `strict_target`, and `certification` on stdout |
| `status --by-language --json` | Per-language rows, whole-document aggregate, and top-level `strict_target`/`certification` for the aggregate |
| `check --format json` (alias `--json`) | Certification verdict with `strict_target` (`met`, `certified`, `policy`, `blockers`), `certification`, and blocker/advisory detail |
| `next --format json` | The current execution items and their primary commands |
| `backlog --format json` | The backlog items and their commands |
| `plan queue --format json` | Execution queue items, scores, plan context, and filters on stdout |
| `detect --json` | Findings from one detector |
| `review --coverage --format json` | Self-reported review coverage per dimension, runner metadata, and scan metadata |
| `dev workflow --format json` (alias `--json`) | Per-cycle friction metrics: attempts/completions/retry ratios per stage, blocked-by-stage counts with the top blocker message, and the productive/bookkeeping ratio |
| `plan resolve --json` | The resolved issue ids, gate state, and next command |
| `plan schema` | The version-1 `plan apply` payload contract (`schema_version`, `actions`, `payload`, `action_fields`, `limits`, `known_ids`, `dry_run`, `refusals`, `exit_codes`); `--output FILE` writes it to a file instead of stdout |
| `plan apply` | The applied-action summary (count applied, per-action counts); `--dry-run` adds `dry_run: true` and writes no state or plan |
| `status --json` target | `strict_target: {target, current, gap, state, warning, met, certified, policy, blockers}`; top-level `certification` carries the policy verdict and advisory detail |
| `status --json` score evidence | `score_evidence` reports complete measured checks `M` and verified detector coverage `K` as a 0–1 ratio. Missing declarations leave it `null`; partial/unconfirmed results never claim complete coverage |
| `show --json` / `show --output FILE` | JSON issue detail on stdout or written to a file |
| `export --format sarif` | SARIF 2.1.0 document with one result per open, unsuppressed finding; `--output FILE` writes it to a file instead of stdout |
| `skill install --json` | `{action, path, version, changed}` — the installed target and whether bytes were written |
| `skill path --json` | `{action, path, version}` — the bundled skill document's package path |
| `.amussis/query.json` | The latest payload, refreshed by `status`/`next`/import and other payload-emitting commands (including read-only ones). `review --prepare` writes a sanitized snapshot, but the file is mutable and later commands can overwrite it with score-bearing payloads; reviewers use the immutable blind packet prepare prints, and provenance never joins to `query.json` |

Commands with both spellings accept `--json` as an alias for `--format json`;
`plan resolve` and `skill` expose only `--json`.

**Document outputs and `--output`:** `plan` document subcommands, `export`,
`next`, `backlog`, and `show` refuse to overwrite an existing `--output` file
with exit `2`, leaving the existing bytes untouched. Choose a different
filename or move the existing file aside; there is no `--force`. With
`--output` the file is the artifact and stdout stays empty. Generated artifacts
(`viz`, the scorecard badge) may still rewrite their own output.

`amussis skill install` writes `<skills-root>/amussis/SKILL.md`, prints the
resolved target path, and without `--path` picks the first existing directory
among `.agents/skills`, `.claude/skills`, `.omp/skills`, and `.codex/skills`
under the current working directory (creating `.agents/skills` if none exists);
`--path DIR` names the skills root directly. A target carrying the current
version stamp but different bytes is refreshed and repaired on install; a
foreign file or newer stamp is refused unless `--force` is passed. `skill path`
prints the bundled package copy's location and version, not the installed copy.

For `show`, `next`, and `backlog`, `--status` accepts `all`, `open`, `fixed`,
`auto_resolved`, `wontfix`, `deferred`, `triaged_out`, and `false_positive`.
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
refusals (`--lang` with `--by-language`, an unknown `--lang`) and handler-time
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

**Broken pipe / full disk:** when the payload channel itself fails (stdout
closed early, `ENOSPC`), the command exits `1` with at most one stderr line
naming the dead destination — never a traceback, and never a half-written
document presented as success. A dead *stderr* never changes any exit code:
diagnostics are best-effort, the taxonomy code and any stdout document carry
the contract.

**Bare invocation:** `amussis` with no command prints help to **stderr** and
exits `2` (a missing required command is a usage error, like `amussis dev`
with no action). `amussis --help` still exits `0` on stdout. A few groups
have a documented default action instead — bare `config` and `plugins` print
their default view and exit `0`. Bare `plan` and bare `zone` dispatch to their
default views too, but those views require a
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

Coverage is a self-reported hint, never proof that the files were opened,
read, or understood. Its sole behavioral consumer is the unreported-finding
quarantine gate: a full-sweep import whose per-dimension coverage meets the
gate may stamp an omitted finding fixed instead of quarantined. That
coverage-gated path stays separate from the explicit `--resolve-missing`
operator bypass and records automatic unverified `agent_import` provenance
counted as `auto_resolved`.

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
`--manual-override --attest "..."` applies provisional scores that expire at
the second scan after import (`scan_count + 2`): the importing command's own
`--scan-after-import` follow-up is scan `N+1` and does not expire them; scan
`N+2` does, with or without a follow-up. Provisional expiry runs on every
genuine scan, including mid-queue scans, and fails closed to expired when the
stamp is malformed or zero.

`--attested-external --attest "..."` applies durable verified scores only when
the payload carries valid blind-packet provenance: `blind: true`, a retained
blind packet matching `packet_sha256` with a valid `packet_hmac` under
`AMUSSIS_REVIEW_ANCHOR_KEY`, and a packet prepared with `--no-retrospective`
whose retrospective contract is present and false. Default `review --prepare`
enables retrospective mode and is not blind (history is stripped from the
blind packet, but the sanitized contract records it), so `--attested-external`
refuses that packet; re-prepare with `--no-retrospective`.
Its provenance label is `verified_blind_packet`.

`--operator-attested --attest "..."` is explicit unverified durable recovery
for a review prepared without the anchor key (or whose provenance cannot
verify): no provenance or HMAC check is enforced, `--attest` needs only to be
non-empty, and the provenance label is `operator_attested_unverified` — never
certified or independent evidence. It conflicts with `--manual-override`,
`--attested-external` **and `--allow-partial`** (operator-attested score
imports require fully valid payloads, so a partial import is a usage refusal),
and the audit records the unverified provenance reason. All `--attest` flags
are presence-only audit statements recorded verbatim: no magic phrase or
keyword requirement applies. Other provenance labels are `trusted_internal`,
`self_declared` (manual override, holistic, per-file), and `none` (issues only).
Reviewers read the immutably printed blind packet, never mutable
`query.json`. See [trust](trust.md).

Unreported-finding quarantine: when a covered dimension's re-import stops
reporting an existing holistic finding, the finding is held as `quarantined`
(not open, not resolved, no score credit) instead of being stamped fixed.
`--resolve-missing --attest "..."` is the explicit operator bypass that stamps
those findings fixed regardless of sweep or coverage. It requires a non-empty
`--attest`; a missing or empty attestation is a usage refusal (`2`) before any
state mutation. Each confirmed finding records unverified
`operator_resolve_missing` provenance — the attestation text, timestamp, and
`scan_verified: false` — and a note that the operator confirmed the omission
via `--resolve-missing`, never that a scan proved it fixed. It is counted as
`operator_resolved`, never `auto_resolved` or `agent_import`. Without
`--resolve-missing`, confirmation requires a full-sweep import whose
per-dimension coverage — self-reported by the reviewer payload, a heuristic
hint and never proof of reading — meets the gate; that coverage-gated path
stays separate and unverified (`agent_import`, counted `auto_resolved`).
Without either the finding stays quarantined. Re-reporting reopens it,
`plan reopen` restores it to open, and the import outcome lists quarantined
ids.

### `config set` operator levers

Operator-scoped keys (`trust.md`) are deny-by-default in operator scope: a
repository-local `.amussis/config.json` cannot set them, and `config set`
writes them only to the operator's own configuration, never the project file.
The attestation-gated levers — including `allow_jscpd_npx` (which lets the
pinned `npx jscpd` fallback run when no installed `jscpd` resolves),
`target_strict_score`, and `certification_policy` (default `certified`; set
`certified` or `mechanical-only`) — require a non-empty `--attest "..."`;
without it the set is refused (exit `2`) and nothing is written. Attestation is
presence-only: no magic phrase or minimum length applies, and the text is
recorded verbatim as an audit note. The remaining operator-scoped keys are
refused by name in favour of their dedicated commands (`plugins trust`,
`suppress`, `zone`).

## Related

- [Trust model](trust.md) — operator-scoped settings, zones, plugins.
- [CI usage](ci.md) — profiles, badge control, thresholds.
- [Changelog](../CHANGELOG.md) — user-visible behavior changes.
- [Agent workflow](../docs/SKILL.md) — the operating skill; copy it into your harness's skills directory.
