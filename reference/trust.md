# Trust model

Amussis scans code it did not write, including `.amussis/config.json` from the
repository under scan. That file is **input**, not authority. Thirteen settings
decide what the tool *does* rather than what it *reports*, so they are read
from the operator's own configuration and never from the scanned repository:

| Key | Why it is operator-scoped |
| --- | --- |
| `trust_plugins` | Authorises executing `./.amussis/plugins/*.py` — code from the repo |
| `trusted_plugins` | The path-to-sha256 pin map that grant is checked against |
| `exclude` | Decides which files are invisible to every detector |
| `target_strict_score` | Sets the strict-score target `amussis check` evaluates and `status` displays |
| `certification_policy` | Decides which certification standard `amussis check` applies (`certified` by default, or `mechanical-only`) |
| `badge_path` | Decides where a file gets written |
| `ignore` / `ignore_metadata` | Decide which findings leave a scoring channel |
| `zone_overrides` | Decides which detectors run for a path and which findings leave the score; each entry is scoped to the project root that recorded it |
| `bandit_skip_tests` | Suppresses security findings without ever reporting them |
| `large_files_threshold` | Decides whether a large-file finding is produced at all |
| `props_threshold` | Decides whether a bloated-interface finding is produced at all |
| `allow_jscpd_npx` | Decides whether the pinned `npx jscpd` fallback may run at all (deny by default) |

`bandit_skip_tests` and `allow_jscpd_npx` also participate in the detector
cache fingerprints: changing either invalidates cached security or boilerplate
results instead of replaying stale findings.

If a scanned repository sets any of them, they are ignored with a warning
naming the file and the keys.

## Stored state is input, not authority

`.amussis/state.json` is repository-writable input. Stored scores are never
authority. Stored scalar scores and any cached certification fields never
decide the gate: `amussis check` recomputes measured evidence from the state's
detector evidence before evaluating the target and policy, so editing a stored
score cannot turn an unmet gate into a pass. `amussis status` and
`status --json` are reports and exit `0` below target; they expose
`strict_target` (`target`, `current`, `gap`, `state`, `warning`, `met`,
`certified`, `policy`, `blockers`) and a `certification` object as data. Only
`amussis check` fails the gate: exit `0` when certification
passes, exit `3` when unmet with blockers, exit `2` for a bad invocation (such
as an invalid `--policy`).

Under the default `certified` policy, the target must be met and both mechanical
and subjective evidence must be complete and verified. Verified review
provenance means `verified_blind_packet` (`--attested-external`) or
`trusted_internal`; `operator_attested_unverified` and `self_declared` scores
may score, but are never certified review evidence. `certified` also requires
the work queue to be drained (`queue_not_drained` blocks while open work
items remain); `mechanical-only` does not. Under `mechanical-only`
(`--policy mechanical-only` or the configured `certification_policy`),
subjective blockers move to `certification.advisory` and the result is labeled
`mechanical-only`, never `certified`. An unreadable or invalid configured
policy falls back to `certified` with a warning combined into
`strict_target.warning`; an invalid `--policy` flag is a usage error (exit `2`).

## Where the operator configuration lives

The operator configuration lives outside the project — `%APPDATA%\amussis\config.json`
on Windows, `~/.config/amussis/config.json` elsewhere. `AMUSSIS_OPERATOR_CONFIG`
overrides the location. The file must stay outside the scanned tree: a file the
repository can write carries the repository's decisions, so Amussis refuses to
treat one as authority for code execution, exclusions, or the pass mark.

## Viewing a repository's attempts

`amussis config migrate --operator-scope` reports the keys a project file tries
to set; it does not accept them:

```bash
amussis config migrate --operator-scope         # report
amussis config migrate --operator-scope --yes   # report, and rewrite the project file
```

It refuses every one of those keys. Migration is a bulk copy of values the
repository chose, and you cannot attest to something you have not reviewed —
copying them would make the repository's decision a global one under your own
signature, with no attestation and no audit entry. Nothing reaches the operator
configuration from here, and each value stays in the project file as the record
of the attempt. `--yes` only controls whether that file is rewritten in place
(formatting normalised; no key is deleted), so without it the file is not
touched at all.

## Accepting a setting deliberately

