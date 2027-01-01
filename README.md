<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-lockup-dark.png">
    <img src="assets/logo-lockup.png" alt="Amussis" width="340">
  </picture>
</p>

<h3 align="center">Codebase health, scored — and fixed one honest step at a time.</h3>

<p align="center">
  Amussis measures a whole repository with mechanical detectors and an LLM review,
  then hands your coding agent one prioritized fix at a time.<br>
  Every fix is verified by rescanning; the strict score is the target.
</p>

<p align="center">
  <a href="https://github.com/limbonggg/Amussis/actions/workflows/ci.yml"><img alt="CI status" src="https://github.com/limbonggg/Amussis/actions/workflows/ci.yml/badge.svg"></a>
  <a href="#quickstart"><img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-0E7A66?style=flat-square&amp;labelColor=16231F"></a>
  <a href="#what-it-checks"><img alt="31 languages: 3 deep, 5 standard, 23 adapters" src="https://img.shields.io/badge/languages-31%20%C2%B7%203%20deep%20%C2%B7%205%20standard%20%C2%B7%2023%20adapters-0E7A66?style=flat-square&amp;labelColor=16231F"></a>
  <a href="#quickstart"><img alt="Zero runtime dependencies" src="https://img.shields.io/badge/runtime%20deps-0-0E7A66?style=flat-square&amp;labelColor=16231F"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-0E7A66?style=flat-square&amp;labelColor=16231F"></a>
</p>

<p align="center">
  <a href="#demo">Demo</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-the-loop-works">The loop</a> ·
  <a href="#what-it-checks">What it checks</a> ·
  <a href="#docs">Docs</a>
</p>

<p align="center">
  <sub>One self-sufficient skill document — `amussis skill install` places it where your harness loads skills</sub>
</p>

<hr>

## What it does

Amussis is a whole-repository health scanner with a memory. It scores what is wrong, explains what matters, and keeps the next fix in front of your agent until the codebase is actually better.

| Stage | What it contributes |
| --- | --- |
| **Detect** | Mechanical detectors find dead code, duplication, complexity, test gaps, and security issues, then score them by dimension. |
| **Review** | A reviewing agent of your choice assesses what detectors cannot measure: naming, abstractions, contracts, error handling, module boundaries. |
| **Drive** | A persistent work queue turns both into a living plan. The strict score is the target; the rescan is the proof. |

You install it; your agent runs it. Amussis is for agent-assisted development on a codebase you intend to keep. It is not a linter replacement: it runs the tools you already have, adds review, and tracks whether the codebase actually improves.

## Quickstart

Requires Python 3.11+ and a project you want to scan. The base install has zero runtime dependencies; `[full]` adds the optional detector and reporter dependencies.

Install with the one-line installer (Linux/macOS; bootstraps `uv` into `~/.local/bin` when missing, never uses `sudo`, and installs `[full]` by default):

```bash
curl --proto '=https' --tlsv1.2 -fsSL https://raw.githubusercontent.com/limbonggg/Amussis/main/install.sh | sh
amussis --version   # prints the version and exits 0 — install proof
amussis scan --path .
```

The installer pulls from Git. For a reproducible install, pass a tag or commit with `sh -s -- --ref <tag-or-commit>`, or use the direct commands in the details below. Release tags are owner-created only after the checklist in `docs/development/release/PUBLISHING.md` is met; until one exists, pin a full commit SHA with `--ref`.

`scan` prints the score, the dimension table, and the instructions your agent should follow. The full instructions print by default after every scan; suppress them with `AMUSSIS_AGENT=0` (or any of `false`, `no`, `off`). Then:

```bash
amussis status       # dashboard: scores, dimensions, queue
amussis next         # the one item to do now
amussis gate --min-strict 85  # policy-as-code quality gate (also --max-t1, --policy FILE)
amussis trend        # historical score velocity and regression analytics
amussis state stats  # inspect the active state storage backend
amussis state migrate --to sqlite  # migrate JSON state to SQLite WAL (or --to json)
```

