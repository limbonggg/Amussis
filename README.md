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
  <a href="#what-it-checks"><img alt="31 languages" src="https://img.shields.io/badge/languages-31-0E7A66?style=flat-square&amp;labelColor=16231F"></a>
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

## Demo

Real output from a two-file Python fixture (5 lines of code), not this
repository. `…` marks omitted lines.

**Scan** — the score, plus an honest note on what the number excludes:

```console
$ amussis scan --path .
  Scores: strict 91/100 (+91.6)  overall 91/100 (+91.6)  objective 91/100 (+91.6)  verified 91/100 (+91.6)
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

## Quickstart

Requires Python 3.11+ and a project you want to scan. The base install has zero runtime dependencies; `[full]` adds the optional detector and reporter dependencies.

Install from Git (there is no package-index release yet):

```bash
pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
```

From the project you want to scan:

```bash
amussis scan --path .
```

`scan` prints the score, the dimension table, and the instructions your agent should follow. The full instructions print by default after every scan; suppress them with `AMUSSIS_AGENT=0` (or any of `false`, `no`, `off`). Then:

```bash
amussis status   # dashboard: scores, dimensions, queue
amussis next     # the one item to do now
```

Everything a script or agent needs to verify is grep-able:

```bash
amussis --version   # prints the version and exits 0 — install proof
amussis scan --path . >/dev/null 2>&1; echo $?   # 0 whenever the scan completes
                                                  # — findings and queue items
                                                  # never change it
amussis check       # certification gate: 0 when met, 3 when unmet (blockers shown)
amussis check --json # same result as one machine-readable document
```

A scan that runs exits 0 regardless of what it finds — exit codes carry
workflow states, not issue counts: 1 failure, 2 usage, 3 workflow,
certification, or safety gate (no supported code under the scan path, no
scan evidence, untrusted state layout, or unmet `amussis check`). Plain scans
are never gated on queue contents; there is no mid-cycle scan queue gate.
`amussis check` is the failing gate: it recomputes evidence instead of
trusting stored scores, exits 0 only when certification passes under the
active policy, and lists blockers on failure. The full taxonomy:
[reference/cli.md](reference/cli.md).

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
<summary>Try it with uv</summary>

```bash
uvx --from "amussis[full] @ git+https://github.com/limbonggg/Amussis.git" amussis --help
```

</details>

## Hand it to your agent

Before pasting, the operator (not the agent) chooses a review anchor secret of 32+ characters and exports it in the environment the agent harness inherits — `export AMUSSIS_REVIEW_ANCHOR_KEY="<the secret>"`. It is the HMAC key that authenticates blind-packet bytes — the proof that a retained packet is one prepare actually produced, never proof of reading or assessment trust. The agent harness needs it at prepare and import time; it must never appear in the repository, in chat, or in any paste. Then paste this into a fresh agent session at the repository root. It installs Amussis, ignores the state directory in Git, and runs the first scan:

```text
Install Amussis (Python 3.11+) and use it to improve this codebase.

If AMUSSIS_REVIEW_ANCHOR_KEY is unset or shorter than 32 characters in your
environment, STOP and ask the operator to set it themselves — never invent,
generate, or write down a key yourself.

pip install "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
amussis skill install