After reviewing the repository, set the value yourself. The refusal prints the
same route for each key it names:

```bash
amussis plugins trust .amussis/plugins/foo.py      # trust_plugins, trusted_plugins
amussis suppress 'legacy/**' --attest "..."        # ignore, ignore_metadata
amussis exclude 'vendor/**' --attest "..."         # exclude
amussis zone set src/gen/models.py generated --attest "..."  # zone_overrides
amussis config set target_strict_score 95 --attest "..."
amussis config set badge_path svg/badge.svg --attest "..."
amussis config set bandit_skip_tests B104 --attest "..."
amussis config set large_files_threshold 1200 --attest "..."
amussis config set props_threshold 20 --attest "..."
amussis config set allow_jscpd_npx true --attest "..."
amussis config set certification_policy mechanical-only --attest "..."
```

Except for `plugins trust` — which records a sha256 pin, not an attested choice
— the attested routes above require only a **non-empty** `--attest` statement:
validation is presence-only, with no magic phrase, keyword, or minimum-length
requirement. The statement is recorded verbatim in the state's
`attestation_log` as an audit note, not proof, and it marks the project
`needs_rescan`. A scope change makes every score already on disk stale.
`config set` refuses six keys whose value only a dedicated command (or the
tools that change scope) can write honestly: `ignore`, `ignore_metadata`,
`zone_overrides`, `needs_rescan`, `trust_plugins` and `trusted_plugins`
(`needs_rescan` is managed by the scope-changing tools and clearing it by hand
would hide the stale-scores warning; the plugin keys must go through the
sha256-pinning `plugins trust`). `config unset`
likewise refuses `zone_overrides` (one bucket per project — remove entries per
file with `zone clear`) and `needs_rescan`. The route listed for each refused
key is its dedicated command, never the generic setter.

In the commands above, `--attest "..."` should describe the review you performed,
but only non-emptiness is enforced; any text, including junk, is accepted and
recorded verbatim. Write a real reason so the audit log says what happened.

## Zones

Zone overrides are operator-scoped but project-scoped in value. `amussis zone
set` records the current project's resolved root alongside each project-relative
path, so the same path in another repository is unaffected. Older flat entries
remain global and are labelled as such; move one deliberately with `amussis zone
adopt <file>` in its project, or remove one global entry with `amussis zone
clear --global <file>`. A moved or cloned checkout has a new project identity,
so re-run `zone set` there.

A zone value that removes findings from any detector or excludes the file from
scoring requires `--attest`. The set is derived from the zone policies (any
zone whose policy skips detectors or excludes the file from scoring), not a
fixed name list — today that is `config`, `generated`, `script`, `test` and
`vendor`, and a future detector-skipping zone joins it automatically. Note
`script` is scored but still finding-removing (it skips
coupling/single_use/orphaned/facade findings), so `zone set <f> script`
without `--attest` is refused.

## Plugins

Plugins are arbitrary Python from the scanned repository, so they only load when
the operator says so, by one of:

```bash
amussis --trust-plugins scan            # this run only
export AMUSSIS_TRUST_PLUGINS=1          # this shell only
amussis plugins trust .amussis/plugins  # approve these exact files
amussis plugins list                    # what is approved, and its status
amussis plugins untrust .amussis/plugins # revoke
```

Approval is per file and pinned by sha256, not by approving the directory's
future contents. A directory argument expands to the plugin files currently
present, each receiving its own pin; a newly added or changed file needs its
own approval. `untrust` accepts the same file-or-directory argument to remove
matching pins.

A directory-wide "yes" would mean "whatever bytes are here later," while the
repository controls those bytes: approve a helper today and a later commit
could otherwise swap it for something else that inherits the approval.
`plugins list` marks a pin as `CHANGED` when the file no longer matches, and a
changed file is skipped until you approve it again.

Trust is decided on resolved paths, so a symlink cannot redirect execution to a
file you never approved. When in doubt the answer is no: an unapproved plugin is
skipped with a warning naming the exact `plugins trust` command, never loaded
quietly.

## Repository build code executed by scans

