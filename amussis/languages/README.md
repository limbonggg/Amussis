# Languages

Amussis supports 31 languages through a plugin system with two tiers: **full plugins** (8) with hand-written detectors and subjective review, and **generic plugins** (23) that wrap external linters and optionally use tree-sitter for AST analysis.

## Full Plugins

These have custom detectors, language-specific smell analysis, subjective review dimensions, auto-fixers, and deep scoring. They're multi-module packages with the full plugin contract.

| Language | Path | Key capabilities |
|----------|------|-----------------|
| **Python** | `python/` | AST smell detection, ruff/bandit adapters, import-linter, unused detection, security, auto-fix |
| **TypeScript** | `typescript/` | React-aware detectors, knip adapter, 7 auto-fixers, props/exports/concerns analysis |
| **C#/.NET** | `csharp/` | Structural + coupling + security, dotnet-based dep analysis |
| **C/C++** | `cxx/` | `compile_commands.json` primary dep analysis, `Makefile` best-effort fallback, cppcheck/clang-tidy surfaces, tree-sitter structural signals |
| **Dart** | `dart/` | Flutter-aware, pubspec integration, test coverage mapping |
| **GDScript** | `gdscript/` | Godot scene-aware, tree-sitter phases, shared framework helpers |
| **Go** | `go/` | golangci-lint + go vet adapters, regex function extraction, test coverage mapping |
| **Rust** | `rust/` | Clippy/rustdoc best-practice phases, module-aware dep graph, inline + integration test coverage |

For C/C++ setup requirements for a full tool-backed scan, see `cxx/README.md`.

Example: `python/` — see `python/__init__.py` for the full plugin registration flow (`register_full_plugin(...)`) with 15+ detector phases, custom extractors, security hooks, and review guidance.

## Generic Plugins

These are single-file plugins (~20-40 lines) that call `generic_tool_lang()` with external tool specs. When `tree-sitter-language-pack` is installed, they also get AST-powered analysis for free.

| Language | Path | Tools | Tree-sitter |
|----------|------|-------|-------------|
| Ruby | `ruby/` | rubocop | functions, methods, classes, imports |
| Java | `java/` | checkstyle | functions, constructors, classes, imports |
| Kotlin | `kotlin/` | ktlint, detekt | functions, classes, imports |
| Swift | `swift/` | swiftlint | functions, classes |
| PHP | `php/` | phpstan | functions, methods, classes, imports |
| Scala | `scala/` | scalac | functions, classes, imports |
| Elixir | `elixir/` | credo | functions, imports |
| Haskell | `haskell/` | hlint | functions, imports |
| JavaScript | `javascript/` | eslint | functions, methods, classes, imports |
| Bash | `bash/` | shellcheck | functions, source imports |
| Lua | `lua/` | luacheck | functions, imports |
| Luau | `luau/` | selene | functions, imports |
| Perl | `perl/` | perlcritic | subroutines, imports |
| Clojure | `clojure/` | clj-kondo | functions |
| Zig | `zig/` | zig build | functions, imports |
| Nim | `nim/` | nim check | functions |
| PowerShell | `powershell/` | PSScriptAnalyzer | functions |
| R | `r/` | air, jarl, lintr | functions, imports |
| Erlang | `erlang/` | dialyzer | functions, imports |
| OCaml | `ocaml/` | ocaml compiler | functions, modules, imports |
| F# | `fsharp/` | dotnet build | functions, imports |
| Julia | `julia/` | — (tree-sitter only) | functions, imports |
| SCSS | `scss/` | stylelint | — (linter only) |

Example: `ruby/__init__.py` — wraps rubocop and tree-sitter import/function support as a generic plugin.

## What Each Tier Gets

### Every plugin (generic or full)
- Security scanning (cross-language patterns)
- Subjective review (LLM-powered design review)
- Boilerplate + duplicate detection
- Zone classification (test/vendor/config/generated)
- Scoring integration (automatic detector → dimension mapping)

### Generic plugins with tree-sitter
All of the above, plus:
- Function/method extraction → duplicate detection
- Import parsing → dependency graph → coupling/orphan/cycle detection
- Test coverage analysis (import-based + naming convention mapping)
- AST complexity: nesting depth, cyclomatic complexity, long functions, parameter count, callback depth
- God class/struct detection (methods > 15, LOC > 500, attributes > 10)
- Responsibility cohesion (disconnected function clusters)
- Unused import detection
- Signature variance analysis
- AST smell detection (empty catch, unreachable code)

### Full plugins additionally get
- Custom per-line smell detectors (language-specific patterns)
- Language-aware auto-fixers
- Custom subjective review dimensions
- Hand-tuned coupling and dependency rules
- Framework-specific detectors (e.g., React hooks, Flutter widgets)

## The Difference

A full Rust plugin combines official toolchain guidance from Clippy and rustdoc with Rust-specific graphing, review guidance, and coverage hooks. A full Python plugin has 15+ hand-written detector phases that understand Python-specific patterns like mutable class variables, `lru_cache` on methods with mutable args, subprocess calls without timeouts, naive regex backtracking, and dozens more. It has auto-fixers that can rewrite imports. It has subjective review dimensions tuned for Python conventions.

The generic system is the right starting point for any language. Only invest in a full plugin when you need detectors that understand language idioms beyond what AST pattern matching and external linters can catch.

## Adding a New Generic Plugin

Create `languages/<name>/__init__.py`:

```python
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="mylang",
    extensions=[".ml"],
    tools=[
        {"label": "mylinter", "cmd": "mylinter --json .",
         "fmt": "json", "id": "mylinter_issue", "tier": 2,
         "fix_cmd": "mylinter --fix ."},  # omit fix_cmd for a manual-fix tool
    ],
    exclude=["vendor"],
    detect_markers=["myproject.toml"],
)
```

The tree-sitter spec is resolved from the framework's name-keyed registry, so a
plugin whose name has a registered spec gets AST analysis without importing or
passing it. Pass `treesitter_spec=None` to opt out, or a spec object to borrow
one registered under another name.

That's it. Auto-discovered at startup, zero shared-code edits.

## Upgrading Generic → Full

Only needed when you want things generic plugins can't provide: custom per-line smell detectors, language-specific coupling rules, custom fixers with AST rewriting, or full control over phase ordering.

The path is incremental:

1. **Start generic** — `generic_tool_lang()` with tool specs
2. **Extend in-place** — add zone rules, test coverage hooks, security hooks (stays generic)
3. **Go full** — when you need custom detectors or fixers, switch to `register_full_plugin(...)` with a package directory

Bootstrap: `amussis dev scaffold-lang <name> --extension .ext --marker <root-marker>`

Required package structure (validated at registration): the files `extractors.py`, `review.py`, and `test_coverage.py`, plus the directories `detectors/`, `fixers/`, and `tests/`. Each of those three directories must contain an `__init__.py`, and `tests/` must contain at least one `test_*.py` file. The package's own `__init__.py` is what discovery looks for when it picks up a plugin directory; `commands.py`, `phases.py`, and `move.py` are optional modules the scaffold generates and the plugin imports itself — the framework neither requires nor validates them.

A full plugin can still reuse generic building blocks — `_run_tool()` for external tools, tree-sitter extractors, shared phase builders (`detector_phase_security()`, `detector_phase_test_coverage()`, `shared_subjective_duplicates_tail()`).

## Shared Framework (`_framework/`)

```
_framework/
├── registry/               # Plugin discovery, resolution, registration, state
│   ├── discovery.py        # Plugin auto-discovery
│   ├── resolution.py       # get_lang / available_langs / auto_detect_lang
│   ├── registration.py     # register_full_plugin() + class registration helpers
│   └── state.py            # Shared registry state + language hooks
├── generic_support/        # generic_lang() factory and its wiring
│   ├── core.py             # generic_lang() factory for tool-based plugins
│   ├── registration.py     # Generic plugin wiring and detector/fixer registration
│   └── capabilities.py     # Capability report + tool/spec registries
├── generic_parts/          # Tool spec contract, parsers, runners, phases
│   └── plugin.py           # generic_tool_lang() — the shared plugin declaration skeleton
├── base/                   # LangConfig, DetectorPhase, FixerConfig contracts
│   ├── types.py            # Core dataclasses and protocol contracts
│   ├── phase_builders.py   # Shared phase builder helpers
│   ├── shared_phases.py    # Shared detector phase runners
│   └── shared_phases_structural.py # Structural analysis utilities
├── treesitter/             # Tree-sitter integration (optional)
│   ├── specs/              # Per-language tree-sitter specs (grouped namespace)
│   ├── imports/            # Import parsing + resolver adapters (grouped namespace)
│   ├── analysis/           # Complexity/cohesion/smell/unused-import adapters
│   └── phases.py           # Shared tree-sitter detector phase builders
├── runtime_support/        # LangRun (per-run mutable execution state)
├── commands/               # Shared detect-command factories and registry
└── review_data/            # Shared review dimension JSON payloads
```

## Public Runtime Facade

Runtime consumers in app/engine layers should import framework runtime access via
`amussis.languages.framework` (for example `make_lang_run`, `LangRun`,
`DetectorPhase`, capability/parse-cache helpers) instead of importing broad
`amussis.languages._framework.*` paths directly.

Plugin authors should continue to use `_framework` internals where appropriate.

`amussis.languages` stays limited to registration and lookup
(`register_lang`, `register_generic_lang`, `get_lang`, `available_langs`,
`auto_detect_lang`, `make_lang_config`); per-run framework access goes through
the facade.

For TypeScript detectors, `languages/typescript/detectors/__init__.py` is a
compatibility alias to `languages/typescript/compat/detectors.py`. Canonical imports are:
- `amussis.languages.typescript.detectors.cli`
- `amussis.languages.typescript.detectors.analysis`

`languages/typescript/commands.py` and `languages/typescript/phases.py` are
compatibility aliases to `languages/typescript/compat/{commands,phases}.py`.
Canonical detect-command ownership lives in `detectors/cli.py`, and canonical
phase ownership lives in `analysis.py`.

For tree-sitter legacy bridges, compatibility runtime is under
`amussis.languages._framework.treesitter.compat`; canonical runtime imports
should stay on grouped `analysis/`, `imports/`, and `specs/` namespaces.

## Design Rules

- Import direction: `languages/<name>/` → `engine/detectors/` and `languages/_framework/*`. Never the reverse.
- Keep language plugin code in its language folder
- Keep reusable cross-language framework code in `_framework/`
- Generic plugins should NOT mirror the full plugin directory structure — they are intentionally minimal

## Testing

```bash
# Run all language tests
pytest -q amussis/tests/lang/common/ amussis/languages/*/tests/

# Run one language's tests
pytest -q amussis/languages/go/tests/

# Validate plugin contracts
pytest -q amussis/tests/lang/common/test_lang_standardization.py
```