First — before anything else — read the skill file at the exact path
`amussis skill install` just printed. It is the operating manual: workflow,
gates, review protocol, and scoring rules. Everything below is a summary;
the skill is authoritative.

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
`amussis check` exits 0 (certification met under the active policy, with every
blocker cleared); `amussis status --json` exposes the same `certification`
object and `strict_target` fields (`met`, `certified`, `policy`, `blockers`)
for scripts. Stored scores are never authority: `check` recomputes evidence.
Under the default `certified` policy the work queue must also be drained:
open work items are reported as `queue_not_drained`, while a
`--policy mechanical-only` pass is labeled mechanical-only, not certified, and
does not require a drained queue.
Report genuine blockers instead of working around them.
```

The full workflow and its gates live in the operating skill: [docs/SKILL.md](docs/SKILL.md), also bundled in the package. `amussis skill install` copies it to `<skills-root>/amussis/SKILL.md` and prints the resolved target path. Without `--path`, it checks `.agents/skills`, `.claude/skills`, `.omp/skills`, and `.codex/skills` in that order under the current working directory and uses the first existing one (creating `.agents/skills` if none exists); `--path DIR` names the skills root directly. A target stamped with the current version but different bytes is refreshed and repaired on install; a foreign file or a newer stamp is refused unless `--force` is passed. `amussis skill path` prints the bundled package copy's location and version for harnesses that load files directly — use the path printed by `skill install` for the installed copy.

## How the loop works

1. **Scan** — mechanical detectors score five dimensions and write state to `.amussis/`. Every shipped plugin defaults to the `objective` profile; default profiles do not synthesize subjective-review placeholders.
2. **Review (opt-in)** — `amussis review --prepare`, or `--profile full` when placeholders are desired, lets a reviewing agent score 20 subjective dimensions; before that, the score is mechanical-only. `review --prepare` enables retrospective mode by default (historical issue context is stripped from the blind packet and never persisted, but the sanitized contract records it), so the default packet is **not blind** and `--attested-external` refuses it; prepare with `--no-retrospective` for a blind packet eligible for HMAC-verified attested import, or use `--operator-attested` as explicit unverified recovery (never certified/independent).
3. **Plan and triage (as needed)** — bulk planning (`plan apply`), clusters, and staged triage are optional, but `plan resolve` enforces a triage-current gate on new review findings. Clear a stale gate with triage stages, the fast-track `amussis plan triage --confirm-existing --note ... --strategy ... --confirmed ...`, or a deliberate `--force-resolve --note ... --confirm`.
4. **Execute** — `next` → fix → `plan resolve` → `next`.
5. **Rescan** — a new scan verifies the fix, catches cascading effects, and refreshes the score.
6. **Certify** — `amussis check` recomputes evidence and exits 0 only when the target is met under the active certification policy; exit 3 lists blockers. Stored scores are never authority.

State persists in `.amussis/`, so work carries across sessions. Rescanning is what verifies a fix.

## What it checks

**Mechanical dimensions**, scored by detectors:

| Dimension | What it finds |
| --- | --- |
| **File health** | Structural issues, stale exclusions, large files. |
| **Code quality** | Unused code, smells, coupling, naming, facade violations. |
| **Duplication** | Duplicate blocks and boilerplate. |
| **Test health** | Coverage gaps and test-specific findings. |
| **Security** | Security and cycle findings. |

**20 subjective dimensions**, scored by review: high-, mid-, and low-level elegance; contract coherence; type safety; design coherence; abstraction fit; logic clarity; package organization; error consistency; naming quality; AI-generated debt; initialization coupling; convention drift; and framework defaults for architecture, dependencies, testing, API, authorization, and migrations.

**31 languages across three documentation tiers.** Three deep plugins (Python, TypeScript, Rust) ship hand-written detectors and review guidance, five standard plugins (C#, C++, Dart, GDScript, Go) ship the full plugin contract with shared framework phases, and the other 23 are adapters that wrap a real linter and/or tree-sitter. Fixers are not uniform: TypeScript ships 6 auto-fixers, Rust 3, and Python none today; generic adapters can still expose generic auto-fix through a tool spec's `fix_cmd` (for example JavaScript, Kotlin, R, Ruby, SCSS, and Swift). Six adapters are structural-only (Julia, Scala, Zig, Nim, OCaml, F#) and SCSS is linter-only. These tiers are presentation names; `amussis langs` reports each plugin's runtime integration depth (`full`, `standard`, `shallow`, `minimal`) and tools, with `(auto-fix)` shown only when fixers are registered.

## Why the score resists gaming

A score only means something when it is hard to raise dishonestly. Four design choices make gaming expensive:

- **Strict and lenient diverge.** Wontfix and suppressed findings remain strict debt, and self-reported `fixed`/`false_positive` resolutions do not improve strict until a covering scan corroborates them. Verdicts, exclusion kinds, and cached-channel limitations are documented rather than hidden as free fixes.
- **Overrides are gated.** `suppress`, `exclude`, finding-removing zone changes, and scoring-threshold settings require a non-empty written attestation (presence-only, recorded verbatim as an audit note), are logged, and mark the score stale (`needs_rescan`).
- **Review can lower the score.** A fresh assessment replaces the stored one and is scored as written; reviewers are told not to anchor on the target. Review provenance labels distinguish `verified_blind_packet` evidence from `self_declared`, `operator_attested_unverified`, and `trusted_internal`.
- **Stored scores are not authority.** `amussis check` recomputes detection evidence before deciding certification; editing stored scores in `.amussis/state.json` cannot turn an unmet gate into a pass.

The full model, including resolution kinds and the strict predicate, is in [the scoring documentation](docs/scoring.md).

## CI

The minimal GitHub Actions job, running the CI profile and the certification gate on every pull request and every push to `main`:

```yaml
on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:

permissions:
  contents: read

jobs:
  health:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: "3.11"
      - name: Install pinned Amussis in an isolated venv
        env:
          AMUSSIS_COMMIT: "1e81b72fa7f57d2627d8efa9140e7a9128cbd475" # full 40-char commit SHA; replace with the commit you reviewed
        run: |
          python -m venv "$RUNNER_TEMP/amussis-venv"
          "$RUNNER_TEMP/amussis-venv/bin/python" -m pip install \
            "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@${AMUSSIS_COMMIT}"
      - run: "$RUNNER_TEMP/amussis-venv/bin/amussis scan --path . --profile ci --no-badge"
      - run: "$RUNNER_TEMP/amussis-venv/bin/amussis check --policy mechanical-only"
```

There is no package-index release yet, so install Amussis from source into its own venv, pinned to a full 40-character commit SHA (or a hash-locked artifact from your index) — `pip install -e ".[full]"` inside the consumer checkout installs the consumer project, not Amussis. Pin actions by full commit SHA and keep `permissions: contents: read`. `--profile ci` disables slow phases while keeping the objective presentation; there is no mid-cycle scan queue gate. `--no-badge` skips the scorecard image. A plain scan exits 0 whenever it runs, even with findings; `amussis check` is the failing gate: exit 0 when certification passes, exit 3 when unmet with blockers. The default policy is `certified`; `amussis check --policy mechanical-only` gates mechanical evidence only and is labeled mechanical-only, not certified. `status --json` exits 0 below target and exposes `certification` plus `strict_target` (`met`, `certified`, `policy`, `blockers`) as data. See [exit codes](reference/cli.md#exit-codes) and [CI usage](reference/ci.md) for profiles, badge control, and thresholds.

The recipe passes `--policy mechanical-only` because a CI scan alone has no verified review evidence; drop the flag once the job imports a blind attested review.

## Scanning untrusted code

Amussis analyzes code it did not write. Scanning a Rust workspace runs
`cargo clippy`/`check`/`doc`, which compiles and executes that workspace's
`build.rs` scripts and proc-macro crates — the same code execution as
running `cargo check` yourself. Scan prints a preflight warning listing any
`build.rs`, proc-macro crates, and `.cargo/config.toml` it found; do not
scan a Rust tree you would not build. See the
[trust model](reference/trust.md#repository-build-code-executed-by-scans).

## When not to use it

- **You want a diff-only linter.** Amussis scans a whole project and compares runs; incremental scanning is not supported.
- **You need a package-index release.** There is none yet; install from source (pin a full commit SHA in CI).
- **You cannot run an LLM.** Subjective review needs a reviewing agent with LLM access and tokens; Amussis prepares the packet and imports the result, but never calls the model itself. Without that agent, the mechanical pool scores; the default `certified` policy cannot pass without review evidence, while `--policy mechanical-only` is labeled mechanical-only, not certified.
- **You have a monorepo of unrelated projects.** State belongs to the project root, not `--path`: run each project from its own directory or set `AMUSSIS_ROOT=<project>`, because scanning sibling paths from one root mixes state. For one coherent multi-language project, `amussis scan --by-language` merges every detected language into the one project state document, and `amussis status --by-language` shows per-language rows plus the whole-document aggregate.

## Docs

| Doc | What it covers |
| --- | --- |
| [CLI reference](reference/cli.md) | Commands, streams, exit codes, JSON output |
| [Scoring](docs/scoring.md) | Pools, dimensions, resolution kinds |
| [Trust model](reference/trust.md) | Operator configuration, zones, plugins |
| [CI usage](reference/ci.md) | Profiles, badge control, certification gate |
| [Agent skill](docs/SKILL.md) | The full operating workflow |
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