Scanning a Rust workspace compiles and executes repository code, exactly
like running `cargo check` itself. Amussis runs `cargo clippy`, `cargo check`
and `cargo doc` at the workspace root; Cargo compiles and runs workspace
members' `build.rs` build scripts and proc-macro crates with your
privileges. `--no-deps` only skips *dependency* build scripts — it does not
make workspace code inert. The same class applies to repo-local tools a
detector intentionally runs from the project's own install
(`node_modules/.bin/knip`, `node_modules/.bin/tsc`): those are code the
project installed, executed as trusted code. Bare tool names (`cargo`,
`git`, `npx`, `jscpd`, `clang-tidy`, …) are never resolved from the scanned
tree: the *leading* executable token of each bare lookup goes through
`amussis.base.exec_resolution.resolve_tool_path`, which searches absolute
`PATH` entries outside the scan root only, on every platform. That scoping
covers the leading token only. No built-in adapter currently declares a shell
pipeline; a third-party tool spec that does still has its secondary pipeline
tokens looked up by the shell itself. `.cmd`/`.bat` shims (`npx.CMD`,
`tsc.CMD`) run through `cmd.exe`: both are shell/cmd-mediated execution,
governed by the operator's declared tool-execution consent
(`--allow-tool-execution`), not by the zero-consent inert path. The
`npx jscpd` fallback is pinned to an exact version (`jscpd@5.4.3`), never
the mutable registry latest. The TypeScript unused-declaration check
prefers the local `node_modules/.bin/tsc` and falls back to
`npx --no-install tsc`; likewise the JavaScript ESLint commands run as
`npx --no-install eslint …`. With `--no-install`, npx only ever runs a
tool that is already installed locally — it never downloads an unpinned
release during a scan, and a missing tool is reported unavailable instead.

`amussis scan` prints a preflight warning listing any `build.rs` files,
proc-macro crates (`[lib] proc-macro = true`), and `.cargo/config.toml`
under the scan path before tools run. It is a warning, not a consent gate:
treat a Rust workspace you would not `cargo check` as a workspace you
should not scan until you trust it. There is no implicit sandbox.

## Scoped tool-execution consent

`--untrusted-project` enables a separate, restrictive execution mode. Without
this flag, familiar trusted-tool execution and its preflight warnings remain
available. Shared execution and metadata-safety bounds apply in either mode.
The flag deliberately does not silently opt a normal scan out of language
detectors: every external tool must have an accurate capability declaration.
Missing or invalid declarations fail closed; an empty tuple means an
intentionally inert tool, not a missing declaration.

Grant only the capability classes needed by a particular invocation, with a
repeatable `--allow-tool-execution` flag:

| Capability | What the operator is consenting to |
| --- | --- |
| `reads_project_config` | Tool interpretation of dynamic configuration that can load or steer code |
| `executes_project_tool` | Execution of project-installed tools and their plugins |
| `executes_project_build` | Compilation/build evaluation, including project build scripts and macros |
| `network` | An explicitly declared registry/network fetch by the tool adapter |
| `cli` | A project-selected command wrapper, such as a Roslyn command template |

For example:

```bash
amussis scan --path . --untrusted-project \
  --allow-tool-execution reads_project_config \
  --allow-tool-execution executes_project_tool
```

Both flags are global scan options, are also accepted on applicable
`detect`/`autofix`/`review` operations, and can be placed at either global or
supported subcommand position. `AMUSSIS_UNTRUSTED_PROJECT` and
`AMUSSIS_ALLOW_TOOL_EXECUTION` (a comma-separated capability list) are the
operator-environment equivalents. Invalid booleans and unknown capabilities
are rejected. `.amussis/config.json` cannot supply this consent.

A refused tool was not spawned; consent probes themselves are also gated. The
result is explicitly reduced coverage (or a fixer refusal with its remedy), not
complete empty output that looks clean. A review follow-up child scan receives
only the consent already established by its operator-parent, both through
sanitized environment and explicit child arguments; it never grants additional
capabilities from repository data. Operator consent environment variables are
also inherited by other children in that process tree; an explicitly permitted
third-party tool that invokes Amussis again inherits the same grants. They do
not expand the original permissions and are never persisted, so grant only the
minimum needed for that invocation.

