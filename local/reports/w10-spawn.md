# W-SPAWN — shared Windows spawn helper

Worktree `/home/viclatez/w10-spawn`, branch `fix/windows-spawn-helper`. Not committed.

## Defect

`base/exec_resolution.resolve_tool_path` resolves PATHEXT batch shims on
Windows (e.g. `npx.CMD`), but `CreateProcess` cannot execute a batch file
directly (WinError 193 / `ERROR_BAD_EXE_FORMAT`). Only the jscpd adapter
wrapped `.cmd`/`.bat` shims in the verified `cmd.exe /d /s /c "..."` raw
command line; the knip adapter, the TypeScript unused (tsc/npx) spawns, and
the generic tool runner executed resolved shims bare — silently degraded on
Windows.

## Change

One implementation in `amussis/base/exec_resolution.py` (L0, no language
knowledge), preserving the exact raw-command-line shape the existing jscpd
code used (single string to the spawn, `list2cmdline`-quoted inner payload,
one outer quote pair for `cmd.exe /s`, resolved path first — no PATH
re-lookup, no `shell=True`):

- `shim_command_line(cmd)` — the raw string.
- `shim_argv(cmd)` — list-form wrapper for tests inspecting argv shape;
  non-shim argv passes through unchanged.
- `prepare_spawn_command(cmd)` — the spawn-side entry point: on Windows a
  batch shim becomes the raw `cmd.exe` line; everything else (PE images,
  extensionless scripts, module launchers, and **all of POSIX**) returns the
  caller's own list object unchanged. Timeout and process-group/kill
  semantics stay at callers (jscpd's terminator unchanged). Shim detection
  uses `ntpath` so it is correct for Windows spellings off-Windows too.

Consumers migrated (each passes its final argv through
`prepare_spawn_command` immediately before spawning):

- `engine/detectors/jscpd_adapter.py` — private `_windows_shim_command_line` /
  `_windows_shim_argv` deleted; `_run_jscpd_command` now calls the helper.
- `languages/typescript/detectors/knip_adapter.py` — `_run_knip` spawn.
- `languages/typescript/detectors/unused.py` — both tsc spawns
  (`_run_tsc_unused_check`, `_show_config`), covering the `npx` arm and the
  bare `tsc` arm. The repo-local `node_modules/.bin` arm needed its own
  fix: it probed only the extensionless `tsc`, which `CreateProcess`
  cannot run on Windows and the shim cannot wrap. `_local_tsc_candidate`
  now prefers the `.bin/tsc.CMD` sibling on Windows (extensionless first
  elsewhere), so the local arm reaches the same shim wrap.
- `languages/_framework/generic_parts/tool_runner.py` — `run_tool_result`
  spawn (covers every generic plugin tool; the shell-meta path already goes
  through `cmd.exe`). The path-form/shell-meta argv from
  `resolve_command_argv` is not shimmed at argv level — only the execution
  edge is.
- Audit extras found via `resolve_tool_path` / `resolve_command_argv`
  consumers, migrated identically:
  `languages/_framework/generic_parts/tool_factories.py` (generic fixer
  spawn), `languages/rust/tools.py` (`cargo metadata` spawn),
  `languages/python/detectors/ruff_cli.py` (the one `ruff check` spawn,
  covering the resolved-binary arm; the `python -P -m` arm is a PE
  passthrough), `languages/kotlin/fixers.py` (both ktlint passes in
  `_format_source` — ktlint's Windows distribution ships `ktlint.bat`,
  a real WinError 193 arm), and
  `languages/python/detectors/import_linter_adapter.py` (the
  `lint-imports` spawn; resolution is a contained `shutil.which`, not a
  module launcher — pip console scripts happen to be `.exe` launchers
  on Windows, but the spawn now goes through the same helper).
- Every `git`/`gh` execution of a `resolve_tool_path` answer is wrapped
  too, per the "consumed everywhere" acceptance, even though
  `git.exe`/`gh.exe` are PE in practice and the wrap is a passthrough
  there: `base/git_context.py` (run/rev-parse, `check-ignore` stdin
  bytes, `gh pr edit` body), `base/discovery/source.py` (`ls-files`),
  `base/config/operator.py` (`rev-parse`), scorecard `meta.py`
  (both `check_output` calls), autofix `apply_retro.py` (`status`).
  Probe-only callers stay unwrapped by design — the helper is applied
  at spawn, never baked into `resolve_tool_path`'s return:
  `languages/cxx/detectors/security_tools.py` presence checks and
  `languages/_framework/base/shared_phases_cache.py` identity/stat.
  (`bandit`/`pyflakes` spawn via `python -P -m` launchers — PE
  passthrough by construction. The C# Roslyn spawn is an operator
  template command, not a resolved tool.)

## Pins (fail-pre / pass-post)

- `tests/base/test_exec_resolution.py::TestPrepareSpawnCommand` — exact-string
  contract ported from the jscpd pins (spaced `.CMD` double-quoted,
  raw-line single-escape, PE passthrough, Windows wrap / POSIX identity).
- Per-consumer seam pins, simulated the same way as the existing ones:
  jscpd (`test_windows_shim_applied_at_spawn_seam`), knip
  (`test_knip_spawn_wraps_cmd_shim_on_windows`), ts-unused
  (`test_run_tsc_unused_check_wraps_cmd_shim_on_windows`), generic runner
  (`test_run_tool_result_wraps_cmd_shim_on_windows`), rust metadata
  (`test_cargo_metadata_spawn_wraps_cmd_shim`), ruff
  (`test_ruff_cli_spawn_wraps_cmd_shim`), ktlint
  (`test_format_source_wraps_ktlint_bat_at_runner_seam`), and the local
  `.bin` preference (`test_local_tsc_candidate_prefers_cmd_sibling_on_windows`).

Simulation constraint learned while pinning: never leak a patched
`os.name` into pytest teardown (it flips `pathlib` to Windows flavour and
crashes reporting). Base/jscpd/runner pins use patch-contexts restored
before teardown; knip/ts-unused/ruff/rust pins swap the consumer's
`prepare_spawn_command` for `shim_command_line` directly, with the NT gate
itself pinned in base.

## Gates

- `ruff check .` — clean.
- `mypy` (in-tree, allowlist) — clean, 609 files.
- `lint-imports` — 3/3 contracts kept.
- ci-contracts (test_ci_contracts + lifecycle pin) — pass.
- Scoped suites (external adapters, exec resolution, TS exports/unused,
  generic plugin, ktlint, rust tools, ruff isolation, trust hardening,
  gitignore threading, git context, autofix retro) — 407 passed, 6 skipped;
  python language suites + common lang suites — 1144 passed.
- Broad sweep (`/tmp/v311/bin/python -m pytest -q`): ~13k passed
  (198s run); failures explained below (scoring dir excluded in the
  final re-run to skip the known PIL artefact):
  - `test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
    — the known pre-existing PIL scorecard failure; verified identical on
    the clean tree (stash) before this change.
  - `test_allowlist_is_clean` — the v311 interpreter has no mypy module;
    the same ratchet passes in-tree under the worktree venv (4 passed).

## Honest coverage note

Real Windows execution proof comes from the CI Windows lane. That lane
exercises the jscpd path with real runs; the knip, tsc, generic-tool,
cargo-metadata, and ruff-binary arms are covered here only by simulated
seam pins (probe-gated), not by real Windows spawns. The shim detection
itself is pinned off-Windows via `ntpath`, so the exact-string contract
is proven on any host; whether `cmd.exe` accepts each consumer's real
argument set on Windows remains CI-provable only.
