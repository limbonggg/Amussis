# Amussis — Technical Internals

Traditional tools catch mechanical issues — linters, formatters, dead code finders. Amussis wraps those but the point is **subjective analysis**: structured LLM prompts about architecture, design quality, and convention consistency, tracked as scored findings. The score weights subjective findings heavily because that's what actually moves the needle. See the top-level README for philosophy and usage.

## Directory Layout

```
amussis/
├── cli.py              # Argparse, main(), CommandError → exit-code mapping
├── state.py            # Legacy frozen re-export surface over the canonical state doors
├── state_io.py         # Public state persistence + schema facade
├── state_scoring.py    # Public score-only state facade
├── app/                # L6  CLI layer
│   ├── cli_support/    # Parser construction, static language manifest
│   ├── commands/       # One package per command — routing, confirmations/display/prompts
│   └── output/         # Terminal/HTML/scorecard rendering
├── base/               # L0  Foundational infrastructure
│   ├── config/         # Project + operator configuration
│   ├── discovery/      # Path resolution, file discovery, atomic writes
│   ├── output/         # Colorize, issues rendering, best-effort failure log
│   ├── registry/       # Canonical detector registry
│   └── search/         # Grep, query engine
├── engine/             # L1/L4  Scan, score, plan, queue internals
│   ├── contracts/      # L1  Public contracts: zones, issues, plan types, state reads, coverage types, snapshot exports
│   ├── detectors/      # L1  Generic algorithms (zero language knowledge)
│   ├── _concerns/      # Concern grouping
│   ├── _plan/          # Plan persistence, schema, sync, lifecycle, triage domain
│   ├── _scoring/       # Scoring policy, detection, results, subjective
│   ├── _state/         # State schema, persistence, merge, resolution
│   ├── _work_queue/    # Canonical queue snapshot and queue assembly
│   ├── planning/       # Read-only plan rendering and selection
│   ├── concerns.py     # Public concerns generation/types facade
│   ├── hook_registry.py # Detector-safe language hook registry
│   ├── plan_state.py   # Public plan state/schema/policy facade
│   ├── plan_ops.py     # Public plan mutation facade
│   ├── plan_triage.py  # Public triage commands/prompts facade
│   └── work_queue.py   # Public work-queue facade
├── intelligence/       # L5  Subjective/narrative/review domain
│   ├── narrative/      # Coaching: phase/headline/actions/reminders
│   ├── review/         # Review packets, context, dimension payloads, import
│   └── integrity.py    # Light staleness helpers (loads without review/)
├── languages/          # L2/L3  Language plugins (auto-discovered, see languages/README.md)
│   ├── _framework/     # L2  Shared plugin framework, generic_lang(), tree-sitter
│   ├── framework.py    # L3  Public runtime facade over _framework (module, not a package)
│   ├── python/, typescript/, csharp/, cxx/, dart/, gdscript/, go/, rust/   # 8 full plugins
│   └── ruby/, java/, ... (23 generic plugins)
└── data/global/        # Bundled copies of docs/SKILL.md and docs/scoring.md
```

`amussis/tests/` is the test tree and `amussis/data/` is shipped payload —
neither is placed in the layer model (both are excluded from the architecture
scan). The authoritative layer model, the import rules it enforces, the facade
budgets and the on-disk durability guarantees are in
[`ARCHITECTURE.md`](ARCHITECTURE.md).

## Architecture

Seven layers, assigned mechanically by `arch_graph.layer_of()` in
`tools/arch/arch_graph.py`. That function is the
definition; the list below is a summary of it.

```
L0  base/                     Foundational infrastructure: paths, config, enums,
                              output, detector registry. No product knowledge.
L1  engine/contracts/         Public contracts: zones, issues, plan types, state reads, coverage types, snapshot exports.
    engine/detectors/         Generic algorithms. Data-in, data-out. Zero language imports.
L2  languages/_framework/     Shared contracts/helpers. Normalize raw results → tiered findings.
L3  languages/<name>/         Language config + phases + extractors + detectors + fixers.
L4  engine/                   Everything else under engine/: _state, _plan, _scoring,
                              _work_queue, _concerns, planning, hook_registry, and the
                              public plan/queue facades.
L5  intelligence/             Subjective review, narrative coaching, integrity helpers.
L6  app/                      CLI surface: parser, command routing, confirmations/display/prompts.
    cli.py, __main__.py       Entry points — placed at L6, nothing below them imports them.
```