One detector shares its refusal token across flavours, stated plainly so
consumers do not over-read it: the Python `unused` detector records reduced
coverage with reason `tool_execution_refused` both when consent kept its
linters (ruff/pyflakes) from running and when neither linter is installed.
The flavours are distinguished by the record's `remediation` text — a
consent refusal names the exact `--allow-tool-execution` flag(s), a missing
install gives `pip install` advice — not by the token. Treat
`tool_execution_refused` alone as "no linter answered", never as proof that
consent was denied.

This is not a sandbox and does not prove a tool safe. It is an operator gate
around identified execution surfaces. In particular, a permitted build is
project code and may perform its own actions, including a network operation the
adapter did not initiate on its behalf.

## Execution and containment bounds

The leading executable token of a bare command is resolved outside the
scanned root on every platform; the resolver does not search project-local
executables. Secondary pipeline tokens and `.cmd`/`.bat` shims are
shell/cmd-mediated instead (see above) and execute only under the
operator's declared tool-execution consent. The bounded runner
applies environment scrubbing finally, rejects `shell=True`, applies per-call
and configured scan child-process deadlines, terminates the process group/tree
on timeout and on interrupt (`KeyboardInterrupt`/`BaseException` during a
wait, communicate, or drain: same tree termination with the scan root,
drain/writer threads joined, error re-raised, and cleanup failures never
mask the original interrupt; timeout behavior is unchanged), and
bounds both output streams while draining excess output. The
default retained prefix is 1 MiB **per stream**, not the whole child output;
inherently large outputs raise it per site to 16 MiB per stream (`git
ls-files` gitignore listings, bandit JSON, knip JSON), and the jscpd JSON
report file is read bounded at the same 16 MiB. Over the applicable cap the
result is still flagged truncated and degrades loudly (reduced coverage,
warning, or an unfiltered scan) — never parsed as a clean complete result,
and an oversize jscpd report is unmeasured, not clean. Truncation is carried
on the result separately from the exit status and must
not be parsed as complete output. A timeout raises a tool failure; it is not a
successful zero issue result. `AMUSSIS_SCAN_TIMEOUT_SECONDS` establishes the
shared scan deadline; child language scans inherit that same budget, while a
fresh top-level scan starts a new one.

Static-analysis review and fixers still require their declared capability gate;
stdin does not create an exception to bounded execution. File-based fixer
operations resolve scan-root containment before reading or writing requested
paths and reject escapes. These controls reduce accidental host impact; they
do not turn untrusted code into trusted code or replace meaningful operator
review. Timing, output caps and process-group cleanup are operational bounds,
not an OS sandbox: explicitly permitted project code can detach its own
processes, consume host resources, and act outside the scanner's controls.
A per-call timeout is optional when neither a call deadline nor the configured
scan deadline is supplied. Interrupt cleanup is integration-tested with a
real child and grandchild on POSIX (SIGINT delivered to the test process).
The Windows Ctrl-C claim is narrower, stated plainly: a Windows child runs
in its own process group and never receives console Ctrl-C; cleanup there
is parent-mediated — the parent's `KeyboardInterrupt` drives the `taskkill`
tree termination. Windows has no equivalent process-group SIGINT delivery
in the harness, so its interrupt path is covered by deterministic
fake-process unit tests asserting tree termination and re-raise, alongside
the `taskkill` timeout path.

SIGTERM cleanup (POSIX): a bounded-runner call executing on the main thread
installs a `SIGTERM` handler for the call's duration; SIGTERM routes
through the same interrupt cleanup (tree terminated, threads joined,
previous handler restored on every exit) and exits `128 + signum` (143 for
SIGTERM) — integration-tested with a real child and grandchild. Residuals,
stated plainly: calls from worker threads (detector pools) cannot install
a handler, so SIGTERM to the parent still orphans their own-session
children; and a SIGTERM landing inside `Popen` construction itself (child
forked, handle not yet returned to the runner) can likewise escape
cleanup. There is no SIGTERM handler path on Windows.

## Read-only Git observations

