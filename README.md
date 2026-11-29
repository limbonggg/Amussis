# Amussis

Amussis scores your codebase's health, then hands your coding agent one prioritized fix at a time.

[![CI](https://github.com/limbonggg/Amussis/actions/workflows/ci.yml/badge.svg)](https://github.com/limbonggg/Amussis/actions/workflows/ci.yml) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](#quickstart) [![MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

## What it does

Amussis combines mechanical detectors, LLM review, and a persistent work queue. Detectors find dead code, duplication, complexity, test gaps, and security issues, then score them by dimension. Review assesses what detectors cannot measure: naming, abstractions, contracts, error handling, module boundaries. The queue turns both into a living plan, and the strict score is the target.

You install it; your agent runs it. It is for agent-assisted development on a codebase you intend to keep. It is not a linter replacement: it runs the tools you already have, adds review, and tracks whether the codebase actually improves.

## Demo

Real output from a three-file Python fixture, not this repository. `…` marks omitted lines.

```console
$ amussis scan --path .
  Scores: overall 93.7/100 (+93.7)  objective 93.7/100 (+93.7)  strict 93.7/100 (+93.7)  verified 93.7/100 (+93.7)
  ⚠ 20 subjective dimensions are unassessed and excluded from the subjective pool. The score reflects mechanical detectors only. Run `amussis review --prepare` to assess.
```

```console
$ amussis status
  …
  Dimension               Checks  Health  Strict  Bar                    Tier  Action
  ──────────────────────────────────────────────────────────────────────────────────────
  Code quality                17    88.2%    88.2%  ██████████████████░░  T3  manual ←
  Security                     5   100.0%   100.0%  ████████████████████  T4  move  
  …
```

```console
$ amussis next
  Queue: 1 of 2 items
  Next item  (#1 in queue)
  (Initial subjective review, 20 issues)
  ────────────────────────────────────────────────────────────
  Initial review of 20 unscored subjective dimensions
  …
```

<img src="assets/explained.png" alt="Diagram of the Amussis loop: a scan produces a score; if the score is below target, mechanical findings and subjective review feed a fix loop of plan, fix, and update, and a rescan repeats the cycle." width="720">

## Quickstart

Requires Python 3.11+ and a project you want to scan.

```bash
git clone https://github.com/limbonggg/Amussis.git
cd Amussis
python -m venv .venv
. .venv/bin/activate
pip install -e ".[full]"
```

From the project you want to scan:

```bash
amussis scan --path .
```

`scan` prints the score, the dimension table, and the instructions your agent should follow. Then:

```bash
amussis status   # dashboard: scores, dimensions, queue
amussis next     # the one item to do now
```

<details>
<summary>Install without cloning</summary>

```bash
pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
```

```bash
uvx --from "amussis[full] @ git+https://github.com/limbonggg/Amussis.git" amussis --help
```

</details>

## Hand it to your agent

Paste this into a fresh agent session at the repository root:

```text
Install Amussis (Python 3.11+) and use it to improve this codebase.

pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
amussis update-skill claude   # interfaces: claude, codex, cursor, copilot
printf '\n.amussis/\n' >> .gitignore
amussis scan --path .

Goal: the highest honest strict score. Follow the scan's instructions for agents.
Loop: run `amussis next`, do the item it prints, run the resolve command it
prints, then run `amussis next` again. Do not skip or batch items.
Stop when `amussis next` reports no matching items and `amussis status` shows
the strict score at or above the target. If a step is blocked, report the
blocker instead of working around it.
```

The full workflow and its gates live in the installed skill. [reference/agents.md](reference/agents.md) lists all 12 interfaces and what `amussis update-skill` writes for each.

## How the loop works

1. **Scan** — mechanical detectors score five dimensions and write state to `.amussis/`.
2. **Review** — an LLM runner scores 20 subjective dimensions; before that, the score is mechanical-only.
3. **Plan and triage** — the agent observes, reflects, clusters, and enriches findings; triage orders the execution queue, while `next` also surfaces lifecycle work such as the initial review before triage.
4. **Execute** — `next` → fix → `plan resolve` → `next`.
5. **Rescan** — a new scan verifies the fix, catches cascading effects, and refreshes the score.

State persists in `.amussis/`, so work carries across sessions. Rescanning is what verifies a fix.

## What it checks

Mechanical dimensions:

- **File health** — structural issues, stale exclusions, large files.
- **Code quality** — unused code, smells, coupling, naming, facade violations.
- **Duplication** — duplicate blocks and boilerplate.
- **Test health** — coverage gaps and test-specific findings.
- **Security** — security and cycle findings.

Subjective dimensions (20): high-, mid-, and low-level elegance; contract coherence; type safety; design coherence; abstraction fit; logic clarity; package organization; error consistency; naming quality; AI-generated debt; initialization coupling; convention drift; and framework defaults for architecture, dependencies, testing, API, authorization, and migrations.

31 languages: TypeScript, Python, C#, C++, Dart, GDScript, Go, and Rust have full-depth plugins; the other 23 use each language's linters, with tree-sitter parsing where a grammar exists (SCSS is linter-only). `amussis langs` is the source of truth.

## Why the score resists gaming

- **Strict and lenient diverge.** Wontfix findings count against the strict score but not the lenient one; dismissing work does not raise the strict score.
- **Overrides are gated.** `suppress`, `exclude`, finding-removing zone changes, and scoring-threshold settings require a written attestation, are logged, and mark the score stale (`needs_rescan`).
- **Review can lower the score.** A fresh assessment replaces the stored one and is scored as written; reviewers are told not to anchor on the target.

The full model, including resolution kinds and the strict predicate, is in [docs/scoring.md](docs/scoring.md).

## CI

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
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.11"
      - run: pip install -e ".[full]"
      - run: amussis scan --path . --profile ci --no-badge
      - run: amussis status --json
```

`--profile ci` skips slow and subjective phases and bypasses the scan queue gate; `--no-badge` skips the scorecard image. `status --json` writes the strict and objective scores to stdout for your own threshold. Exit codes are in [reference/cli.md#exit-codes](reference/cli.md#exit-codes); badge and profile details are in [reference/ci.md](reference/ci.md).

## When not to use it

- **You want a diff-only linter.** Amussis scans a whole project and compares runs; incremental scanning is not supported.
- **You need a package-index release.** There is none yet; install from source.
- **You cannot run an LLM.** Subjective review needs a configured runner (Codex, Claude, OpenCode, or Rovo Dev) and tokens; without it, only the mechanical pool scores.
- **You have a monorepo of unrelated projects.** Scan each coherent project path separately; scanning the parent mixes state and path context.

## Docs

| Doc | What it covers |
| --- | --- |
| [CLI reference](reference/cli.md) | Commands, streams, exit codes, JSON output |
| [Scoring](docs/scoring.md) | Pools, dimensions, resolution kinds |
| [Trust model](reference/trust.md) | Operator configuration, zones, plugins |
| [CI usage](reference/ci.md) | Profiles, badge control, thresholds |
| [Agent skill](docs/SKILL.md) | The full operating workflow |
| [Changelog](CHANGELOG.md) | Release notes |

Contributions: see [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: see [SECURITY.md](SECURITY.md). Amussis is [MIT licensed](LICENSE).
