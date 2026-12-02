# CLI reference

The `amussis` command surface: subcommands, streams, exit codes, and
machine-readable output. For scoring rules see [scoring](../docs/scoring.md);
for what the tool reads from a scanned repository see [trust](trust.md).

## Commands

| Command | What it does |
| --- | --- |
| `scan` | Run all detectors, update state, show the score diff |
| `status` | Full project dashboard: score, dimensions, progress, coaching |
| `next` | Show the next execution item from the living plan |
| `backlog` | Show broader backlog items not currently driving execution |
| `plan` | Living plan: generate, show, resolve, skip, cluster, triage |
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
| `directives` | View or set agent directives for phase transitions |
| `langs` | List language plugins with depth and tools |
| `dev` | Developer utilities for working on Amussis itself |
| `setup` | Install the bundled skill globally for an AI coding assistant |
| `update-skill` | Install or update the project-local skill document |

Run `amussis <command> --help` for that command's flags. `plan`, `config`,
`plugins`, `zone`, `directives`, and `dev` have subcommands; `review` exposes
its operations as mode flags (`--prepare`, `--import`, `--run-batches`, ...).

Global flags: `--lang LANG` selects a language, `--exclude PATTERN` adds a
path exclusion for this run (persisted operator exclusions also apply),
`--trust-plugins` loads `./.amussis/plugins/*.py` for this run only,
`--log-level` controls diagnostics, and `--version`/`-V` prints the version.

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
| `3` | Refused by a workflow or safety gate — well-formed, but not allowed yet (no scan yet on this project, unfinished execution queue, no supported code under the scan path, untrusted state layout) | Clear the named gate or repair the layout, then retry |
| `130` | Interrupted (SIGINT, `128 + 2`) | Treat as cancelled |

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

`127` is not a CLI exit code: it is a per-batch runner-status sentinel. The
review batch runner reports it (`RunnerStatus.LAUNCH_FAILED`) when it cannot
spawn the runner binary (`OSError` on `Popen`), and the failure report then
prints install guidance; `review` itself exits `1`, because that sentinel is
converted to a command error before it can reach the process exit. Read `127`
in runner output as "install the runner", and do not branch on it as a CLI
code: no `amussis` invocation exits with it.

Child processes never propagate: `review --run-batches --scan-after-import`
(and its siblings `--import-run` and `--external-submit`) runs a follow-up
scan as a child process and, if that child fails, exits `1`. The child's own
code stays out of this taxonomy — it is carried on the error's
`details.child_exit_code` and printed in the message — so a crashed follow-up
scan surfaces as `1`, not as the child's code.

`plan resolve` uses `3` for every gate refusal — triage not complete, no scan
this cycle, cluster guard, protected review item — so a script can branch on
the code alone. A malformed `--note` or `--attest`, an unknown pattern, or a
missing file is `2`. Neither `2` nor `3` means the command silently succeeded:
a script that only checks `== 0` will not mistake a refusal for a completed
resolve. The gate that blocked it is reported on **stderr**, so stdout stays
a clean payload — that is what lets `next --format json` emit nothing but its
JSON even while refusing. (`plan resolve` additionally prints the remedy on stdout
because its gate guidance is prose the human reads, not a machine payload.)

### Machine-readable output

| Surface | Output |
| --- | --- |
| `status --json` | Scores, per-dimension health, coverage, and scan metadata on stdout |
| `next --format json` | The current execution items and their primary commands |
| `backlog --format json` | The backlog items and their commands |
| `detect --json` | Findings from one detector |
| `show --output FILE` | JSON issue detail written to a file |
| `.amussis/query.json` | The latest payload, refreshed by commands that change state |

For `show`, `next`, and `backlog`, `--status` accepts `all`, `open`, `fixed`,
`auto_resolved`, `wontfix`, `deferred`, `triaged_out`, and `false_positive`.
These are persisted issue-state filters; `fixed`, `auto_resolved`, and `wontfix`
remain auditable rather than silently disappearing.

`next` and `backlog` also accept `--format md` and `--output FILE`. A refusal
in JSON mode is answered with one error document on stdout — `error.code`,
`error.exit_code`, `error.message`, `error.details` — and the human-readable
remedy on stderr, so a consumer never has to scrape prose.

## Related

- [Trust model](trust.md) — operator-scoped settings, zones, plugins.
- [CI usage](ci.md) — profiles, badge control, thresholds.
- [Agent interfaces](agents.md) — `setup` versus `update-skill`.
- [Changelog](../CHANGELOG.md) — user-visible behavior changes.
- [Agent workflow](../docs/SKILL.md) — the installed operating instructions.