For incremental result updates after a full scan, run `amussis scan --changed-since main`: it analyzes the full project corpus (preserving full-project denominators and avoiding false test-gap or orphan findings), then upserts findings for changed files and resolves findings for deleted or renamed-away files. External linters still run project-wide. You can also ingest LCOV/Cobertura coverage via `--coverage-report FILE`. Independent detector phases run sequentially by default when the interpreter holds the GIL; on free-threaded Python the default is up to `min(4, max(1, cpu_count))` workers, and `AMUSSIS_SCAN_WORKERS` overrides the default (`1` forces sequential execution).

Everything a script or agent needs to verify is grep-able:

```bash
amussis --version   # prints the version and exits 0 — install proof
amussis scan --path . >/dev/null 2>&1; echo $?   # 0 when the scan runs, even
                                                  # with findings; 1 failure,
                                                  # 2 usage, 3 refusal (no
                                                  # supported code under path)
```

A scan that runs exits 0 regardless of what it finds. Exit codes carry
outcomes, not issue counts: 1 failure, 2 usage, 3 refusal (for scan: no
supported code under the scan path, or an untrusted state layout), 130
interrupt. Queue state comes from `next`/`status`, never from scan's exit
code. The full taxonomy: [docs/reference/cli.md](docs/reference/cli.md).

<details>
<summary>Work from a checkout</summary>

```bash
git clone https://github.com/limbonggg/Amussis.git
cd Amussis
python -m venv .venv
. .venv/bin/activate
pip install -e ".[full]"
```

</details>

<details>
<summary>Direct install with uv, uvx, or pip</summary>

```bash
uv tool install --no-config --python 3.11 "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
uvx --from "amussis[full] @ git+https://github.com/limbonggg/Amussis.git" amussis --help
pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
```

</details>

## Demo

Real output from a two-file Python fixture (5 lines of code), not this
repository. `…` marks omitted lines.

**Scan** — the score, plus an honest note on what the number excludes:

```console
$ amussis scan --path .
  Scores: strict 91.6/100 (+91.6)  overall 91.6/100 (+91.6)  objective 91.6/100 (+91.6)  verified 91.6/100 (+91.6)
  ⚠ 20 subjective dimensions are unassessed and excluded from the subjective pool. The score reflects mechanical detectors only. Run `amussis review --prepare` to assess.
```

**Status** — the dimension dashboard, one row per scored dimension:

```console
$ amussis status
  …
  Dimension               Checks  Health  Strict  Bar                    Tier  Action
  ──────────────────────────────────────────────────────────────────────────────────────
  Code quality                23    91.7%    91.7%  ██████████████████░░  T4  manual
  Security                     4    82.5%    82.5%  ████████████████░░░░  T4  move ←
  File health                  2   100.0%   100.0%  ████████████████████  T3  refactor
  Health = lenient penalized | Strict = unsupported resolutions penalized
```

**Next** — the one item your agent should do now:

```console
$ amussis next
  Queue: 1 of 3 items
  Phase: execute
  Next item  (#1 in queue)
  (high confidence)
  ────────────────────────────────────────────────────────────
  Self-admitted technical debt: TODO x1 (1 total)
  File: trivia.py
  ID:   satd::trivia.py…
```

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/explained-dark.png">
    <img src="assets/explained.png" alt="The Amussis honest loop: scan the codebase, assess the strict score against your target, fix one queue item at a time, then rescan — every fix re-measured, repeated until the score clears your target." width="960">
  </picture>
</p>
<p align="center">
  <sub>Scan → execute → rescan. Reviews and planning/triage are opt-in; the rescan is what verifies a fix.</sub>
</p>

## Hand it to your agent

Before pasting, the operator (not the agent) initializes an operator-scoped review anchor key with `amussis review --init-key` (stored outside the repo with mode `0600`) or exports a 32+ character secret via `export AMUSSIS_REVIEW_ANCHOR_KEY="<the secret>"`. It is the HMAC key that makes review imports trusted; it must never appear in the repository, in chat, or in any paste. Then paste this into a fresh agent session at the repository root. It installs Amussis, ignores the state directory in Git, and runs the first scan:

```text
Install Amussis (Python 3.11+) and use it to improve this codebase.

Trusted review imports rely on an operator-configured review anchor key
(initialized by the operator with `amussis review --init-key` or exported via
`AMUSSIS_REVIEW_ANCHOR_KEY`, 32+ characters). If neither is configured when a
trusted review import is needed, STOP and ask the operator to configure one
themselves — never invent, generate, or write down a key yourself.

curl --proto '=https' --tlsv1.2 -fsSL https://raw.githubusercontent.com/limbonggg/Amussis/main/install.sh | sh
amussis skill install

First — before anything else — read the skill file that just landed
(.agents/skills/amussis/SKILL.md, or run `amussis skill path` to locate the
bundled copy). It is the operating manual: workflow, gates, review protocol,
and scoring rules. Everything below is a summary; the skill is authoritative.

printf '\n.amussis/\n' >> .gitignore
git checkout -b amussis/code-health   # health work never lands directly on main
amussis scan --path .

Goal: the highest honest strict score (`amussis status` shows it; the default
target is operator-configurable; 85 is the built-in default). Loop exactly as
the skill describes: `amussis next`, do the one item it prints, run the
resolve command it prints, then `amussis next` again.
Do not skip or batch individual resolutions. The default scan leads to real
mechanical findings; use `amussis scan --profile full` to request review
placeholders, or `amussis review --prepare` when you want a subjective review
directly. Scans are safe mid-queue — findings refresh without breaking your
queue; the cycle boundary fires when the queue drains. A resolve exiting 3 is a workflow gate to
clear, not a blocker. Stop when `amussis next` reports no matching items and
`amussis status --json` shows `strict_target.state` at or above; report genuine
blockers instead of working around them.
```

The full workflow and its gates live in the operating skill: [docs/SKILL.md](docs/SKILL.md), also bundled in the package. `amussis skill install` copies it into the harness's skills directory (`.agents/skills` by default, or the first existing one among `.agents/skills`, `.claude/skills`, `.omp/skills`, `.codex/skills`; `--path` overrides); `amussis skill path` prints the bundled copy's location for harnesses that load files directly. The bundled skill carries a version stamp (the `amussis-skill-version` marker in [docs/SKILL.md](docs/SKILL.md)); `amussis skill install` refuses to overwrite an install stamped newer than the bundled one, so rerun once with `amussis skill install --force` to adopt the current line.

## How the loop works

1. **Scan** — mechanical detectors score five dimensions and write state to `.amussis/`. Default profiles do not synthesize subjective-review placeholders.
2. **Review (opt-in)** — `amussis review --prepare`, or `--profile full` when placeholders are desired, lets a reviewing agent score 20 subjective dimensions; before that, the score is mechanical-only.
3. **Plan and triage (as needed)** — `plan apply`, clusters, and optional staged triage shape ordering. The queue no longer inserts review/workflow placeholders on the mechanical-first path.
4. **Execute** — `next` → fix → `plan resolve` → `next`.
5. **Rescan** — a new scan verifies the fix, catches cascading effects, and refreshes the score.

State persists in `.amussis/`, so work carries across sessions. Rescanning is what verifies a fix.

## What it checks

**Mechanical dimensions**, scored by detectors:

| Dimension | What it finds |
| --- | --- |
| **File health** | Structural issues, stale exclusions, large files. |
| **Code quality** | Unused code, smells, coupling, naming, facade violations. |
| **Duplication** | Duplicate blocks and boilerplate. |
| **Test health** | Coverage gaps (plus optional LCOV / Cobertura XML via `--coverage-report`) and test-specific findings. |
| **Security** | Security and cycle findings. |

**20 subjective dimensions**, scored by review: high-, mid-, and low-level elegance; contract coherence; type safety; design coherence; abstraction fit; logic clarity; package organization; error consistency; naming quality; AI-generated debt; initialization coupling; convention drift; and framework defaults for architecture, dependencies, testing, API, authorization, and migrations.

