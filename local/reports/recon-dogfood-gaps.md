# Recon: Amussis self-health + gap inventory

> Written for `/home/viclatez/Project/Amussis/local/reports/recon-dogfood-gaps.md` (main agent: persist this text verbatim).
> Recon only — no solutions. [INFERENCE] marks judgement calls; everything else is anchored to file:line.

## 0. Self-scan (Task 1) — NOT EXECUTED (blocked)

This recon session is read-only: its toolset contains no shell/exec and no write/edit function, so the prescribed `cp/rsync …` + `AMUSSIS_ROOT=/tmp/dogfood-scan amussis scan …` cannot be invoked from here, and this report file cannot be created from here. No strict score is invented.

Exact commands for the main agent (never scan the repo root — it writes `.amussis/`; AGENTS.md:"Never run `amussis scan` against this repository root"):

```bash
mkdir -p /tmp/dogfood-scan
rsync -a --exclude tests --exclude .venv --exclude __pycache__ --exclude .amussis --exclude .git amussis/ /tmp/dogfood-scan/amussis/
# fallback: mkdir -p /tmp/dogfood-scan/amussis && cp -a amussis/. /tmp/dogfood-scan/amussis/
AMUSSIS_ROOT=/tmp/dogfood-scan amussis scan --path /tmp/dogfood-scan --profile ci --no-badge
AMUSSIS_ROOT=/tmp/dogfood-scan amussis status --json
# if the mid-queue gate refuses (exit 3): amussis scan --measure-only  (reference/cli.md:45-51)
```

Record: `strict_score`, `objective_score`, `dimension_scores`, `scan_coverage` (reference/ci.md:38-41), top detectors by open count, biggest clusters (file/detector). Detector/dimension vocabulary to expect: 46 catalog detectors (amussis/base/registry/catalog_entries.py:8-518) across mechanical dimensions File health / Code quality / Duplication / Test health / Security (docs/scoring.md:68-76). [INFERENCE] Expected hot spots by static size alone: `structural` on the >500-line grandfathered modules (§1.2), `smells`/`unused` in languages/python + typescript, `dupes` across _framework/base/shared_phases*.

## 1. Structural pressure points (Task 2) — top 5

### 1.1 Runtime upward edges: 5/5, every per-target pin full
- Evidence: `MAX_RUNTIME_UPWARD_EDGES = 5` and `RUNTIME_UPWARD_BY_TARGET` all at ceiling — hook_registry 1, intelligence.integrity 1, intelligence.review.dimensions.data 2, languages.framework 1 (tools/arch/test_arch_boundaries.py:181-190). Measured now = 5, ceiling = 5 (dev/ARCHITECTURE.md:125-135).
- Neighbouring caps also spent: runtime SCC 3 modules / budget 3 (`MAX_RUNTIME_MODULES_IN_CYCLES`, test_arch_boundaries.py:85-99); cross-layer cycle budget 0 with 0 measured — any cross-layer cycle, runtime or type-only, fails (`MAX_STATIC_CROSS_LAYER_MODULES = 0`, :103-121).
- Blast radius: any new inner→outer runtime import fails `make tests`. The 2-edge `intelligence.review.dimensions.data` pin is the fattest single allowance.
- Effort guess: M (each edge needs a seam inversion, not a deletion).

### 1.2 Filesize baseline: 55/55 files, per-file ceilings pinned at current size
- Evidence: `MAX_BASELINE_FILES = 55` (tools/arch/test_filesize_ratchet.py:39); baseline holds exactly 55 oversized modules (tools/arch/filesize_baseline.json); every entry is pinned in `MAX_BASELINE_LINES` (:48-99) so regeneration cannot legitimize growth. Largest grandfathered: `intelligence/review/importing/parse.py` 1140, `engine/_state/merge_issues.py` 1005, `engine/_state/persistence.py` 928, `engine/_state/schema.py` 918 (pin says 976 — baseline/pin mismatch worth a look), `languages/python/detectors/import_linter_adapter.py` 914, `languages/python/test_coverage.py` 805, `engine/detectors/dupes.py` 793, `app/commands/review/importing/cmd.py` 789, `base/discovery/source.py` 772. The 500-line convention (dev/ARCHITECTURE.md:230-245) is breached by 55 production modules.
- Blast radius: these 55 files are the structural-debt clusters a self-scan's `structural` detector will charge; the two _state merge/persistence/schema files sit on every scan-critical path.
- Effort guess: L per file (facade-split pattern exists: zone.py → zone_impl/, AGENTS.md internals table).