Repository discovery and history reads use bounded argv invocations with the
project-controlled `core.fsmonitor` extension disabled, hook execution and
the attributes file routed to the null device via `os.devnull` (`/dev/null`
on POSIX, `nul` on Windows), and `log.showSignature=false` so
commit-signature verification cannot invoke a repo-configured signing
program. Probes routed through the shared read-only helpers additionally
neutralize ambient git environment keys — probe-scoped, never a global
`GIT_*` strip: `GIT_CONFIG_PARAMETERS` is blanked, `GIT_CONFIG_GLOBAL`/
`GIT_CONFIG_SYSTEM` are redirected to the null device
with `GIT_CONFIG_NOSYSTEM=1`, `GIT_DIR`/`GIT_WORK_TREE` are removed
(git rejects their empty spelling as a path, so blanking would break
rather than unset them), and `GIT_NO_LAZY_FETCH=1` disables promisor lazy
fetch so a partial clone's `log` cannot fetch missing objects from the
repo-configured promisor remote (missing objects degrade the probe
instead). Direct callers that still pass a plain `build_child_env()`
env inherit the ambient keys; their `-c` argv overrides still apply.
Supported read-only probes are `rev-parse`, `log --name-only`,
`check-ignore`, `ls-files`, and narrowly scoped `config --get` display; they
also override `core.attributesFile` to the same null device to prevent
repository configuration from selecting a global attribute source. The `gh`
metadata probes (`gh repo view`, `gh pr edit`) are bounded the same way and
receive the same neutral configuration through the
`GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_n`/`GIT_CONFIG_VALUE_n` environment
overlay, covering git subprocesses `gh` spawns itself; the overlay mirrors
the `-c` probe keys and is not a sandbox for `gh`'s own configuration
handling.

Amussis deliberately does **not** run `git status`. That command can read
`.git/info/attributes`, whose clean/smudge filters may run repository-selected
commands; `--attr-source` does not override that file. Consequently
`has_uncommitted` can be `None` (not measured), rather than `True` or `False`,
and a stored review baseline compares HEAD when available but carries no
working-tree status hash. These metadata observations are advisory only: an
unmeasured status is not a clean status and is not itself a trust signal.
Autofix prints a general checkpoint reminder instead of executing a status
probe. Branch, repository root, commit history and recorded commit identifiers
remain observable through the other bounded reads. These safeguards concern
repository-provided configuration; operator configuration and trusted
executables outside the tree are not a sandboxed adversary.

## Review packets

`.amussis/review_packets/` lives inside the scanned tree, so like everything
else under `.amussis` it is **input**, not authority — and it can arrive with
the clone itself, because nothing stops a repository from committing that
directory. `review --prepare` writes two artifacts with different contracts:

- an immutable blind packet under `.amussis/review_packets/` with a unique
  stamped filename that no later prepare overwrites; prepare prints its path,
  SHA-256, and (when the anchor key is set) HMAC, and **reviewers read that
  printed packet only**;
- a sanitized `.amussis/query.json` snapshot for local convenience. It is
  mutable: later `status`, `next`, import, and other payload-emitting commands
  rewrite it — including with score-bearing payloads — so it is never the
  reviewer input or a provenance source.

The blind packet is an allowlist transform that strips score anchors at every
depth and does not persist the full score-carrying packet. It embeds only a
sanitized retrospective contract (the `retrospective` boolean plus its caps),
bound by the packet's SHA-256/HMAC. `review --prepare` enables retrospective
mode by default (historical issue context is stripped from the blind packet and
never persisted, while the sanitized contract records it), so the default
packet is **not blind** and `--attested-external` refuses it. Prepare with
`--no-retrospective` for a blind packet eligible for attested-external import;
a retained packet with a missing or malformed retrospective contract also fails
closed. The same rule applies to
a default prepare's `query.json`: it is not authority and not a blind packet.

A blind packet's SHA-256 is a content address over those retained
bytes: it binds an import's expected evidence to exactly the bytes that hash
to it, never to a prepare operation you actually ran. Anyone who can write
the directory — a local actor, or the repository under scan — can plant bytes
whose hash they control and name that hash as `reviewed_packet.packet_sha256`.