**31 languages.** Three deep plugins (Python, TypeScript, Rust) ship hand-written detectors and review guidance, with language-specific fixers in TypeScript and Rust; five standard plugins (C#, C++, Dart, GDScript, Go) ship the full plugin contract with shared framework phases; the other 23 are adapters that wrap a real linter and/or tree-sitter. Six adapters are structural-only (Julia, Scala, Zig, Nim, OCaml, F#) and SCSS is linter-only. `amussis langs` lists each plugin's integration depth and tools.

## Why the score resists gaming

A score only means something when it is hard to raise dishonestly. Three design choices make gaming expensive:

- **Strict and lenient diverge.** Wontfix and suppressed findings remain strict debt, and self-reported `fixed`/`false_positive` resolutions do not improve strict until a covering scan corroborates them. Verdicts, exclusion kinds, and cached-channel limitations are documented rather than hidden as free fixes.
- **Overrides are gated.** `suppress`, `exclude`, finding-removing zone changes, and scoring-threshold settings require a written attestation, are logged, and mark the score stale (`needs_rescan`).
- **Review can lower the score.** A fresh assessment replaces the stored one and is scored as written; reviewers are told not to anchor on the target.

The full model, including resolution kinds and the strict predicate, is in [the scoring documentation](docs/scoring.md).

## CI

Use the turnkey composite GitHub Action (`action.yml`) to run `amussis scan`, publish a job summary, export SARIF 2.1.0 findings, and optionally gate on `min-strict-score`:

```yaml
- uses: limbonggg/Amussis@<commit-sha> # replace with a release commit SHA
  with:
    path: .
    profile: ci
    min-strict-score: "80"
    sarif-output: amussis.sarif
```

Or run the minimal GitHub Actions job directly on every pull request and every push to `main`:

```yaml
on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:

jobs:
  health:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: "3.11"
      - run: pip install -e ".[full]"
      - run: amussis scan --path . --profile ci --no-badge
      - run: amussis status --json
```

`--profile ci` skips slow and subjective phases; `--no-badge` skips the scorecard image. `status --json` writes the strict and objective scores to stdout for your own threshold. See [exit codes](docs/reference/cli.md#exit-codes) for the codes a workflow should branch on, and [CI usage](docs/reference/ci.md) for profiles, badge control, and thresholds.

## Scanning untrusted code

Amussis analyzes code it did not write. Scanning a Rust workspace runs
`cargo clippy`/`check`/`doc`, which compiles and executes that workspace's
`build.rs` scripts and proc-macro crates — the same code execution as
running `cargo check` yourself. Scan prints a preflight warning listing any
`build.rs`, proc-macro crates, and `.cargo/config.toml` it found; do not
scan a Rust tree you would not build. See the
[trust model](docs/reference/trust.md#repository-build-code-executed-by-scans).

## When not to use it

- **You want a diff-only linter.** Amussis scores the whole project and compares runs; `--changed-since <git-ref>` updates findings for changed and deleted files after a full baseline scan using full-project evidence, not diff-only linting. Full scans remain the source of truth.
- **You cannot run an LLM.** Subjective review needs a reviewing agent with LLM access and tokens; Amussis prepares the packet and imports the result, but never calls the model itself. Without that agent, only the mechanical pool scores.
- **You have a monorepo of unrelated projects.** Scan each coherent project path separately; scanning the parent mixes state and path context.

## Docs

| Doc | What it covers |
| --- | --- |
| [Documentation index](docs/README.md) | Full documentation tree: user reference, contributing, and development |
| [CLI reference](docs/reference/cli.md) | Commands, streams, exit codes, JSON output |
| [Scoring](docs/scoring.md) | Pools, dimensions, resolution kinds |
| [Trust model](docs/reference/trust.md) | Operator configuration, zones, plugins |
| [CI usage](docs/reference/ci.md) | Profiles, badge control, thresholds |
| [Agent skill](docs/SKILL.md) | The full operating workflow |
| [Stability contract](docs/reference/stability.md) | SemVer guarantees, CLI exit codes, JSON envelopes, SDK & state schema |
| [Changelog](CHANGELOG.md) | Release notes |

<hr>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/favicon-dark.svg">
    <img src="assets/favicon.svg" alt="Amussis logo" width="28" height="28">
  </picture>
</p>

<p align="center">
  Contributions are welcome — see <a href="CONTRIBUTING.md">CONTRIBUTING.md</a>.<br>
  Security reports: see <a href="SECURITY.md">SECURITY.md</a>.<br>
  Amussis is <a href="LICENSE">MIT licensed</a>.
</p>
