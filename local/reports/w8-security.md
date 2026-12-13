# w8-security — SEC-S2/S3/S4 delivery report

Worktree `/home/viclatez/w8-security`, branch `fix/scan-trust-hardening`. Not committed (architect integrates). Main checkout verified clean after a mid-flight path incident (see Sentinel note below).

## S2 — Cargo build-script execution documented + preflight warning (D-J, warning not gate)

Mechanism: `CLIPPY_WARNING_CMD`/`CARGO_ERROR_CMD`/`cargo doc` compile workspace crates; `--no-deps` skips dependency build scripts only, so workspace `build.rs` + proc-macros execute with operator privileges on a plain `amussis scan`, while trust.md never disclosed it.

Fix:
- `reference/trust.md` new section "Repository build code executed by scans" + README "Scanning untrusted code" (cargo check equivalence, repo-local knip/tsc trusted-code class, bare-name resolution guarantee, jscpd pin).
- `amussis/app/commands/scan/preflight.py`: `warn_cargo_build_execution(scan_path)` — pruned walk (skips `.git`/`target`/`node_modules`/`.venv`/`venv`/`__pycache__`, no symlink descent) listing `build.rs`, proc-macro manifests (`[lib] proc-macro = true`), `.cargo/config[.toml]` to stderr. Wired in `cmd.py` **before** `scan_queue_preflight` (a queue-blocked scan still warns) and once per invocation (`_cargo_build_warned` flag suppresses per-language refire under `--by-language`).

## S3 — Bare tool resolution through `resolve_tool_path` (Windows cwd-hijack class)

Mechanism: `shutil.which` on Windows prepends cwd and `CreateProcess` searches cwd before PATH; runners execute with cwd = scanned root, so a repo-shipped `cargo.exe`/`cppcheck.exe`/… wins. POSIX exposure: relative/`.` PATH entries.

Fix (POSIX behavior unchanged for legit tools):
- `tool_runner.resolve_command_argv(cmd, *, scan_root)`: bare argv0 resolved via `resolve_tool_path` on **every** platform. Bare-unresolvable with a scan root fails closed to `tool_not_found` **without executing** (marker argv; `run_tool_result` refuses). Shell-meta arm (`2>&1`, `$(…)`: dialyzer/dotnet/luacheck/zig/nim/ocaml/scala/perl/runner cmds) resolves its leading bare token and rewrites the shell string; unresolvable → refuse without executing. `run_tool_result` + generic fixer launch + rust `cargo metadata` pass `scan_root`.
- Call sites migrated: `git_context` (git/gh, cwd-judged), `base/discovery/source` gitignore git, `apply_retro` git (now path-aware), `jscpd_adapter` (scan-root-aware; **npx fallback pinned** `jscpd@5.4.3`, never `--yes jscpd` latest), knip `npx`, ts `npx`/`tsc` (repo-local `node_modules/.bin/tsc` kept as intentional trusted code, documented), cxx `clang-tidy`/`cppcheck` probes, shared cache `_probe_tool_identity` (project-root-judged). import-linter's custom PATH-rebuild + diagnostic `shutil.which` left as-is (documented, no execution of the raw hit).
- `exec_resolution.resolve_tool_path` now returns the checked candidate **spelling** (abspath), not realpath: rustup shim bug found by tests (`cargo` → symlink to `rustup`; executing realpath ran `rustup metadata`). Realpath containment check unchanged.

## S4 — Progression write door

Mechanism: `append_progression_event` opened lock + target following symlinks and degraded to unlocked appends; only `record_command_attempt` refused links, so library/non-CLI callers and parent swaps after the containment walk could append through a repo-shipped link; no fsync.

Fix (`progression_io.py`): `_refuse_symlinked_progression_path` hoisted into `append_progression_event` + `_trim_if_needed` (parent dir, target, lock sidecar; catches dangling links) raising `OSError` like every other door's contract; lock opened via `base.file_lock._open_lock_file` (O_NOFOLLOW); target opened `O_APPEND|O_NOFOLLOW`, torn-tail repair preserved; `os.fsync` after append. Symlink refusals never degrade to unlocked appends.

## Pins (fail-pre → pass-post)

New `amussis/tests/security/test_scan_trust_hardening.py` (17 tests). Pre-fix capture: **13 failed, 2 passed** (the 2 passes were vacuous git/source pins — tightened post-hoc; noted honestly). Post-fix: **17 passed**. Covers: preflight warning contents + silence, trust/README cargo text, PATH-simulated Windows hijack (repo-first PATH, empty PATH, symlinked PATH entry via exec_resolution suite), safe-resolution execution argv, fail-closed bare refusal (no runner call), shell-arm rewrite + refusal, jscpd pin + repo-binary rejection, knip/tsc safe npx, symlinked target/lock/parent refusals (+ outside file untouched), fsync counting.