`amussis/state_io.py`, `state_scoring.py`, `state_score_snapshot.py`,
`state_ops.py` and `state.py` are **unplaced** (the model's `ROOT` sentinel):
they are the 1.x state shims, imported from every layer, and calling them "app
layer" would launder real violations. Edges into them are budgeted per source
layer instead.

**Import direction**: an inner layer imports only from layers below or equal to
its own; an edge to a strictly higher layer is an *upward* edge. Runtime upward
edges are capped at 5 with a per-target breakdown that may only shrink. Inside
a layer there is no direction rule — `_state`, `_plan` and `_scoring` are one
deliberate cluster. Detectors needing language-specific behavior use
`engine.hook_registry` (currently the test-coverage detector's
`resolve_lang_hook(lang, "test_coverage")` call), which is the single
budgeted L1→L4 crossing for that purpose; hook registration itself lives
in the language framework registry state, not in the seam module.

**What enforces it**: `make arch` (import-linter) enforces three contracts —
runtime code must not import `amussis.tests`, `engine` must not import `app`,
and `intelligence` must not import `app`. The layer model, cycle budgets,
upward-edge cap and facade ratchet are enforced by
`tools/arch/test_arch_boundaries.py`, which runs under `make tests`. Two
directions are held at **zero** by AST scans: `engine/detectors/` never imports
`amussis.languages`, and `engine/planning/` never imports `engine._plan`. See
[`ARCHITECTURE.md`](ARCHITECTURE.md) for the full decision table, the
per-layer root-edge budgets and the facade budgets
(`python tools/arch/facade_lint.py --check`).

## Domain Glossary

- **Finding** (an *issue* in code): A detected problem. `WorkItem` `TypedDict` in `engine/contracts/issues.py`, re-exported by `state_io.py`. Its common fields include `id`, `detector`, `file`, `tier`, `status`, `summary`, and `detail` (there is no universal `category` or `description` field).
- **Detector**: A named analysis algorithm. Registry is the `base/registry/` package — `DETECTORS` / `register_detector(DetectorMeta)` in its `__init__`, seeded from the static catalog and kept in step with the scoring policy via `on_detector_registered` / `on_detector_unregistered`.
- **Tier**: How the fix lands, not how bad it is — `AUTO_FIX`(1), `QUICK_FIX`(2), `JUDGMENT`(3), `MAJOR_REFACTOR`(4). Enum in `base/enums.py`.
- **Zone**: File intent classification — production/test/config/generated/script/vendor. Deterministic path-based.
- **Dimension**: A scored quality axis. Mechanical dimensions (File health, Code quality, Duplication, Test health, Security) are scored by automated detectors; subjective dimensions (naming, structure, patterns, etc.) are scored by review.
- **Phase**: A scan stage — structural, style, security, etc. Each phase runs extractors → detectors → normalization.
- **Narrative**: Coaching layer that computes phase/headline/actions/reminders from scan state.
- **Concern**: A logical grouping of related findings (e.g. "unused code in auth module").
- **Plan**: Prioritized work queue embedded in `.amussis/state.json` — ordered, clustered, with overrides.

## Data Flow

```
scan:    LangConfig → LangRun(phases) → generate_issues() → merge_scan() → state.json
plan:    state → reconcile → state.json (embedded ordered queue, clusters, deferred items)
review:  state + plan → prepared packets → external agent → import issues → merge
fix:     LangConfig.fixers → fixer.fix() → resolve in state
next:    state + plan → highest-priority item with coaching
detect:  LangConfig.detect_commands[name](args) → display
```

## Contracts

**Detector**: `detect_*(data, config) → list[dict]` — generic algorithm, no language assumptions.

**Phase runner**: `phase_<name>(path, lang) → tuple[list[Issue], dict[str, int]]` — thin orchestrator calling extractors → generic algorithms → normalization. Scaffolded plugins ship a `_phase_placeholder` with the same shape.

**LangConfig**: Static language contract. Owns phases, detectors, thresholds, hooks.

**LangRun**: Per-invocation runtime wrapper (`_framework/runtime_support/runtime.py`) carrying mutable state (zone_map, dep_graph, complexity_map). Phases execute against LangRun, not LangConfig.

## Rules

- Entry command modules stay thin — behavioral logic in delegated modules
- Prefer narrow plan surfaces (`engine.plan_state`, `engine.plan_ops`, `engine.plan_triage`, `engine.planning`) over `engine._plan` in new code
- Function-local imports are the normal way to break an import cycle (see `engine/planning/__init__.py`, `engine/_state/__init__.py`); `importlib` is used where the target is genuinely dynamic — plugin discovery, optional dependencies, and per-language fixer/visitor modules. Neither pattern is enumerated or linted, so prefer the plain import when the cycle allows it
- Persistent schema is owned by `engine/_state/`; `state.py` is compatibility-only. Command modules don't introduce ad-hoc persisted fields
- Test monkeypatch seams use `raising=True` when replacing an existing attribute so renames fail loudly; deletion helpers (`delenv`/`delitem`) keep their default `raising=False`
- `LangRun` owns per-run mutable state, not `LangConfig`
- `base/` imports nothing from a higher layer. The one pinned lazy edge to `intelligence.review.dimensions.data` lives in `engine/contracts/review_dimensions/providers.py`, budgeted by the architecture ratchet. Do not add a second — see [`ARCHITECTURE.md`](ARCHITECTURE.md) §3.

## Where Do I Put This?

- **New detector**: `engine/detectors/` — pure algorithm, no language imports
- **New command**: `app/commands/` — command routing, argparse orchestration and UX (confirmations, display, prompts); domain logic and state belong below
- **New language plugin**: `languages/<name>/` — implement `LangConfig`, add phases
- **Path resolution / file helpers**: `base/discovery/`
- **Scoring constants**: `base/scoring_constants.py`
- **Configuration helpers**: `base/config/`
- **New enum / shared type**: `base/enums.py`

## Non-Obvious Behavior

- **State scoping**: `merge_scan` only auto-resolves findings matching the scan's `lang` and `scan_path`. A Python scan never touches TS state.
- **Suspect guard**: Disappearances are held unless the detector has evidence of having run this cycle — normally a per-detector inventory of what ran; the fallback heuristic is "previously had ≥3 open findings, reports none now". Bypass: `--force-resolve`.
- **Scoring**: Weighted by finding confidence (high 1.0, medium 0.7, low 0.3); `test_coverage` is weighted by file LOC instead. Strict score penalizes both open and wontfix.
- **Cascade effects**: Fixing one category (e.g. unused imports) can surface work for the next (unused vars). Score can temporarily drop.
- **Tree-sitter optional**: All tree-sitter features degrade gracefully. Without `tree-sitter-language-pack`, generic plugins fall back to tool-only mode.
- **Bandit optional for Python depth**: Without `bandit`, Python-specific security checks are skipped; scan surfaces preflight/post-scan coverage warnings and marks score confidence reduced for security.
