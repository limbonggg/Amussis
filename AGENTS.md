# Repository Guidelines

Instructions for AI coding assistants working on Amussis itself. For *using*
Amussis on another codebase, read [README.md](README.md) and
[docs/SKILL.md](docs/SKILL.md) — the single skill document, loadable
directly by any agent harness.

Two meta-rules before everything else:

1. **Verify against code, not docs.** Where docs and code disagree, the code
   wins — `tools/arch/arch_graph.py::layer_of()` is the definition of the
   layer model, and `docs/development/ARCHITECTURE.md` §7 names which test fails when a
   claim goes stale.
2. **Keep this file alive.** When you change a command, convention, gate, or
   structure documented here, update this file in the same commit. Stale
   instructions are worse than none — agents follow them silently. Depth
   lives in `docs/development/`; this file is the map, not the territory.

## Project Overview

Amussis is a multi-language codebase health scanner and technical-debt tracker
(Python 3.11+, MIT, **zero runtime dependencies** in the base install). It
combines mechanical detectors (dead code, duplication, complexity, test gaps,
security) with LLM-driven subjective review (naming, abstractions, contracts,
error handling) into one strict score, and drives an agent through a
persistent, prioritized work queue — one fix at a time, verified by rescanning.

Load-bearing design stances (`docs/development/DEVELOPMENT_PHILOSOPHY.md` — read it before
proposing any new abstraction):

- **Agent-first.** The primary user is an AI agent, not a human; when the two
  trade off, the agent wins.
- **SKILL.md is the only integration paradigm.** Amussis integrates with agent
  harnesses exclusively through the harness-agnostic skill document plus its
  CLI surface (`next`, queue, exit codes, machine-readable output). There is
  no harness-specific control channel and there must never be one: steering
  belongs in the product's own surfaces, not in control-API calls or injected
  messages targeting any particular harness.
- **No compatibility promise.** Data-compat shims are allowed at input
  boundaries only; functionality shims are disallowed except temporary
  passthrough-only facades with an owner + removal date. When behavior
  changes, update every call site in-repo — do not shim.
- **The score must be honest.** Wontfix counts against the strict score;
  overrides (`suppress`, `exclude`, finding-removing zone changes) require a
  written attestation and mark the score stale; subjective findings carry most
  of the weight. Never weaken these guards to make a number move.
- **Language-agnostic core.** Scoring and engine know nothing about specific
  languages; that knowledge lives in plugins. 31 plugins: 8 full-depth
  (the full plugin contract: 3 deep-tier python, typescript, rust + 5
  standard-tier csharp, cxx, dart, gdscript, go) + 23 generic adapters,
  pinned by `test_lang_manifest_matches_registry`.

## Architecture & Data Flow

Seven layers, assigned mechanically by `layer_of()` in
`tools/arch/arch_graph.py`:

```
L0  amussis/base/          paths, config, enums, detector registry, output — no product knowledge
L1  engine/contracts/      public contracts (zones, issues, plan types, state reads, coverage types, snapshots)
    engine/detectors/      generic algorithms, data-in/data-out, ZERO language imports
L2  languages/_framework/  shared plugin framework, registry, tree-sitter, generic factories
L3  languages/<name>/      31 plugins: LangConfig, phases, extractors, detectors, fixers
    (languages/framework.py is a MODULE, filed at L3 — the public runtime facade)
L4  engine/ (the rest)     _state, _plan, _scoring, _work_queue, _concerns, planning,
                           hook_registry + public facades (plan_state, plan_ops,
                           plan_triage, work_queue)
L5  intelligence/          subjective review packets, narrative coaching, integrity
L6  amussis/app/ + cli.py  CLI surface: parser, command routing, confirmations/display/prompts; nothing below L6 imports them
```

Unplaced (`ROOT` sentinel, not a layer): the root-level `state*.py` shims —
imported from many layers, edges into them budgeted per source layer.
`amussis/data/` and `amussis/tests/` are excluded from the model entirely.

**Direction rule:** a package may import only from layers ≤ its own. Runtime
upward edges are capped at exactly **5** pinned exceptions
(`MAX_RUNTIME_UPWARD_EDGES` in `tools/arch/test_arch_boundaries.py`) — the
ratchet may only shrink. Inside a layer there is no direction rule.