That defines what the unkeyed join is: self-reported coverage measured against
whatever retained bytes match the supplied hash. It keeps working as usual —
nothing degrades — but it is a self-reported heuristic hint, never evidence of
reading, understanding, or trust in the assessment, and it is not
cryptographically secure. Its sole behavioral consumer is the
unreported-finding quarantine heuristic: on a full-sweep import whose
per-dimension coverage meets the gate, an omitted finding may be stamped
fixed instead of quarantined. That coverage-gated auto-resolve is separate
from `--resolve-missing`, which requires an operator `--attest` and records
unverified `operator_resolve_missing` provenance (`scan_verified: false`,
counted as `operator_resolved`, never `auto_resolved` or `agent_import`).

When the harness needs packet authenticity, set `AMUSSIS_REVIEW_ANCHOR_KEY`
(at least 32 characters) in your own environment before running prepare — an
environment variable outside the scanned repository, so the tree cannot
supply it. Prepare then prints an HMAC alongside the SHA-256, and the import
carries it as `provenance.packet_hmac` (or `reviewed_packet.packet_hmac`).
The importer recomputes the HMAC over the exact retained packet bytes with
your key — it never reads the `.hmac` sidecar or anything else the tree
controls — and joins only when the digest verifies. A mismatching HMAC, or
any HMAC while the key is unset at import time, degrades to the same honest
unknown with a warning instead of joining. When no HMAC is supplied the join
proceeds on the content address alone, exactly as in the unkeyed mode above —
setting the key does not enforce it. That content-address join is the same
self-reported coverage hint — the quarantine heuristic's gate input, never
proof of reading — and it does not make an import trusted.

`--attested-external` additionally requires all of: valid blind-packet
provenance (`kind`, `blind: true`, and a runner token), a retained blind packet
matching `packet_sha256` with a valid `packet_hmac` under
`AMUSSIS_REVIEW_ANCHOR_KEY`, and a retained blind packet prepared with
`--no-retrospective` whose retrospective contract is present and `false`. Its
`--attest` statement is presence-only (non-empty), recorded verbatim as an
audit note. Attested imports succeed with provenance label
`verified_blind_packet`; trusted internal imports use `trusted_internal`.
Operator-attested recovery is `operator_attested_unverified`, explicit
self-declared overrides are `self_declared`, and issues-only imports are `none`.
`--resolve-missing` is not a score trust mode: its required `--attest` is
recorded on each resolved finding as unverified `operator_resolve_missing`
provenance (attestation text, timestamp, `scan_verified: false`) and counted
as `operator_resolved`, never `auto_resolved` or `agent_import`.
No automatic target-match reset exists: a fresh assessment replaces the stored
one and is scored as written. Use `amussis scan --reset-subjective` explicitly
when you want to clear resettable subjective assessments (dimensions with
`reset_on_scan: false` survive).