### 1.3 ROOT (state-shim) edges saturated except L4
- Evidence: ceilings L0 1 / L2 10 / L3 13 / L4 7 / L5 16 (tools/arch/arch_graph.py:56-64); measured now L0 1, L2 10, L3 13, L4 6, L5 16 (dev/ARCHITECTURE.md:155-161). Four of five budgeted sources are at ceiling; only L4 engine has 1 edge of headroom. L6 (155) and root→root (7) are deliberately unbudgeted.
- Blast radius: importing a root `state*` door from base/framework/plugin/intelligence is frozen; new cross-layer state access must route via L1 contracts ports or `engine.state_api` (dev/ARCHITECTURE.md:383-389).
- Effort guess: M (consumer-by-consumer rerouting; a prior cycle moved intelligence consumers this way, state bypasses 331→178).

### 1.4 Facade bypasses pinned at ceiling: scoring 25/25, state 14/14, plan 2/2
- Evidence: `MAX_BASELINE_PAIRS = {work_queue:0, plan:2, state:14, scoring:25, concerns:0, framework:0}` (tools/arch/test_arch_boundaries.py:381-388) exactly equals tools/arch/facade_baseline.json counts; table at dev/ARCHITECTURE.md:205-212. Scoring bypasses concentrate in `_work_queue.ranking`, `_state.filtering`, `_state.merge`, `planning.render` reaching into `_scoring.*`; state bypasses in `_plan.* → _state.schema/filtering` and `_work_queue.* → _state.filtering`.
- Blast radius: private-package discipline holds everywhere except the _state/_scoring/_plan triangle — the same cluster §1.2's largest files live in.
- Effort guess: M–L (extend `engine.state_api` doors / contracts ports per consumer).

### 1.5 One new top-level package is invisible to every ratchet
- Evidence: dev/ARCHITECTURE.md:473-479 (§7): "a new **top-level** package is ROOT as a *source*, which no ratchet sees — placing it is a review-time obligation". `layer_of()` returns ROOT for any unrecognised top package (arch_graph.py:85-100); ROOT edges are only budgeted by source layer for known layers.
- Blast radius: structural drift by addition, silent until a human notices.
- Effort guess: S to pin known top-level packages in a test once noticed; ongoing vigilance otherwise.

## 2. Lens / language completeness (Task 3)

Tiers (amussis/languages/README.md:4-46; AGENTS.md plugin shape): **8 full** = python, typescript, csharp, cxx, dart, gdscript, go, rust. **23 generic** = ruby, java, kotlin, swift, php, scala, elixir, haskell, javascript, bash, lua, luau, perl, clojure, zig, nim, powershell, r, erlang, ocaml, fsharp, julia, scss — single-file `generic_tool_lang(...)` declarations (amussis/languages/_framework/generic_parts/plugin.py:32-88) wrapping one external tool each, + optional tree-sitter when the pack is installed (README.md:24-46).

What every plugin gets (README.md:48-56): security scanning, subjective review, boilerplate+dup detection, zone classification, scoring integration. Generic+tree-sitter adds (README.md:58-70): extraction→dupes, import graph→coupling/orphan/cycles, test-coverage mapping, AST complexity, god-class, cohesion, unused imports, signature variance, AST smells. Full adds (README.md:72-78): custom per-line smells, language-aware fixers, custom review dimensions, hand-tuned coupling/deps, framework detectors.

Depth is uneven *within* the "full" tier — file evidence:

| Plugin | Custom detector modules | Fixers | Review overlay | Verdict |
|---|---|---|---|---|
| python | 16+ in `detectors/` (bandit, ruff×3, coupling_contracts, complexity, smells_ast/ (12), dict_keys/ (5), deps×4, facade, mutable_state×2, private_imports, responsibility_cohesion, uncalled, unused, unused_enums) | `fixers/__init__.py` only | yes | Deepest |
| typescript | 11 (+ patterns/ 3, security/ 5, smells/ 6, react/ 5, deps/ 3) | 9 real modules (if_chain, useeffect, logs×3, imports, params, vars, syntax_scan…) | yes | Deep |
| rust | 6 (api, cargo_policy, safety, smells, smells_catalog, deps) + tools×3 | `fixers/__init__.py` only (but catalog has crate-imports/cargo-features/readme-doctests fixers) | yes | Medium |
| csharp | deps×5 + security | empty shell | yes | Thin-full |
| cxx | deps, security, security_tools | empty shell | yes | Thin-full |
| go | deps only (316 lines, documented scope limits: root-module only, no build-tag selection — go/detectors/deps.py:1-43) | empty shell | yes | Thin-full |
| dart | deps only | empty shell | yes | Thin-full |
| gdscript | deps only | empty shell | yes | Thin-full |
| javascript (GENERIC) | — (ESLint only) | tool `fix_cmd` (eslint --fix) + zone_rules + frameworks + test_coverage_module | none (test_coverage.py only) | [INFERENCE] Practically deeper than go/dart/gdscript |
| r (GENERIC) | detectors/smells.py + smells_catalog.py (custom phase) | tool fix_cmds (air/jarl) | yes (dimensions.override.json) | Mid-generic |
| kotlin (GENERIC) | — | real `kotlin/fixers.py` (ktlint two-pass stdin) | none | Notable fixer without full status |

Weakest mechanical coverage by usage reality [INFERENCE, ordered]:
1. **SCSS** — stylelint-only, `treesitter_spec=None` explicit opt-out: "this plugin stays tool-only" (amussis/languages/scss/__init__.py:1-26). No AST phases at all.
2. **Java** — `depth="minimal"`, checkstyle-only in the README table; no custom detectors, no PMD in-plugin (PMD threads env exists in reference/ci.md:50-52 but Java remains generic).
3. **R** — README table lists tools="—" (stale: __init__.py now declares air+jarl+lintr+custom smells+test_coverage, depth="shallow"). Doc/coverage skew.
4. **Single-tool generics** (swift/swiftlint, bash/shellcheck, lua/luacheck, luau/selene, perl/perlcritic, nim/`nim check`, powershell/PSScriptAnalyzer, julia/JuliaFormatter, clojure/clj-kondo, erlang/dialyzer, fsharp/`dotnet build`, scala/`scalac`, haskell/hlint, ocaml/compiler, zig/`zig build`, php/phpstan, ruby/rubocop): mechanical lens = that one tool's findings mapped to tiers + (with the extra installed) generic tree-sitter phases; without `tree-sitter-language-pack` they degrade to tool-only (AGENTS.md optional-deps note; dev/expected_skips.toml:38-173 lists 50+ such skips). Several tools are compilers/formatters rather than linters (`nim check`, `scalac`, `zig build`, JuliaFormatter), so the "detector" signal is thin.
5. **Thin-full five** (csharp/cxx/go/dart/gdscript): custom value is deps (+security for csharp/cxx); no language-specific smell phases, no fixers — their mechanical score rests mostly on the same generic phases a generic plugin gets, plus tool adapters.

Detector/dimension inventory: 46 catalog detectors (catalog_entries.py:8-507) — mechanical dims: File health (structural), Code quality (unused, logs, exports, smells, orphaned, uncalled_functions, unused_enums, flat_dirs, naming, single_use, coupling, facade, props, react, nextjs, next_lint, patterns, dict_keys, signature, clippy_warning, clippy_pedantic, cargo_error, rust_*, global_mutable_config, private_imports, layer_violation, responsibility_cohesion, stale_wontfix, deprecated, stale_exclude), Duplication (dupes, boilerplate_duplication), Test health (test_coverage, rustdoc_warning, rust_doctest, rust_thread_safety, review, subjective_review), Security (cycles, security); plus `concerns` under Design coherence (docs/scoring.md:68-76). Subjective: 20 default dimensions (dimensions.json default_dimensions; weights in docs/scoring.md:84-105, sum 123); per-language overlays exist for python, typescript, rust, gdscript, go, dart, elixir, cxx, csharp, php, r (review_data/dimensions.override.json) — the other 20 languages ride the shared defaults.

## 3. Open loops from docs (Task 4)