**What enforces what** — the mechanisms do not overlap; match a rule to its
mechanism before claiming it is enforced:

| Mechanism | Runs via | Enforces |
| --- | --- | --- |
| import-linter (`.github/importlinter.ini`, 3 contracts) | `make arch` | runtime never imports `amussis.tests`; `engine` ↛ `app`; `intelligence` ↛ `app` |
| arch boundary ratchets (`tools/arch/test_arch_boundaries.py`) | `make tests` | layer model, ≤5 upward edges, cycle/root-edge budgets, L6 entry pinning, anti-deletion of the ratchets themselves |
| facade ratchet (`tools/arch/facade_lint.py` + `facade_baseline.json`) | `make tests` | private `_`-packages reachable only through facades; baseline may only shrink |
| module-size ratchet (`tools/arch/filesize_lint.py` + `filesize_baseline.json`) | `make tests` | production modules ≤500 physical lines unless grandfathered; baseline may only shrink, stale entries fail |
| state-umbrella ratchet (`tools/arch/state_umbrella_lint.py` + `state_umbrella_baseline.json`) | `make tests` | root `state*` shim export surfaces and frozen-umbrella importers pinned exactly; additions fail, removals re-pin in the same change |
| zero-tolerance AST tests | `make tests` | `engine/detectors/` never imports `amussis.languages`; `engine/planning/` never imports `engine._plan` |

**Trap:** `make arch` is the weakest gate. Green `arch` + green `typecheck`
proves nothing about layering or facades; only `make tests` does.

**Facade convention:** a leading-underscore package (`engine._plan`,
`engine._work_queue`) is private; the public module beside it
(`engine.plan_state`/`plan_ops`/`plan_triage`, `engine.work_queue`,
`amussis.state_io`/`state_scoring`/`state_score_snapshot`) is the only
sanctioned entry point. `_plan.lifecycle` is exempt by design. Same pattern
for languages: import `amussis.languages.framework`, not broad
`languages._framework.*` paths.

**Data flow** (authoritative map: `docs/development/ARCHITECTURE.md` §6):

```
scan:   LangRun phases (extractors → detectors → normalize) → generate_issues
        → engine/_state/merge.py merge_scan → recompute_stats → state.json
        → reconcile_plan_post_scan → state.json (embedded plan)
review: intelligence/review prepare packets → external reviewing agent (no LLM
        call inside the package) → import issues → same merge_scan door
triage: engine/_plan/triage writes clusters/overrides/queue_order into the
        embedded plan in state.json; `plan apply` (contract: `plan schema`)
        materializes a bulk cluster/defer/queue payload through the same
        operations in one state transaction (validation-first; exit 2
        malformed / 3 gate-refused; completes nothing — its reconcile may
        regenerate auto-clusters, inject workflow synthetics, prune stale
        entries, and flip protected triage artifacts)
next:   state.json (work items + embedded plan) → build_execution_queue
        → build_work_queue → highest-priority item + coaching
```

Invariants you must not break:

- `merge_scan` is scoped by `lang` + `scan_path`; disappearances are held
  behind the **suspect guard** unless the detector demonstrably ran
  (`--force-resolve` bypasses). Precedence for open findings is operator
  disposition > tree evidence > absence inference: a scan-time exclusion
  stamps mechanical records `scan_excluded` (strict still charges them until
  an attested `amussis exclude` promotes them to `excluded`) even when their
  detector is suspect, while import-origin records stay with the import door
  and fall through to the deletion probe. Direct tree evidence outranks the
  guard: a source file that no longer exists resolves as `file_deleted` even
  when its detector is suspect, and the scan command sweeps the one
  `state.json` for languages with no sources left (a record-level merge
  runs with no `potentials`, so absence alone still cannot resolve anything).
  Scan merges resolve every origin; import merges leave review records to the
  import gate's own disposition.
- State persistence calls scoring, never the reverse.
- **Completion authority:** only explicit user actions (`plan resolve`,
  `plan skip --permanent`, `plan reopen`) complete queue items. Scans and
  review imports may add or reopen work but never silently complete it
  (`docs/development/QUEUE_LIFECYCLE.md`). Queue lifecycle: `scan → review → workflow →
  triage → execute → scan`; non-objective items carry ID prefixes
  `workflow::*`/`triage::*`/`subjective::*`/`strategy::*` (`SYNTHETIC_PREFIXES`
  in `engine/contracts/issues.py`, re-exported by `_plan/schema/constants.py`) plus `review::*`/`concerns::*` for
  review-imported work.