While the key is set, amussis itself holds it in the parent process
environment, and every child it spawns for tooling through the
`subprocess` APIs it uses (`run`, `Popen`, `check_output`, `check_call`,
`call`, `getoutput`, `getstatusoutput` — direct, aliased,
injected-runner, `getattr(subprocess, …)`, and literal-collection
subscript forms alike) gets an environment scrubbed of the key — the strip
applies after any caller-supplied overrides and matches the name under
any casing.
A test-suite AST guard enforces this over the production modules: each
such spawn's `env` must provably come from `build_child_env`, judged on
the final effective value when a `**kwargs` dict's `env` is overwritten
in the same frame — a conditional (branch, loop, short-circuit,
ternary, walrus-in-a-conditional-operand, comprehension-element, or
lambda-body) overwrite, a loop-carried overwrite placed after the spawn
inside the same loop or comprehension (header writes included; it
runs before the next iteration), an unpack
placed after a literal `env` entry, a dict key the
guard cannot prove is a harmless literal (a concatenated or
variable key may be `"env"` at runtime), an overwrite arriving through any
positional, `env=`, or `**` source of an `update` (or of the spawn call
itself; a positional env argument is never credited), a mutation of
the shared dict through an aliased name or the original name after
an alias was taken (`alias = options; options["env"] = ...`), a
rebinding through an unpacking assignment or a `with ... as` target,
or an env-removing mutation (`del`, `pop`/`setdefault` with any key the
guard cannot prove harmless once the whole frame — loop rebinding
of the key included — has been seen, `popitem`, `|=`, `clear`, a
subscript `|=` or `del` (or the equivalent `__setitem__`/`__delitem__`
calls) under any key it cannot prove harmless, or a mutation of the
env dict itself) cannot hide behind an earlier scrubbed write,
and cannot rescue an unscrubbed one. A second AST guard (spawn
allowlist) fails any *direct* spawn call — `subprocess.*`,
`os.system`/`os.popen`/`os.spawn*`/`os.posix_spawn*`/`os.exec*`, and
`asyncio.create_subprocess_*`, aliases and `getattr` forms included — in
any production module except the bounded runner
(`amussis.base.process_runner`), the only module permitted to spawn directly; a direct `subprocess.run(..., env=build_child_env())` elsewhere
still fails, because scrubbing is necessary but not sufficient. That
guard is narrower than "every child", stated
plainly: it follows a frame's own bindings and the alias forms above
(including computed callables provable from literal collections and
non-literal `getattr` reads), so a spawn reached through an opaque
factory-returned callable is outside what it proves. Both guards fail
closed instead: a spawn-module star import (`from subprocess/os/asyncio
import *`) is itself a violation, and a production file that fails to
parse (or cannot be read/decoded) is reported unparseable rather than
yielding no findings. It tracks a frame's own
bindings and mutations only: a dict handed to another function that
mutates it, reached through a container element holding it, or
mutated through a computed callable (such as a `getattr`-selected
method) is not followed, so a spawn after such a mutation is
outside what the guard proves. On Linux the parent
additionally marks itself non-dumpable at startup
(`prctl(PR_SET_DUMPABLE, 0)`), closing the readback channel a same-user
child otherwise has via `/proc/<pid>/environ`; the guard is the parent's
own flag (the child's dumpable state is irrelevant — `execve` resets it),
and root bypasses dumpable restrictions, so single-user-root surfaces are
out of scope. macOS has no `/proc`, and the `ps eww` class of parent
environment exposure is not covered there: the same-user boundary is
best-effort, stated plainly rather than implied.

None of this makes the HMAC mandatory. Scoring, the planning queue, and
assessment trust never consume coverage — the sole exception is the
unreported-finding quarantine gate, which uses a full sweep's self-reported
per-dimension coverage as a heuristic to decide fixed versus quarantined —
and none of that behavior changes: the key exists for harnesses that need
to know the reviewed packet is one prepare actually produced. The explicit
`--resolve-missing --attest "..."` bypass never uses coverage: it records
unverified operator provenance (`operator_resolve_missing`, `scan_verified:
false`, counted as `operator_resolved`, never `auto_resolved` or
`agent_import`).

## Operator-attested recovery for unsigned batches

`amussis review --import issues.json --operator-attested --attest "..."` is
the explicit **unverified** durable recovery path for a blind review prepared
without `AMUSSIS_REVIEW_ANCHOR_KEY` (or whose provenance otherwise cannot
verify). `--attested-external` can never accept such a packet; the
operator-attested import instead applies the scores durably on the operator's
statement alone. It never verifies provenance, HMAC, or the self-reported
runner, and `--attest` needs only to be non-empty — validation is presence-only,
with no magic phrase or keyword requirement; the statement is recorded verbatim
as an audit note. The import audit keeps mode `operator_attested` with
provenance label `operator_attested_unverified` distinct from every HMAC-verified
mode and records the unverified provenance reason verbatim, so the basis stays
visible: no evidence beyond the operator's own vouching. It is never certified
or independent evidence, and `amussis check` under the default `certified`
policy does not treat operator-attested subjective scores as verified review
provenance.

These scores are durable, not provisional like `--manual-override` — a later
scan does not reset them — and `--operator-attested` conflicts with
`--manual-override`, `--attested-external` **and `--allow-partial`**
(operator-attested score imports require fully valid payloads; combining it
with `--allow-partial` is a usage refusal). It is a recovery path, not the
default: set `AMUSSIS_REVIEW_ANCHOR_KEY` (32+ characters) before prepare
whenever you can, so the anchored path can verify the packet cryptographically
instead of taking the operator's word for it.

## Related

- [CLI reference](cli.md) — streams, exit codes, JSON output.
- [CI usage](ci.md) — profiles and badge control.
- [Scoring](../docs/scoring.md) — how the strict score treats wontfix and
  resolved findings.
