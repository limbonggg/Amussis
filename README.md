# Amussis - an agent harness to make your codebase 🤌

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Amussis gives your AI coding agent the tools to identify, understand, and systematically improve codebase quality. It combines mechanical detection (dead code, duplication, complexity) with subjective LLM review (naming, abstractions, module boundaries), then works through a prioritized fix loop. State persists across scans so it chips away over multiple sessions, and the scoring is designed to resist gaming.

This is a fresh, pre-release snapshot of the Amussis codebase, published from source only. There is no PyPI distribution and no upgrade path from earlier releases: install it from this repository (see [Install](#install) and the agent prompt below), and treat the first scan of a project as a clean start.

> **Pre-release access.** Amussis is preparing for a public launch. Until the
> repository is publicly readable, cloning or installing from it may require
> access permission; after launch, the commands below need no authentication.

<img src="assets/explained.png" width="100%">

The score gives your agent a north-star, and the tooling helps it plan, execute, and resolve issues until it hits your target — with a lot of tricks to keep it on track. A score above 98 should correlate with a codebase a seasoned engineer would call beautiful.

Each scan also writes a scorecard image for your GitHub profile or README — `scorecard.png` by default, configurable with `--badge-path` (or `AMUSSIS_BADGE_PATH`), and skippable with `--no-badge`.

Currently supports 31 languages — full plugin depth for TypeScript, Python, C#, C++, Dart, GDScript, Go, and Rust; generic linter support for the other 23, with tree-sitter parsing wherever a grammar exists (SCSS is linter-only, via stylelint). That includes Ruby, Java, Kotlin, Lua, Luau, and SCSS. The full list, with each language's depth, is `amussis langs`. For C++ projects, `compile_commands.json` is the primary analysis path and `Makefile` repositories fall back to best-effort local include scanning.

## For your agent's consideration...

Paste this prompt into your agent:

```
I want you to improve the quality of this codebase. To do this, install and run amussis.
Run ALL of the following (requires Python 3.11+):

pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
amussis update-skill claude    # installs the full workflow guide — pick yours: amp, claude, codex, cursor, copilot, windsurf, gemini, hermes, droid, opencode, qwen, rovodev

Add .amussis/ to your .gitignore — it contains local state that shouldn't be committed.

Before scanning, check for directories that should be excluded (vendor, build output,
generated code, worktrees, etc.) and exclude obvious ones with `amussis exclude <path> --attest "I reviewed <path>; not gaming the score"`.
Share any questionable candidates with me before excluding.

An exclusion pattern is one of two things:

- **a name** — no `/` — matching a directory or file at any depth: `vendor`
  hides `vendor/`, `src/vendor/`, and everything under them;
- **a path** — containing `/` — anchored at the project root: `src/vendor`
  hides only that one directory.

`./vendor`, `vendor/`, and `vendor` are the same pattern; `*` globs work
per path component, and per whole path when the pattern contains a separator
(`Wan2GP/**`).

amussis scan --path .
amussis next

--path is the directory to scan (use "." for the whole project, or "src/" etc).

Your goal is to get the strict score as high as possible. The scoring resists gaming — the
only way to improve it is to actually make the code better.

THE LOOP: run `next`. It is the execution queue from the living plan, not the whole backlog.
It tells you what to fix now, which file, and the resolve command to run when done.
Fix it, resolve it, run `next` again. Over and over. This is your main job.

Use `amussis backlog` only when you need to inspect broader open work that is not currently
driving execution.

Don't be lazy. Large refactors and small detailed fixes — do both with equal energy. No task
is too big or too small. Fix things properly, not minimally.

Use `plan` / `plan queue` to reorder priorities or cluster related issues. Rescan periodically.
The scan output includes agent instructions — follow them, don't substitute your own analysis.
```

## Install

Amussis is installed from source; there is no package index release. Requires Python 3.11+.

```bash
git clone https://github.com/limbonggg/Amussis.git
cd Amussis
python -m venv .venv
. .venv/bin/activate
pip install -e ".[full]"
```

For a one-off run without cloning, `uvx` can install and launch the same source tree (it uses the same Git access):

```bash
uvx --from git+https://github.com/limbonggg/Amussis.git amussis --help
```

## Skill installation scope

`amussis update-skill <interface>` installs or updates a **project-local**
document beneath the current directory (or `AMUSSIS_ROOT` if set). Run it
from your project root, not the directory containing an executable. For Copilot,
the target is `.github/copilot-instructions.md`.

For a **personal** skill shared across projects, use the bundled installer:

```bash
amussis setup --interface copilot
```

This installs `~/.copilot/skills/amussis/SKILL.md`. In WSL, `~` is the Linux
user's home; a working directory under `/mnt/c` does not select a Windows
Copilot installation. No platform inference from the working directory is needed.
Run `/skills reload` in an existing Copilot CLI session to load the new skill.
Re-run `setup` after upgrading Amussis to update bundled personal skills.

## Monorepos and multi-project directories

If your workspace contains multiple programs (e.g., a frontend and backend in sibling directories), scan each one separately with `--path`:

```bash
amussis --lang typescript scan --path ./frontend
amussis --lang python scan --path ./backend
```

Scanning the parent directory that contains both will mix state and path context across unrelated codebases, producing unreliable results. Each `--path` target should be a single coherent project. Amussis maintains separate state per language, so you can scan a TypeScript frontend and a Python backend from the same workspace without conflict — just target them individually.

## CI

Amussis works best in CI as a full-codebase health gate, not as a diff-only linter. Run the CI profile against the same coherent project path you scan locally:

```bash
amussis scan --path . --profile ci --no-badge
amussis status --json
```

`--profile ci` skips slow and subjective phases and bypasses the mid-cycle scan queue gate so a CI job can collect a fresh mechanical snapshot. Use `status --json` if you want a script to read the strict/objective scores and enforce your own threshold.

On constrained Java CI runners, the PMD detector defaults to `--threads 0` to avoid worker-thread fanout. Set `AMUSSIS_PMD_THREADS` to a PMD thread value such as `2` or `0.5C` if you want more throughput.

Minimal GitHub Actions example, run inside this repository. `actions/checkout` already has the source, so no Git credential is passed to `pip`:

```yaml
name: amussis

on:
  pull_request:
  push:
    branches: [main]

jobs:
  health:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install -e ".[full]"
      - run: amussis scan --path . --profile ci --no-badge
      - run: amussis status --json
```

Until public launch, using Amussis from another repository's workflow needs explicit credentials for that job (the checkout credential is not available to `pip`): configure a read-only deploy key, GitHub App installation token, or credential helper first, and pin the source ref (for example `git+https://github.com/limbonggg/Amussis.git@<commit>`). Never put a long-lived token in YAML or in the URL. After launch, a plain `pip install` of the public URL needs none of this.

For monorepos, run one job or matrix entry per project path instead of scanning the workspace root. True incremental or diff-only scanning is not the supported model yet; compare full-codebase results across runs or enforce a project-level threshold.

### Exit codes

Scripts should branch on these, not on the text of an error message. They mean
the same thing for every command — a command that runs a child process never
forwards the child's code (see the note below the table).

| Code | Meaning | What a script should do |
| --- | --- | --- |
| `0` | The command did what was asked | Continue |
| `1` | It ran and failed, for a reason you cannot fix by changing the invocation | Report the failure; do not retry blindly |
| `2` | The invocation or its input was wrong (bad flag, missing file, malformed payload) | Fix the input and retry |
| `3` | Refused by a workflow or safety gate — well-formed, but not allowed yet (no scan yet on this project, unfinished execution queue, stale review, no supported code under the scan path, untrusted state layout) | Clear the named gate or repair the layout, then retry |
| `130` | Interrupted (SIGINT, `128 + 2`) | Treat as cancelled |

`2` and `3` carry the useful information: `2` is retryable after correcting the
call; `3` is not retryable until the named workflow gate or safety refusal is
cleared.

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
`details.child_exit_code` and printed in the message — so a follow-up scan
timeout surfaces as `1`, not `124`.

`plan resolve` uses `3` for every gate refusal — triage not complete, no scan
this cycle, cluster guard, protected review item — so a script can branch on the
code alone. A malformed `--note`, an unknown pattern, or a missing file is `2`.
Neither `2` nor `3` means the command silently succeeded: a script that only
checks `== 0` will not mistake a refusal for a completed resolve. The gate that
blocked it is reported on **stderr**, so stdout stays a clean payload — that is
what lets `next --format json` emit nothing but its JSON even while refusing.
(`plan resolve` additionally prints the remedy on stdout because its gate
guidance is prose the human reads, not a machine payload.)

### Diagnostics and stdout

`--log-level {debug,info,warning,error}` (or `AMUSSIS_LOG_LEVEL`) controls how
much the tool says about itself. All of it goes to **stderr**; stdout carries
only the command's payload, so `amussis status --json | jq` stays valid no
matter how verbose the run is.

## Trust model

Amussis scans code it did not write, including `.amussis/config.json` from
the repository under scan. That file is **input**, not authority. Eleven settings
decide what the tool *does* rather than what it *reports*, and they are therefore
read from the operator's own configuration and never from the scanned repo:

| Key | Why it is operator-scoped |
| --- | --- |
| `trust_plugins` | Authorises executing `./.amussis/plugins/*.py` — code from the repo |
| `trusted_plugins` | The path→sha256 pin map that grant is checked against |
| `exclude` | Decides which files are invisible to every detector |
| `target_strict_score` | Decides whether a run passes |
| `badge_path` | Decides where a file gets written |
| `ignore` / `ignore_metadata` | Decide which findings leave a scoring channel |
| `zone_overrides` | Decides which detectors run for a path and which findings leave the score; each entry is scoped to the project root that recorded it |
| `bandit_skip_tests` | Suppresses security findings without ever reporting them |
| `large_files_threshold` | Decides whether a large-file finding is produced at all |
| `props_threshold` | Decides whether a bloated-interface finding is produced at all |

If a scanned repository sets any of them, they are ignored with a warning naming
the file and the keys.

`amussis config migrate --operator-scope` is how you **see** those attempts,
not how you accept them:

```bash
amussis config migrate --operator-scope         # report
amussis config migrate --operator-scope --yes   # report, and rewrite the project file
```

It refuses every one of those keys. Migration is a bulk copy of values the repository
chose, and you cannot attest to something you have not reviewed — copying them
would make the repo's decision a global one under your own signature, with no
attestation and no audit entry. Nothing reaches the operator config from here,
and each value stays in the project file as the record of the attempt. `--yes`
only controls whether that file is rewritten in place (formatting normalised; no
key is deleted), so without it the file is not touched at all.

To accept one deliberately, after reviewing the repo, set it yourself — the
refusal prints exactly this for each key it names:

```bash
amussis plugins trust .amussis/plugins/foo.py      # trust_plugins, trusted_plugins
amussis suppress 'legacy/**' --attest "..."           # ignore, ignore_metadata
amussis exclude 'vendor/**' --attest "..."            # exclude
amussis zone set src/gen/models.py generated --attest "..."  # zone_overrides
amussis config set target_strict_score 95 --attest "..."
amussis config set badge_path svg/badge.svg --attest "..."
amussis config set bandit_skip_tests B104 --attest "..."
amussis config set large_files_threshold 1200 --attest "..."
amussis config set props_threshold 20 --attest "..."
```

Except for `plugins trust` — which records a sha256 pin, not an attested choice —
every route above takes the same anti-gaming attestation `suppress` does, records
it in the state's `attestation_log`, and marks the project `needs_rescan`; a
scope change makes every score already on disk stale. `config set` refuses the
keys whose value only a dedicated command can write honestly (`ignore`,
`ignore_metadata`, `zone_overrides`), so the route listed for them is the command,
never the generic setter.

The operator configuration lives outside the project
(`%APPDATA%\amussis\config.json` on Windows,
`~/.config/amussis/config.json` elsewhere; override with
`AMUSSIS_OPERATOR_CONFIG`).

Zone overrides are operator-scoped but project-scoped in value. `amussis zone set`
records the current project's resolved root alongside each project-relative path,
so the same path in another repository is unaffected. Older flat entries remain
global and are labelled as such; move one deliberately with `amussis zone adopt
<file>` in its project, or remove one global entry with `amussis zone clear
--global <file>`. A moved or cloned checkout has a new project identity, so re-run
`zone set` there.

### Plugins

Plugins are arbitrary Python from the scanned repository, so they only load when
the operator says so, by one of:

```bash
amussis --trust-plugins scan            # this run only
export AMUSSIS_TRUST_PLUGINS=1          # this shell only
amussis plugins trust .amussis/plugins   # approve these exact files
amussis plugins list                    # what is approved, and its status
amussis plugins untrust .amussis/plugins # revoke
```

Approval is per file and pinned by sha256, not per directory. A directory-wide
"yes" would mean "whatever bytes are here later", and the repository controls
those bytes: approve a helper today and a later commit could swap it for
something else that inherits the approval. `plugins list` marks a pin as
`CHANGED` when the file no longer matches, and a changed file is skipped until
you approve it again.

Trust is decided on resolved paths, so a symlink cannot redirect execution to a
file you never approved. When in doubt the answer is no: an unapproved plugin is
skipped with a warning naming the exact `plugins trust` command, never loaded
quietly.

## How it works

```
scan ──→ score ──→ review ──→ triage ──→ execute ──→ rescan
  │         │         │          │          │           │
  │     dimensions    │     prioritize    fix it     verify
  │     scored      LLM reviews  & cluster  & resolve  improvements
  │                 subjective   the queue
  │                 quality
  detectors find
  mechanical issues
  (dead code, smells,
  test gaps, etc.)
```

**Scan** runs mechanical detectors across your codebase — dead code, duplication, complexity, test coverage gaps, naming issues, and more. Each issue is scored by dimension (File health, Code quality, Test health, etc.).

**Review** uses an LLM to assess subjective quality dimensions — naming, abstractions, error handling patterns, module boundaries. These score alongside the mechanical dimensions.

**Triage** is where prioritization happens. The agent (or you) observes the findings, reflects on patterns, organizes issues into clusters, and enriches them with implementation detail. This produces an ordered execution queue — only items explicitly queued appear in `next`. Before triage, all mechanical issues are visible in the queue sorted by impact, which can be noisy.

**Execute** is the fix loop: `next` → fix → `resolve` → `next`. Items come from the triaged queue. Autofix handles what it can; the rest needs manual or agent work.

**Rescan** verifies improvements, catches cascading effects, and feeds the next cycle.

State persists in `.amussis/` so progress carries across sessions. The scoring resists gaming — wontfix items widen the gap between lenient and strict scores, and re-reviewing dimensions can lower scores if the reviewer finds new issues.

## From Vibe Coding to Vibe Engineering

Vibe coding gets things built fast. But the codebases it produces tend to rot in ways that are hard to see and harder to fix — not just the mechanical stuff like dead imports, but the structural kind. Abstractions that made sense at first stop making sense. Naming drifts. Error handling is done three different ways. The codebase works, but working in it gets worse over time.

LLMs are actually good at spotting this now, if you ask them the right questions. That's the core bet here — that an agent with the right framework can hold a codebase to a real standard, the kind that used to require a senior engineer paying close attention over months.

So we're trying to define what "good" looks like as a score that's actually worth optimizing. Not a lint score you game to 100 by suppressing warnings. Something where improving the number means the codebase genuinely got better. That's hard, and we're not done, but the anti-gaming stuff matters to us a lot — it's the difference between a useful signal and a vanity metric.

The hope is that anyone can use this to build something a seasoned engineer would look at and respect. That's the bar we're aiming for.

---

Issues, improvements, and PRs are hugely appreciated — [github.com/limbonggg/Amussis](https://github.com/limbonggg/Amussis).

Amussis is licensed under the [MIT License](LICENSE). You may use, modify, and distribute it, including in commercial and proprietary products, subject to the license terms.