- All document writes are temp-file + `os.replace` (`safe_write_text`); state
  and plan additionally fsync, rotate `.bak` once per transaction, and lock in
  the fixed order **state → plan** (`mutate_state`, `mutate_state_and_plan`).
  Locks are not reentrant: a mutator must not call another write door.
- Phase failures degrade to reduced-coverage records, not crashes; scan exits
  non-zero only after everything is persisted.

## Key Directories

| Path | Purpose |
| --- | --- |
| `amussis/cli.py` | thin orchestrator: parser, `CommandRuntime` attach, handler dispatch, the single `CommandError`/`sys.exit` funnel; the `.amussis` symlink-traversal gates it calls live in `app/commands/helpers/state_tree_containment.py` |
| `amussis/app/commands/` | one package per command (24 registered in `app/commands/registry.py`), each exposing `cmd_<name>(args) -> None`; owns command routing, argparse-facing orchestration, confirmations, display and deterministic prompt builders — domain logic and state live below. Shared plumbing in `app/commands/helpers/` |
| `amussis/app/cli_support/` | parser construction; static `lang_manifest.py` (help text only, pinned to the live registry by test) |
| `amussis/base/` | L0 foundation: `config/`, `discovery/`, `output/`, `registry/`; scoring constants, optional-dependency probes, attestation/coercion helpers and other foundation modules |
| `amussis/engine/` | scan/score/plan/queue internals; `_`-prefixed packages are private |
| `amussis/intelligence/review/` | review packets, dimension payloads, import — **no LLM call happens here**; the reviewing agent is external to the package, which only prepares and consumes artifacts |
| `amussis/languages/` | `_framework/` plugin machinery + 31 `<lang>/` plugins with `review_data/*.json`; colocated language tests are packaged and collected by contract |
| `amussis/tests/` | test tree mirroring the package layout |
| `docs/` | documentation tree: runtime skill/scoring sources (`SKILL.md`, `scoring.md`), user reference (`reference/`), and contributor docs (`development/`) |
| `amussis/data/global/` | bundled byte-copies of `docs/SKILL.md` and `docs/scoring.md` (`make sync-docs`); never edit directly |
| `docs/reference/` | user-facing reference (`cli.md` incl. exit-code taxonomy, `trust.md`, `ci.md`, `stability.md`) |
| `docs/development/` | contributor internals docs — the depth this file routes to |
| `tools/ci/` | CI skip manifest and collection floor baseline (`expected_skips.toml`, `collection_baseline.toml`) |
| `tools/arch/` | architecture instruments — deliberately *not* under `amussis/tests/` |
| `.github/scripts/` | `scan_blobs.py` (binary gate), `roslyn_stub.py` (C# CI shim) |

**Where do I put this?** (`docs/development/PACKAGE_INTERNALS.md` is authoritative)

- New detector → `engine/detectors/` — pure algorithm, no language imports
- New command → `app/commands/` — command routing, argparse orchestration and UX (confirmations, display, prompts); domain logic and state belong below
- New language plugin → `languages/<name>/`, or scaffold with
  `amussis dev scaffold-lang <name>`
- Path/file helpers → `base/discovery/`; scoring constants →
  `base/scoring_constants.py`; shared enums/types → `base/enums.py`
- Oversized module → structural split: facade keeps the public names
  (`zone.py` → `zone_impl/`), new siblings stay ≤500 LOC
  (`engine/_state/progression_{events,io}.py`,
  `engine/_scoring/attribution_{diff,math}.py`,
  `engine/_plan/triage/strategist_{lifecycle,trajectories}.py`,
  `languages/rust/support_resolve.py`); monkeypatch seams target the
  module that looks the name up, not the one defining it.

**Plugin shape** — generic (23): one `languages/<name>/__init__.py` calling
`generic_tool_lang(name=..., extensions=[...], tools=[{label, cmd, fmt, id,
tier}], ...)` (example: `languages/zig/__init__.py`). Full (8): a package with
`class XConfig(LangConfig)`, `register()` calling `register_full_plugin`, plus
required `extractors.py`, `review.py`, `test_coverage.py`, `detectors/`,
`fixers/`, `tests/` — validated by `validate_lang_structure` /
`validate_lang_contract`.

## Development Commands

Setup (once), Python 3.11+:

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
make setup                    # editable install + CI tools + git hooks
pip install -e ".[full]"      # optional extras, needed for the full suite locally
```

Gates — run the narrow one for the area you changed, then `make ci-fast`
before calling work done; `make ci` before pushing:

| Command | What it runs |
| --- | --- |
| `make lint` | `ruff check .` |
| `make typecheck` | `python -m mypy` — scoped to an explicit `files` allowlist in `pyproject.toml`, **not the whole tree** |
| `make arch` | `lint-imports --config .github/importlinter.ini` |
| `make ci-contracts` | `test_ci_contracts.py` + one lifecycle `-k` invariant test |
| `make tests` | `pytest -q` over the configured testpaths |
| `make tests-full` | **identical invocation** — the only difference is install-side: CI installs `.[full]` first; locally you must too, or extras-dependent tests skip |
| `make ci-fast` / `make ci` | lint + typecheck + arch + ci-contracts + tests / + tests-full + package-smoke |
| `make scan-blobs` | binary/encoded-payload gate over all tracked files |
| `make package-smoke` | build wheel → twine check → install into throwaway venv → assert `docs/SKILL.md` and `docs/scoring.md` byte-match the bundled copies (POSIX-only) |
| `make sync-docs` | delete + re-copy `docs/SKILL.md` and `docs/scoring.md` → `amussis/data/global/` |
| `make arch-timing` / `make integration-roslyn` | scheduled CI only, never merge gates |

Practical notes:

- Gate targets never install anything — they stop with `CI tools missing`
  until `make setup` has run once.
- The Makefile prepends `.venv/bin` (`.venv/Scripts` on Windows) to `PATH`
  itself, so gates work even without activating the venv.
- `PYTEST_XML=foo.xml make tests` emits JUnit XML (CI consumes it for the
  skip-manifest check). To run one test file: `pytest -q <path>`, or
  `-k <pattern>`.
- Windows CI runs **without make**: `pip install -r requirements/ci.txt &&
  pip install -e ".[full]" -c requirements/full.txt && python -m pytest -q`.

## Code Conventions & Common Patterns

- **Typing.** `from __future__ import annotations` at the top of essentially
  every module. TypedDicts (mostly `total=False` + `Required`/`NotRequired`)
  for persisted/untrusted shapes (`StateModel`, `WorkItem`, `PlanModel`);
  frozen dataclasses for runtime values. mypy is **not** strict and covers
  only the explicit `files` allowlist in `pyproject.toml` — green typecheck
  says nothing about unlisted files.
- **Lint.** Ruff line-length 88, `select = ["E9", "F63", "F7", "F82"]` — a
  ratchet enabled as fixes land. Never pass `--select` on the command line or
  in the Makefile: the CLI flag overrides the config table and silently
  disables the gate.
- **Error handling.** `CommandError` and subclasses live in
  `amussis/base/exception_sets.py`, each carrying a `default_exit_code` and a
  machine `code` token. Exit codes: **0 success / 1 failure / 2 usage /
  3 blocked-gate / 130 interrupt** (`docs/reference/cli.md`). Helpers raise — they
  never call `sys.exit()`; `cli.main` is the single funnel (and emits machine
  error documents for `--json` commands). Example: `ScanRequiredError` →
  exit 3, "No scans yet. Run: amussis scan".
- **Output discipline** (`base/output/emit.py`): stdout is for payloads only
  (`emit_line`, `emit_document`); diagnostics go to stderr. `colorize` (`base/output/terminal.py`) gates
  on `isatty()` + `NO_COLOR`. `--output FILE` convention: the file is the
  artifact, stdout stays empty, existing file → `UsageError`.
- **No async anywhere.** The codebase is synchronous. Concurrency =
  bounded `ThreadPoolExecutor` pools + `subprocess` for external tools and the
  optional review follow-up scan. Runtime scoping uses `contextvars`
  (`base/runtime_state.py::runtime_scope`, `RuntimeContext`).
- **Bounded subprocess execution.** External tool commands use
  `base/process_runner.py::run_bounded()` (not a fresh invocation helper): it
  processes bounded stdin/output, drains pipes, and kills the process tree at
  per-call or shared scan deadlines. Timeouts/degraded/truncated output must
  not become clean-zero findings. Bare executables resolve outside the scan
  root; `shell=True` stays refused.
- **Tool-execution declarations.** Every external-tool phase declares the
  actual `tool_capabilities` it uses (or an explicit empty tuple for inert
  tools). Missing/invalid declarations fail closed under
  `--untrusted-project`; the per-invocation
  `--allow-tool-execution <capability>` grants come only from the operator,
  never scanned-project configuration. The vocabulary and gate live in
  `base/tool_execution_policy.py`; follow-up scans preserve only established
  parent consent. Descriptors and guards are audited by test.
- **Imports.** Plain imports by default. Function-local imports are the normal
  way to break a cycle (e.g. `registry.py::_build_handlers` imports all
  `cmd_*` inside the function); `importlib` is reserved for genuinely dynamic
  targets (plugin discovery, optional deps). `intelligence/review/__init__.py`
  uses PEP-562 lazy `__getattr__`. `base/__init__.py` deliberately exports nothing —
  import concrete helpers from submodules.
- **Registries, not injection frameworks.** Detectors self-register into
  `base/registry/` (`register_detector(DetectorMeta)`, static catalog in
  `catalog_entries.py`); scoring policy stays in step via
  `on_detector_registered` callbacks — that's how base avoids importing
  engine. Detector→language behavior crosses layers only through
  `engine.hook_registry.get_lang_hook(...)` — the documented, budgeted seam.
  Language plugins self-register via `load_all()` discovery with per-plugin
  failure isolation; user plugins in `.amussis/plugins/` are trust-gated per
  file by sha256.
- **Naming/shape contracts.** A bare `detect_*(data, config) -> list[dict]`
  returns findings only. Status-carrying variants take the `_result` suffix
  and return their subject's carrier: `detect_deprecated_result` and
  `detect_dead_exports_result` carry run status, `detect_unused_result`
  returns its reason tuple, `detect_with_ruff_smells_result` and
  `detect_with_knip_result` return their tool report. Phase runners:
  `phase_<name>(path, lang) -> tuple[list[Issue], dict[str, int]]`.
  Commands: `cmd_<name>(args: argparse.Namespace) -> None`.
  `render_*` writes to stdout and returns `None`; a function that returns text
  or an object is `format_*`.
  `LangConfig` is the static per-language contract; `LangRun` is the
  per-invocation mutable runtime (zone_map, dep_graph, complexity_map) —
  mutable state belongs on `LangRun`, never on `LangConfig`. Issue IDs are
  `detector::relpath::name`, built by `engine/contracts/issues.py::make_issue`.
- **State ownership.** Persisted schema is owned by `engine/_state/`
  (`CURRENT_VERSION = 7`, with the plan embedded under `state["plan"]`) and
  `engine/_plan/schema/` (`PLAN_VERSION = 8`); legacy `plan.json` is folded on
  load and archived after the first unified write. The root `state*.py` modules
  are compatibility facades. **Command modules never introduce ad-hoc persisted
  fields.** Everything the tool remembers lives
  under `.amussis/`; durability guarantees are enumerated in
  `docs/development/ARCHITECTURE.md` §5. Operator-scoped config lives outside the project
  (`~/.config/amussis/config.json`); `OPERATOR_SCOPE_KEYS` decide what the
  tool *does* — a scanned repo cannot set them, and `config set` is
  deny-by-default in operator scope. The fourteen keys are `trust_plugins`,
  `trusted_plugins`, `trusted_dimension_overlays`, `commit_pr`, `exclude`,
  `target_strict_score`, `badge_path`, `ignore`, `ignore_metadata`,
  `zone_overrides`, `bandit_skip_tests`, `large_files_threshold`,
  `props_threshold` and `allow_jscpd_npx` (`commit_pr` decides which pull
  request a `gh` write targets and `allow_jscpd_npx` gates the pinned
  `npx jscpd` fallback; both deny by default).
- **Optional dependencies degrade gracefully.** No tree-sitter → generic
  plugins fall back to tool-only mode; no bandit → Python security depth is
  skipped with reduced score confidence. Never hard-fail on a missing extra.
- **Ratchet culture.** Anything that may only shrink (upward edges, facade
  bypasses, cycle budgets, lint rules) is pinned by a test, and
  `test_ratchet_assertions_still_exist` fails if you delete or rename a guard
  without removing it from the pinned set in the same commit. When a budget
  changes, update `docs/development/ARCHITECTURE.md` in the same change — "a stale map is
  worse than no map."

## Important Files

Depth routing — read these before non-trivial work in their area:

| File | Why it matters |
| --- | --- |
| `docs/development/ARCHITECTURE.md` | authoritative decision record: layers, budgets, state durability guarantees, pipeline map |
| `docs/development/PACKAGE_INTERNALS.md` | layout, domain glossary (Finding/Tier/Zone/Dimension/Phase/Concern/Plan), contracts, non-obvious behavior |
| `docs/development/QUEUE_LIFECYCLE.md` | the queue phase cycle and completion authority |
| `docs/development/DEVELOPMENT_PHILOSOPHY.md` | agent-first stance, no-compat rule, score honesty |
| `amussis/base/exception_sets.py` | the error taxonomy; extend it rather than inventing ad-hoc exits |
| `amussis/app/commands/registry.py` | the 24-command handler map; new commands register here |
| `amussis/app/skill_docs.py` | the `SKILL_VERSION` stamp constant — see docs discipline below |
| `tools/arch/arch_graph.py` | **the** layer definition — `layer_of()` wins over every doc |
| `tools/arch/facade_baseline.json` | pinned facade-bypass counts; may only shrink |
| `amussis/conftest.py` + `amussis/tests/_hermetic_state.py` | the test hermeticity layer — read before writing any test |
| `tools/ci/expected_skips.toml` | skip manifest enforced in both directions + collection floors |
| `requirements/ci.txt` | pinned CI toolchain; a CI-only failure is usually a version/extras difference, not a wrong test |
| `CHANGELOG.md` | user-visible changes need an `[Unreleased]` bullet (Keep a Changelog) |

## Runtime/Tooling Preferences

- **Python ≥ 3.11** (CI tests 3.11 only), setuptools backend, hardcoded
  version. Console script: `amussis = amussis.cli:main`; `python -m amussis`
  works too.
- **Standard-library-only base install** (`dependencies = []`); everything
  heavy is an optional extra (`treesitter`, `csharp-xml`, `python-security`,
  `scorecard`, `plan-yaml`); `full` is contract-tested to include every
  optional dependency group (containment, not exact-set equality).
- **pip + venv + make** is the development interface on POSIX and Windows
  (Git-bash make; `package-smoke` is POSIX-only). No Node/Bun/uv needed for
  development. `.devcontainer/devcontainer.json` creates a Python 3.11
  environment with `.venv`, `make setup`, and `[full]` extras; `.editorconfig`
  and `.python-version` (3.11) keep editors aligned with CI.
- **CI topology** (`.github/workflows/ci.yml`): the 8 required contexts on
  `main` are lint, typecheck, arch-contracts, ci-contracts, blob-scan,
  tests-core, tests-full, package-smoke (`docs/development/ci_plan.md` is the contract
  of record); `tests-windows` and `tests-py313` (Python 3.13 early-warning) run the full suite but are not required.
  `integration.yml` (Roslyn, arch-timing) is scheduled/non-blocking and
  opens a deduplicated issue on scheduled failure; `codeql.yml` runs on
  push/pull_request/weekly schedule (reporting, never required). All
  action references are SHA-pinned and `requirements/ci.txt` is fully
  `==`-frozen (Dependabot-maintained, `.github/dependabot.yml`).
  Workflow↔contract coherence is itself test-pinned.
- **Never commit `.amussis/`** — it is per-project scan state. Never run
  `amussis scan` against this repository root in a check (it writes
  `.amussis/`); use a fixture under `tmp_path` with `--path`.
- **No binaries/archives/encoded payloads in the tree.** Genuine exceptions
  need a sha256 row in `.github/blob-allowlist.txt`; the gate runs in the
  pre-commit hook (`--staged`) and in CI (`--all`).

## Testing & QA

- **pytest only** (`pytest==9.2.0` pinned in CI) — no pytest-cov/xdist/asyncio
  plugins, no `addopts`, no coverage tooling anywhere. "Coverage" here means
  test-presence gates, not line coverage.
- **Hermeticity is enforced, not conventional** — read this before writing any
  test. `amussis/conftest.py` + `amussis/tests/_hermetic_state.py` install:
  autouse per-test sandboxes for state directory and operator config, hostile
  env-var removal, and a `sys.addaudithook` **write guard** armed before
  collection: any write resolving into the real `.amussis/` raises
  `StateWriteViolation` — deliberately a `BaseException` so production
  `except Exception` can't swallow it. A second audit-hook channel intercepts
  **subprocess spawns**: a Python-interpreter child whose cwd/env would let it
  escape the per-test sandbox fails the test (non-Python children — git, cargo,
  shells — cannot resolve `.amussis` state by themselves and are deliberately
  out of scope). Children inherit the sandbox marker from
  `child_sandbox_env()` automatically; a test that builds an explicit child
  `env` must thread it through.
  Use the fixtures (`set_project_root`, `tmp_path`); never point a test at the
  checkout. Tests that legitimately read the real tree (arch ratchets,
  `test_bundled_sync`) are pinned exceptions — `get_project_root()` is
  deliberately not re-rooted.
- **Test integrity is machine-checked** (`test_test_integrity.py`): no
  zero-assertion tests (a does-not-raise contract test must still assert the
  contract shape, e.g. `assert fn(...) is None`, or use `pytest.raises`), no
  assertions hidden inside `pytest.raises` bodies or unmarked helper functions,
  no aliased pytest skip spellings that dodge the skip manifest. Test and
  helper names are descriptive prose — never cite audit rounds, development
  phases, or external process names in any committed artifact.
- **Layout mirrors source**: regression tests go next to existing tests for
  the area. Every **full-depth** plugin must ship a `tests/` package with
  `__init__.py` + at least one `test_*.py`; every colocated language test
  directory, including one for a generic plugin, must appear in `testpaths`
  (enforced by `test_lang_test_layout.py` — add new dirs there manually).
- **A bug-pinning test must fail before the fix and pass after it.**
  `test_test_integrity.py` meta-gates the suite: no callable-only tests, no
  always-true asserts, no uncollectable functions, no orphaned `*_cases.py`
  modules — and it proves each rule bites with self-probes.
- **Skips are governed two ways** by `tools/ci/expected_skips.toml`: an uncovered
  skip fails CI, and a stale entry fails too. Collection floors
  (`min_collected_core`/`min_collected_full`) prevent deselecting-to-green.
  Never broadly skip to get a run green. Extras-dependent tests use
  module-level `pytestmark = pytest.mark.skipif(...)` capability probes; CI
  asserts `tree_sitter_language_pack` imports in the full job.
- **Contract tests**: `amussis/tests/commands/test_bundled_sync.py`
  byte-compares `docs/SKILL.md` and `docs/scoring.md` against bundled copies and pins `SKILL_VERSION` to
  the stamp in `docs/SKILL.md`; `make ci-contracts` pins workflow↔Makefile↔pyproject
  coherence (job↔target binding, pip pins, timeouts, extras groups);
  `tools/arch/` pins layering, cycles, facades, and the lifecycle-signals
  equivalence.
- **Docs discipline**: edit the runtime documents `docs/SKILL.md` and
  `docs/scoring.md` only; run `make sync-docs` after changing them (the
  pre-commit hook does it automatically when either runtime document is
  staged). Other documentation (`docs/reference/`, `docs/development/`,
  `docs/README.md`) is repository-only and is not bundled. Changes to
  `docs/SKILL.md` must bump `SKILL_VERSION` in
  `amussis/app/skill_docs.py` **and** the
  `<!-- amussis-skill-version: N -->` stamp in `docs/SKILL.md` together — the
  stamp is how a reader tells which version of the skill they hold.
- **Commits**: conventional subjects — `fix: …`, `feat(scope): …`, `docs: …`,
  `chore: …`; describe the change, not the process that produced it; one
  logical change per commit/PR. Fill in `.github/PULL_REQUEST_TEMPLATE.md` and
  list the gates you ran.