| # | Loop | Evidence | Blast radius | Effort guess |
|---|---|---|---|---|
| a | Scan-side declared-detector plumbing + label-fallback crash arm remain follow-ups (merge_scan potentials) | dev/ARCHITECTURE.md:426-435 ("remain follow-ups — see local/reports/w6-statemerge.md") | Partial scans only grow potentials → stale denominators accumulate indefinitely; full scan wholesale-replaces | M |
| b | External review runner removed; pi-first rebuild planned | dev/ARCHITECTURE.md:448-452 ("The external-runner subprocess layer was removed; a pi-first rebuild is planned") | Review is prepare/import-only; no in-package runner today | L |
| c | No true incremental/diff-only scanning | reference/ci.md:58-61 ("True incremental or diff-only scanning is not the supported model yet") | CI must scan full codebase; monorepo = job per path | L |
| d | No operator-facing custom review dimensions (per-repo) | docs/scoring.md:112 ("does not exist today (no config or CLI hook loads project-local dimension files)") | House-style dimensions need a package-source overlay, not a repo drop-in | M |
| e | Full reconcile only during scan; review import does not run post-scan reconcile/cluster regeneration | dev/DEVELOPMENT_PHILOSOPHY.md:56 | Imported review work waits for next scan to fully reconcile | M |
| f | Doc drift: PACKAGE_INTERNALS claims upward edges "capped at 25" | dev/PACKAGE_INTERNALS.md:85 vs tools/arch/test_arch_boundaries.py:181 (=5) | Misleads contributors about headroom that does not exist | S |
| g | Doc drift: R tools listed as "—"; _state/schema.py baseline 918 vs pin 976 | amussis/languages/README.md:43 (R row) vs amussis/languages/r/__init__.py:11-37; tools/arch/filesize_baseline.json vs test_filesize_ratchet.py:80 | Stale maps believed (repo's own stated fear, AGENTS.md meta-rule 2) | S |
| h | Tree-sitter depth is opt-in: 50+ tests skip without the pack; generics degrade to tool-only | dev/expected_skips.toml:38-173; AGENTS.md optional-deps note | Default install has materially weaker mechanical lens for 23 generics + thin-fulls | S (docs) / M (default-extra policy) |
| i | Deferred dispositions block the scan step until reactivated/permanently dispositioned | dev/QUEUE_LIFECYCLE.md:35-39 | Workflow friction, by design; `--force-rescan` is the attested door (:69) | — (designed) |
| j | README table says Java=checkstyle, Zig=`zig build`, Nim=`nim check` etc. as sole tools | amussis/languages/README.md:29-46 | Compiler-as-linter tools give build signal, not smell signal | M per language [INFERENCE] |

Not loops (checked, deliberate): quarantined review findings still charge the strict score (dev/QUEUE_LIFECYCLE.md:21-34); wontfix counts against strict (AGENTS.md score honesty); `make arch` green proves nothing about layering/facades (AGENTS.md trap note).

## 4. Prioritized inventory (item / evidence / blast radius / effort)

| Pri | Item | Evidence | Blast radius | Effort |
|---|---|---|---|---|
| P0 | Run the self-scan (blocked here) | §0 commands; AGENTS.md no-root-scan rule | All other items stay static-only until measured | S |
| P1 | Filesize debt: 55/55 grandfathered, parse.py 1140 lines | §1.2 | 55 modules exempt from the 500-line convention; structural-detector charges on self-scan | L (per file) |
| P1 | Upward edges 5/5 + SCC 3/3 + cross-layer 0 | §1.1 | Any new outward runtime import anywhere fails tests | M |
| P1 | ROOT edges at ceiling for L0/L2/L3/L5 | §1.3 | State access frozen for 4 layers | M |
| P2 | Facade bypasses at ceiling (scoring 25, state 14) | §1.4 | _state/_scoring/_plan triangle is the one un-facaded cluster | M–L |
| P2 | Thin-full five (csharp/cxx/go/dart/gdscript) | §2 table | "Full" label overstates lens depth; JS generic rivals go/dart | M–L per plugin |
| P2 | SCSS/Java/R weakest generics | §2 | Tool-only or minimal mechanical coverage | M per language |
| P3 | True incremental scanning absent | Open loop c | CI cost on large repos | L |
| P3 | Per-repo custom dimensions absent | Open loop d | Operators cannot add house dimensions | M |
| P3 | pi-first review runner rebuild planned | Open loop b | Review stays external-agent-only | L |
| P4 | Doc drift (25-cap claim; R tools; schema pin) | Open loops f,g | Stale-map risk the repo explicitly warns about | S |

## 5. Unknowns
- Strict score, top-firing detectors, debt clusters from an actual self-scan: unknown until §0 commands run (no shell/write in this session).
- Per-detector potentials on this codebase (which of the 46 actually fire on Python-only dogfood): unknown.
- Whether `status --json` on the copy surfaces `scan_coverage` gaps for missing extras (tree-sitter/bandit) in this environment: unobserved.