Existing tests updated only where they pinned the defective seam (behavior preserved, pin moved to the sanctioned door): `shutil.which`→`resolve_tool_path` in test_git_context, test_apply_retro_direct, test_generic_plugin (windows shim arms), test_external_adapters + test_ts_exports_detector (knip), test_ts_unused, cxx test_security + new autouse fixture in test_commands_tool_refusal; fake bare tool names (`fake`/`swiftlint`/`next`/`lint`/`ktlint`) → resolvable `/bin/true`-class names in test_generic_plugin, test_tool_runner_diagnostics, test_generic_tool_exclusions, test_generic_plugin_integrations, test_kotlin_ktlint; exec_resolution realpath→spelling assertions; `_resolve_jscpd_command` zero-arg lambdas widened; `_warn_uncommitted_changes` stub widened. No assertion weakened.

## Gates

- `make lint typecheck arch ci-contracts` — GREEN (re-run after final edits: lint clean, mypy 610 files clean, 3 import-linter contracts kept, ci-contracts 10 passed).
- Scoped suites: pins 17 ✓; progression/preflight/exec_resolution/discovery-gitignore/external adapters/ts/cxx/rust tools/autofix/git_context/generic ≈ 420+965+1086 passed across runs.
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/`: **11446 passed, 5 failed** at last full run; of those 5, 4 were fake-runner seams since fixed (verified individually green: integrations 23 ✓, cmd_autofix 46 ✓, lang/common 1086 ✓, cxx refusal 21 ✓). Remaining known failure: `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` — pre-existing PIL/font failure on this Fedora host (also fails on main; out of ownership).

## Review-round closures (post-delivery advisories, verified in-tree)

- Shell-arm quoting: `_resolve_shell_command` splices `shlex.quote(resolved)` (POSIX) / double-quoted (cmd.exe). Pins: spaced-PATH execution (marker file, real /bin/sh) + Windows-branch double-quote string pin.
- Marker leak closed: `tool_runner.is_unresolvable_argv` checked explicitly at `tool_factories.fix` (→ `tool_unavailable`) and rust `_run_cargo_metadata` (→ typed `tool_not_found`); `run_tool_result` refuses without invoking the runner.
- Kotlin fixer bare `ktlint` routed: `fixers._format_source` resolves via `resolve_tool_path("ktlint", root)`, `None` when unresolvable; tests seamed (incl. `argv[0]` assertion).
- Cache probe threads the real scan path: `_detector_tool_key(lang, tools, scan_root)` / `_security_tool_key(lang, scan_root)` / `_probe_tool_identity(tool, scan_root)`; review+prefetch callers pass `path`. `scan_root=None` keeps the project-root default for legacy callers.
- jscpd env npx detection accepts `npx.CMD`/`.ps1` spellings (`startswith("npx")` case-insensitive); pinned-spec substring check already covers `jscpd@5.4.3`.
- S4 intermediate components: refusal walk judges every lexical component after a leading run of operator-layout links (`/tmp` macOS-safe); `linkdir/sub/progression.jsonl` refuses (new pin). Final-component and lock checks unchanged.
- Final verification on the final tree: broad sweep `amussis/tests/` + cxx/ts/rust language suites = **12418 passed, 1 failed** (only the pre-existing PIL scorecard failure, also red on base), 20 skipped. `make lint typecheck arch ci-contracts` re-run green after the last edit (arch 3 contracts KEPT, ci-contracts 10 passed).

Residuals (accepted, documented): inline `$(find …)`/`head` fragments inside shell strings resolve via the shell's own PATH (leading token is rewritten; POSIX cwd only enters via `.` PATH entries); import-linter diagnostic raw-`which` probe intentionally retained to *report* a planted binary (execution uses the contained resolution).

## Incidents / coordination notes

- Sentinel caught edits landing in the main checkout via relative paths (session cwd). Recovered: main diff transferred to w8-security, main restored (`git checkout -- amussis/`), both trees verified; all later edits used absolute w8 paths. Main today: clean except pre-existing untracked `local/`. Lesson already applied.
- Sentinel blockers addressed in-flight: warn-before-gate + once-per-invocation; fail-closed bare refusal; pruned walk + project-root probe; shell-arm resolution + trust.md accuracy.
- `amussis/languages/rust/tools.py` touched only for the metadata `scan_root` one-liner (coordinated surface; RustToolingWorker owns the file — flag for integration).
- No `docs/SKILL.md` change → no SKILL_VERSION bump needed.
- Deferred per D-J: cargo consent gate (`AMUSSIS_TRUST_CARGO_BUILD`) — owner decision, not implemented.
- Residual: inline `$(find …)` fragments inside shell strings still execute `find`/`head` bare — PATH-resolved by the shell itself on POSIX (cwd only via `.` PATH entries); on Windows the shell arm runs under `cmd.exe` where `find` resolves via PATH (cwd-first applies to `.exe` only via CreateProcess for the leading token, now rewritten). Full per-token rewriting of shell strings is out of scope; documented in code.
