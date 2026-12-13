# Convoy — Test Infrastructure Quality Audit

Scope: `amussis/conftest.py`, `amussis/tests/_hermetic_state.py`, `amussis/tests/test_hermetic_state.py`,
`amussis/tests/ci/test_test_integrity.py`, `amussis/tests/ci/skip_manifest.py` + `test_expected_skips.py`,
`dev/expected_skips.toml`, ratchet pins in `tools/arch/`. Read-only; all reproductions ran in `/tmp`
against the in-process guard/scanner (venv `.venv/bin/python`, Python 3.15) — no repo state touched.
`[verified]` = executed probe in this audit. The live-cycle product defects in
`local://reports/bractea-v2-findings.md` are not duplicated; §5 only assesses whether they are pinned.

Baseline context: 13,147 tests collect in ~3 s (`--collect-only`); the two-layer hermetic design
(resolver rebind + audit-hook guard) and the bidirectional skip manifest are genuinely strong.
Findings below are the residual holes in those mechanisms, plus vacuity classes the meta-gate
does not see.

---

## 1. Hermeticity holes

### H1 [HIGH] Subprocess children are completely unguarded — the guard's central claim is false for them `[verified]`
- Where: `amussis/tests/_hermetic_state.py:415-445` (`_audit_hook` handles only in-process events);
  module docstring claims the guard "covers everything else".
- Exploit: `subprocess.run([sys.executable,"-c", f"open({victim!r},'w').write('CHILD')"])` in a guarded
  test returned rc=0 and overwrote the victim. The parent sees only an `os.posix_spawn` event, which
  the hook ignores. A fresh interpreter has no audit hook, no `os.open` wrapper, `_SANDBOX_STATE_DIR=None`.
- Reachability, precisely: no current test leaks this way. `followup_scan.py:75-77` always passes
  `cwd=str(deps.project_root)` and its test pins `cwd == child_root` (tmp) via a `Mock`
  (`test_followup_scan_state.py:22,41`); `test_exact_issue_matching.py:163-164` passes `cwd=tmp_path`
  (a census of subprocess sites in the suite found the no-`cwd=` cases benign — e.g. `git -C <tmp>`).
  The hole is structural, not a live leak: nothing *enforces* that care — no env scrub, no cwd pin,
  no child guard. The first helper that runs a real `python -m amussis` child with cwd inheriting
  pytest's cwd (= repo root) or `AMUSSIS_ROOT=<repo>` writes the developer's real `.amussis/` while
  the parent test stays green — the exact incident class the guard exists to make loud.
- Fix direction: in `pytest_configure`, inject a `sitecustomize`/`.pth`-style child guard or set
  `AMUSSIS_TEST_GUARD_STATE_DIR` env + `PYTHONSTARTUP`-equivalent for subprocesses whose
  `cwd`/root resolves inside the checkout; at minimum handle `os.posix_spawn`/`subprocess.Popen`
  in the hook and fail when the child env lacks a sandbox marker and cwd is in-tree.

### H2 [MEDIUM-HIGH] Hardlink out of the real state dir is an unaudited write channel `[verified]`
- Where: `_hermetic_state.py:431-432` — `os.link` checks only the destination (`args[1]`, `args[3]`).
- Exploit: `os.link(real/plan.json, tmp/outside.json)` allowed; writing `outside.json` then mutated
  the real `plan.json` inode (`{"real":1}` → `{"pwned":1}` in probe). The subsequent write targets a
  path outside every state dir, so `_guard_target` correctly-by-its-own-logic passes it.
- Mirror image also open: hardlink *from* sandbox *to* real is caught (dst checked), so the hole is
  specifically exfiltration-by-link followed by out-of-tree modification. Fix: also `_check` the src
  (`args[0]`/`args[2]`), exactly as `os.rename` already checks both ends (lines 427-430).

### H3 [MEDIUM] fd-scoped writes have no audit event; int paths are explicitly waved through `[verified]`
- Where: `_hermetic_state.py:348-349` (`if isinstance(path, int): return None`), `:443-444`
  (`os.truncate` passes `args[0]` straight to `_check`), `:466-475` (`guarded_open` checks only when
  `dir_fd is not None`).
- Facts established by probe: CPython emits **no** audit event for `os.write`/`os.pwrite`, and
  `os.ftruncate(fd)` emits `os.truncate` with an **int** first arg — which `_guard_target` returns
  `None` for. An fd opened during any guard-inactive window (pre-`pytest_configure` imports by
  `-p` plugins/conftest top-level code; a worker thread outliving its test; post-`pytest_unconfigure`
  finalizers) stays writable for the whole session: probe wrote + ftruncated the victim while the
  guard was active, no violation. The `os.open` wrapper only closes the *call-time* `dir_fd` case for
  callers who use the (possibly replaced) `os.open` attribute; `from os import open` bindings made
  before install, and the reachable `_ORIGINAL_OS_OPEN` (line 446), bypass even that. Calibration:
  no suite-reachable writer that opens a real-state fd during an inactive window was shown, so this
  is a latent channel (pre-bound captures, outliving threads/finalizers), below H1/H2 in practice.
- Fix direction: track fds opened in write mode while inactive/active via the wrapper into a
  registry keyed by fd → resolved target; check int args in `os.truncate` by resolving
  `/proc/self/fd/<n>` (the machinery already exists in `_dir_fd_base`, line ~315). At minimum,
  resolve int `os.truncate` args instead of returning `None`.

### H4 [MEDIUM] Sandbox pointer is a process-global racing worker threads; cross-test thread lifetimes misattribute and escape `[verified-partial]`
- Where: `_hermetic_state.py:72` (module-global `_SANDBOX_STATE_DIR`/`_SESSION_STATE_DIR`),
  `activate_state_sandbox` (196) / `deactivate_state_sandbox` mutate it with no lock and no
  contextvar. `_CURRENT_TEST` is likewise global.
- Verified good: a `ThreadPoolExecutor` write *during* its owning test is caught (`StateWriteViolation`,
  probe 6) because the audit hook is process-wide. Verified bad shape: a lazy thread submitted by
  test A that runs during test B reads B's sandbox (silent cross-test contamination of B's tmp state,
  and the violation message, if any, names B); a thread running after `pytest_unconfigure`
  (guard set inactive, sandbox `None`, `_hermetic_state.py:477+` path in `conftest.py:103-111`) writes
  the real directory with resolvers inert. Production code under test does use thread pools
  (detector threading, `AMUSSIS_PMD_THREADS` read in conftest's hostile list), so "threads outlive
  the test" is a realistic shape, not paranoia. Fix direction: `ContextVar` for the sandbox pointer
  (threads inheriting the submitting test's context get its sandbox; the guard stays global), and/or
  a fixture that joins tracked executors at teardown.

### H5 [MEDIUM] Wheel fallback silently disables the entire hermetic layer `[INFERENCE from code]`
- Where: `amussis/conftest.py:28-38` (helper absent ⇒ `_hermetic_state is None`), `:149-151`
  (`isolated_state_directory` yields `tmp_path` with no sandbox, no guard).
- Scenario: anyone running the test suite against an installed wheel (packager CI, downstream
  vendor pin) gets plugin-execution-at-collection and real-`.amussis` writes back, with no warning —
  the fixture silently degenerates to a no-op. The `package-smoke` CI job builds/installs the wheel
  but never runs pytest in it, so this branch is also untested. Fix: fail collection loudly when
  `_hermetic_state is None` and `amussis.tests` was expected (e.g. an env-var opt-out), or ship the
  helper in the wheel.

### H6 [MEDIUM] Literal-site ratchet is blind to constant-variable and computed path spellings `[verified]`
- Where: `amussis/tests/test_hermetic_state.py:81-128` (`_builds_state_path`), site scan at `:156+`.
- Probes: `_builds_state_path('root / _STATE_DIR_NAME')` → False; `root / (".amu"+"ssis")` → False;
  `Path(root).joinpath(STATE_DIR)` → False. The tree already contains the seed of this spelling:
  `amussis/engine/_state/persistence_paths.py:12` `_STATE_DIR_NAME = ".amussis"` consumed as a
  variable (currently only in a predicate, not a construction). A future `get_project_root() /
  _STATE_DIR_NAME / "plan.json"` construction escapes `test_every_state_directory_literal_is_sandboxed...`
  completely; only the write guard backstops it (turning isolation into a hard failure mid-test).
  Fix: also flag any `Div`/`joinpath` whose operand resolves (via a simple constant-propagation pass
  over module-level string assignments) to a `.amussis…` literal.

### H7 [LOW] Accepted-residual surfaces the docstring overclaims
- `ctypes` `libc.open/write` produced no audit event and overwrote the victim `[verified]` — inherent
  to audit hooks; C-extension detector code (tree-sitter native libs) is out of reach. Worth one
  docstring sentence, since `_hermetic_state.py` currently implies completeness.
- `os.symlink` checks only the link path (`:433`): a symlink planted in tmp pointing into real state
  is allowed, but writing through it is caught by resolve (#2 verified `StateWriteViolation`) — OK.
- `os.rename`/`replace` with `src_dir_fd` **is** caught `[verified]`; `mmap` on an RDONLY fd is
  denied by the OS; `NamedTemporaryFile(dir=<real>)` is caught via the follow-on `open` event.
  These shapes are fine — listed so they are not re-audited.
- `conftest.py:64,66`: `AMUSSIS_REVIEW_ANCHOR_KEY` appears twice in `_HOSTILE_ENV` (harmless;
  the pinning test uses set difference). Cosmetic only.

### H8 Checked, not a gap: guard overhead is negligible
- `_guard_target` (`:334`) → `_state_dirs()` (`:275`) → `get_project_root()` + `resolve()` runs per
  audited write, but measured cost is ~30 µs/write (2,000 writes: 0.12 s guarded vs 0.06 s
  unguarded). Not a slow-test factor; recorded so it is not re-audited. Reads skip the path entirely.

---

## 2. Integrity meta-gate bypasses (`test_test_integrity.py`)

The gate's seven rules are well-probed for the spellings they enumerate. The bypasses below are
spellings pytest *does* honour but the AST scanner does not recognise — each verified against
`scan()` on a synthetic tree and, for the skip forms, against real pytest execution.

### M1 [HIGH] Assertions in helper functions are invisible — and the tree already violates rule 2 through one `[verified]`
- Where: `_iter_test_functions` (`test_test_integrity.py:360+`) yields only `test*` functions;
  `_scan_cached` (`:629+`) collects asserts per yielded function only. A helper's asserts are never scanned.
- Live instance: `amussis/tests/commands/test_command_package_entrypoints_direct.py:21-43` —
  `_assert_entrypoint_delegation` contains `assert callable(entrypoint)` at line 35. The gate's own
  rule 2 says no callable assertions anywhere; `test_no_callable_assertions` passes today because the
  assert lives in a non-`test*` helper (confirmed: `scan().callable_asserts == {}` tree-wide, and the
  file's 6 tests pass). Probe `def check(x): assert callable(x)` + `def test_a(): check(len)` → fully clean.
- Scenario: any refactor extracting an assertion block into a `_check_*` helper re-opens the exact
  49-line vacuity class Batch F removed, invisibly.
- Fix direction: scan asserts in *all* functions reachable from tests (simplest: scan every function
  in scanned modules for rules 2/3/4, which are per-assertion), or add the helper to the scanned set
  via one-hop call-graph expansion. The live line 35 should be deleted/converted in the same change.

### M2 [HIGH] Aliased/dynamically-spelled module skips defeat rule 7 — the gate's raison d'être `[verified]`
- Where: `_pytest_direct_call` (`:157`) requires `func.value` to be `Name(id="pytest")`;
  `_pytest_skip_mark` (`:187`) likewise; `_module_level_skip_call` (`:169+`) likewise.
- Probes, all scanner-clean **and** confirmed to skip under real pytest (2 skipped, rc reflects it):
  `import pytest as pt` + `pytestmark = pt.mark.skipif(...)`;
  `import pytest as p` + `p.skip("…", allow_module_level=True)`;
  `globals()["pytestmark"] = pytest.mark.skipif(...)` (scanner's `scan_body` only inspects
  `Assign`/`AnnAssign`/`Expr` values for the literal name `pytestmark` as a *target Name*).
- Impact: rule 7 exists so a latent whole-module skip cannot merge unreviewed on healthy CI.
  `import pytest as pt` is an idiomatic spelling; the first contributor who uses it ships an
  unregistered module-wide deselect, and the JUnit gate cannot see it on a provisioned host.
  This is a one-line bypass of the gate's most security-relevant rule.
- Fix direction: resolve simple module aliases (`import pytest as X`, `from pytest import mark`)
  in `_module_entry_skip_reasons`, and flag any module-level subscript/`.update` write into
  `globals()` whose value contains a `pytest.mark.skip*` node.

### M3 [MEDIUM] Whole vacuity classes outside `ast.Assert` are unscanned `[verified]`
All probes returned fully clean scan results:
- **unittest style**: `self.assertTrue(callable(x))`, `self.assertTrue(True)`, `self.assertIsNotNone(m)`
  — scanner keys exclusively on `ast.Assert` (`:124`, `:144`, tautology walker `:269+`).
- **attribute spelling**: `assert builtins.callable(x)` — `_is_callable_assert` requires `ast.Name`.
- **constant comparisons**: `assert 1 == 1`, `assert x == x`, `assert len([]) == 0` —
  `_is_always_true` (`:144`) covers only literal-truthy and `not <falsy-literal>`.
- **zero-assertion tests**: `callable_only` requires `asserts` non-empty (`:633`);
  `def test_x(): boom()` (raises → fails) and worse `try: … except Exception: pass` (probe: passes
  pytest, asserts nothing, scanner-clean) both pass the gate. A test that swallows its own
  failure is the purest vacuous test and is currently legal.
- Fix direction (proportionate): require ≥1 assert (or `pytest.raises`/`assert*` call) per test
  function; extend `_is_callable_assert` to attribute form; add a small denylist for
  `assertTrue(True)`/`assertIsNotNone` after `import_module` in TestCase classes. Full
  constant-folding is out of scope — do not gold-plate.

### M4 [LOW] One unparseable file crashes the gate (robustness, not a bypass); on CI's Python 3.11 the trigger is versioned syntax `[verified]`
- Where: `_scan_cached:623` `tree = ast.parse(...)` unguarded (the orphan walk at `:564` *does* guard).
- Probe: a module containing a syntax error raises `SyntaxError` out of `scan()` — all seven gate
  tests error rather than report. CI pins Python 3.11 (`.github/workflows/ci.yml`); a `type X = …`
  statement (3.12+) or any future-syntax spelling in any scanned file is green locally (3.15) and
  crashes the gate in CI. Fail-closed (a syntactically broken module fails pytest collection anyway),
  so this is a robustness/UX defect, not a blind spot — but it converts a one-file typo into
  a gate outage with a traceback pointing at the scanner, not the file. Fix: catch
  `SyntaxError`/`UnicodeDecodeError` per file and record it as a scan failure naming the path.

### M5 [MEDIUM] Orphan reachability is keyed by module *stem* — same-stem collisions falsely mark modules reachable `[verified]`
- Where: `_orphaned_test_modules` (`:555+`): `known_stems`/`reachable` are bare `path.stem` sets;
  `_reexported_stems` (`:497+`) also reduces imports to stems.
- Probe: two `helpers_cases.py` in different packages, a wrapper re-exporting only one → both
  considered reachable, orphan rule clean. Live exposure today is nil (only 5 `*_cases.py` files,
  no duplicate stems — checked), so this is latent: the first duplicated stem silently disables
  rule 6 for one of the pair. Fix: key reachability by dotted module path (resolve relative imports
  against the importing file's package) instead of stem.

### M6 [LOW] Remaining scanner edges
- `_is_unittest_case` (`:322+`) accepts any base whose unparsed text contains substring `"TestCase"`
  (e.g. `NotTestCase`) — lenient direction only (may miss an uncollectable verdict). Low.
- `from cases import *` wrappers are flagged orphaned (probe) though pytest does collect
  star-imported `Test*` names when `__all__` permits — false-positive direction (fail-safe), annoyance only.
- `test_arch_timing.py` is deliberately outside `testpaths` (`pyproject.toml:90+`) and therefore
  outside `SCAN_ROOTS` (`test_test_integrity.py:86-91`): its asserts are unscanned. Acceptable
  (non-required job) but worth a comment pin, since the exclusion is silent.
- Symlink-to-`fixtures` path exclusion is judged on unresolved relative parts (`:465`) — consistent
  with `norecursedirs`; fine.

---

## 3. Skip-manifest governance (`skip_manifest.py`, `dev/expected_skips.toml`)

Verified sound: TOML table scoping of the trailing `[[skip]]` entries after `[gate]` is correct
(headers are absolute; all 124 entries load — probed, a plausible false alarm checked and cleared);
both-direction JUnit check is wired into all three CI jobs (`ci.yml:129,185,236`); floors equal the
checked-in baseline (`test_gate_floors_equal_the_checked_in_collection_baseline`); loader rejects
typos/empty/wildcard conditions (`skip_manifest.py:110+`).

### S1 [MEDIUM] A `module =` entry is blanket coverage for every present *and future* skip in that module
- Where: `SkipEntry.matches` (`skip_manifest.py:58-62`) — prefix match; the only static reverse
  check is `test_every_module_entry_skip_is_registered` (`test_test_integrity.py:744+`), which asserts
  scanned ⊆ registered, **not** equality.
- Live instance: `amussis.tests.lang.common.test_treesitter_relative_graph` is registered as a
  `module` entry (`dev/expected_skips.toml:310`) but has **no** module-level skip — its
  `importorskip` is inside the test body (`test_treesitter_relative_graph.py:16`, confirmed by
  scanner returning `[]` for the file). Consequence: any future per-test skip added anywhere in
  that module is pre-approved by this entry, no nodeid review needed. The manifest's audit value
  ("one entry = one reviewed decision") leaks exactly where module entries were meant to be narrow.
- Fix direction: assert registered ⊆ scanned for module entries (allowing entries whose static
  skip is per-test to be reclassified to nodeids), so a module entry must correspond to an actual
  module-scope construct.

### S2 [LOW-MEDIUM] `command` probe allowlist constrains only the first token (latent widening)
- Where: `skip_manifest.py:37` (`COMMAND_PROBE_ALLOWLIST = {"cargo"}`), check at `:138-145`,
  execution at `:219-240` (`subprocess.run(shlex.split(...), timeout=15)`).
- Calibration: the only live entry is the fixed `cargo clippy --version`
  (`dev/expected_skips.toml:567`), so nothing arbitrary executes today. The latent issue: the
  allowlist constrains only token 1, so a future entry `cargo build`/`cargo run …` would execute
  build scripts from the checked-out tree on every manifest check, including PR CI — inside a gate
  whose docstring promises pure bookkeeping (`skip_manifest.py:9`). No shell is involved, so this
  is vocabulary widening, not injection. Fix: allowlist full command strings (or `<tool> <subcommand>`
  pairs), not first tokens.

### S3 [LOW-MEDIUM] Existence fallback lets a `[param]` entry be validated by a *different* param `[verified]`
- Where: `test_expected_skips.py:604+` (`_entry_is_in`), present-condition branch: falls back to
  `base in known or any(test_id.startswith(f"{base}[") …)`.
- Probe: entry `…test_f[rust]` with `present=tree-sitter-language-pack`, host without the pack,
  known set containing only `…test_f[cxx]` → `_entry_is_in` returns True. I.e., deleting/renaming
  the `[rust]` parametrization (the exact regression the manifest comment at `expected_skips.toml`
  describes) is **not** caught by `test_every_manifest_target_still_exists_in_the_tree` on a core
  host; only the full-profile JUnit STALE direction catches it, later and slower. The docstring
  acknowledges the trade-off; the false-positive-by-sibling-param is broader than acknowledged.
  Fix: in the fallback, require the sibling param to share the entry's *function* (it does) and
  additionally record which param ids the fallback excused, failing if the excused set is non-empty
  in the profile where the condition's distribution is installed.

### S4 [LOW] Contradictory/multi conditions are silently inert
- `condition_holds` (`:268+`) ANDs all conditions; an entry carrying both `missing = X` and
  `present = X` never holds, hence is never expected and never stale — a dead entry passes every
  gate forever. `load_manifest` cross-checks single conditions but not contradictions. One-line
  guard in the loader (reject `missing` ∩ `present` on the same distribution) closes it.

### S5 [LOW] Collection-floor provenance is self-referential
- `dev/collection_baseline.toml` and the `[gate]` floors in `expected_skips.toml` must merely equal
  each other; lowering both in one commit passes `test_gate_floors_equal_…`. This is the standard
  in-repo-ratchet limitation (review-diff is the real anchor) — noted once here and in §4 rather
  than per-ratchet. The floor design itself (exact equality with measured baseline, `12052/12061`
  differing by only the 9-test profile delta) is good.

---

## 4. Ratchet pins (`tools/arch/`)

All three ratchets are self-referential by construction (the pin and the pinned value live in
commits a reviewer must diff). That is acceptable governance *if* the in-tree test at least bites
between baseline edits. Assessment per ratchet:

### R1 [MEDIUM] Typecheck ratchet: 12 mypy subprocesses in the required gate; new packages are invisible
- Where: `tools/arch/test_typecheck_ratchet.py:181` (allowlist run) + `:204` loop — one
  `_run_mypy` per `WAVE_BUDGETS` entry (`:41`, 11 packages, all budget 0 and already allowlisted,
  so the loop re-measures what the allowlist run just proved), each with `timeout=120` (`:109+`).
  The file is in `testpaths`, so this is required-CI wall-time: up to ~12 sequential mypy runs.
  Fix: when budget is 0 and the package is allowlisted, the allowlist run already covers it —
  skip the per-package invocation (keep it only for non-allowlisted packages), or run one mypy
  invocation over all unlisted packages and bucket lines (the `_package_errors` splitter already exists).
- Coverage hole: a **new** top-level package (not in `WAVE_BUDGETS`, not in `[tool.mypy].files`)
  is checked by nothing — budgets only shrink for enumerated packages. Fix: assert the set
  {allowlisted ∪ budgeted} ⊇ all packages under `amussis/` (one `rglob` of `__init__`-bearing dirs).

### R2 [LOW-MEDIUM] Facade ratchet is AST-import-only; dynamic imports are invisible
- Where: `tools/arch/facade_lint.py` — `collect_metrics` walks `ast.Import/ImportFrom` only
  (0 occurrences of `import_module`/`__import__` in the file). `importlib.import_module("amussis.engine._state…")`
  or `__import__(...)` bypasses `test_facade_bypass_ratchet` (`test_arch_boundaries.py:367+`) while
  `MAX_BASELINE_PAIRS` (`:376-382`, state=272/plan=64/scoring=46) still passes. The baseline-as-ceiling
  shape (grown-baseline test at `:493+`) is otherwise sound. Fix proportionate: grep-level rule in
  the same instrument flagging string literals that name the private packages in importlib calls.

### R3 [LOW] Ratchet constants are the only anchor for their own baselines
- `ALLOWLISTED_FILE_FLOOR = 608` (`test_typecheck_ratchet.py:34`), `MAX_BASELINE_PAIRS`,
  `MAX_RUNTIME_UPWARD_EDGES` (`test_arch_boundaries.py:207` asserts the dict sums to the constant —
  editing both sides passes), skip floors (§3 S5). Each is one reviewed diff away from neutering,
  which is inherent; the residual risk worth recording is that **no** ratchet records its history
  (e.g. a `ratchet-log` comment with date+reason per raise), so a raise is indistinguishable from
  drift in blame. Cheap fix: require a dated comment line adjacent to each constant raise (linter-enforced
  or review-enforced — either is better than silent).

---

## 5. Critical-path invariant pins

### C1 [MEDIUM] D-enrich shape (resolved members + stale `execution_status="active"`) has no enrich-scope pin
- The validated live defect (`bractea-v2-findings.md` D-enrich: cluster with open=0 but
  `execution_status="active"` forced 66 historical bulk-enrich steps) has a neighbouring pin file,
  `amussis/tests/commands/plan/test_empty_triage_scope.py`, but its fixture (`:24-48`) models the
  completed cluster as `execution_status="done"` with a `fixed` member. Tests pin the done-shape
  (legacy history validation, `["past"]` at `:62,101`) and the reopened-shape (`:117+`), never the
  **fixed-member + still-active** shape that actually shipped, in the enrich-scope context.
  `test_triage_completion_cleanup.py:306` pins handoff behaviour for stale-active, not enrich-scope
  inclusion. Note the resolve-path transition itself *is* pinned
  (`test_sequential_cluster_resolution.py:73-89`: first resolve → `active`, second → `done`, via
  `cmd_plan_resolve`) — the gap is only which clusters `unenriched_clusters` scopes in. Fix: add the
  exact shape (all members fixed, `execution_status="active"`, no explicit scope) asserting
  `unenriched_clusters` excludes it — fail-pre/pass-post against whichever repair is chosen.

### C2 merge_scan precedence — well pinned; one asymmetry remains
Extensive, mutation-aware coverage exists (`test_deleted_file_suspect_resolution`,
`test_clean_zero_auto_resolve`, `test_reduced_coverage_merge` incl. the force-resolve
short-circuit at `:210`, `test_trusted_import_reconcile`, `test_manual_scan_verification`
attested-exclude strict exemption, canonical-false-positive freshness in
`test_app_canonical_skip_freshness`). Residual: `semantic_corrections` interaction with
`confirmed_detectors` is exercised only through `test_state.py:676+` happy paths; no test pins
correction-vs-suspect precedence (a corrected id whose detector is suspect should not be
auto-resolved by `verify_disappeared` — `merge.py:308+` ordering). [INFERENCE] that this ordering
is unpinned; worth one precedence-matrix test row rather than a new file.

### C3 Queue-order guard — well pinned; integration is routinely bypassed in tests
`test_queue_order_guard.py` (20 tests: front/cluster-member/stale/resolved/detector-pattern/
target-threshold) plus degraded-mode and target-propagation suites pin the guard itself thoroughly.
Note `test_cmd_resolve.py:231` and `test_locked_rmw_commands.py:126` monkeypatch
`_check_queue_order_guard → False`, and `test_queue_order_guard.py:31-41` stubs `sys.modules` +
`importlib.reload` to import it — the reload is restored in `finally`, but a failure mid-reload
would leak a stubbed module into later tests (order-dependent flake surface). Low severity; the
direct-guard pins are the real evidence.

### C4 Isolation: registry resets are manual and failure-unsafe
- `amussis/tests/lang/common/test_lang_discovery.py:222,441+` pairs `reset_runtime_state()` with
  `load_all()` at test *end* (not in `finally` via fixture): an assertion failure between reset and
  restore leaves the process registry empty for every subsequent test — the failure mode then
  presents as unrelated failures elsewhere. The `clean_generic_registry` fixture
  (`amussis/tests/lang/common/conftest.py:23+`) shows the correct pattern exists in-tree but is
  opt-in, not autouse. Same shape: `importlib.reload(javascript)` in
  `amussis/languages/javascript/tests/test_external_test_discovery.py:76` with no restore.
  Fix: promote a reset+load_all autouse fixture for the discovery test modules (try/finally),
  and restore the javascript module after reload. [INFERENCE] on flake probability; the
  no-`finally` structure is verified by reading.

---

## 6. Slow-test concentration (summary)

- Typecheck ratchet: ~12 sequential mypy subprocesses inside required `testpaths` (R1) — the single
  largest avoidable wall-time item.
- `test_every_manifest_target_still_exists_in_the_tree` spawns a full `--collect-only` subprocess
  (~3 s measured for 13,147 tests) inside the test that then runs in the suite it collects; acceptable
  but it doubles collection cost per run.
- Guard `resolve()` per write (H8) — measured negligible (~30 µs/write); not a factor.
- Integrity gate itself: a full `scan()` AST-walks the whole tree (~6 s for its 21 tests) on every
  run, and `_scan_cached` is only `lru_cache`d per process — fine today, the first thing to shard
  or cache-to-disk if the tree grows.
- Hermetic subprocess probes carry `timeout=120/180` (`test_hermetic_state.py:415,707`) — they are
  the slowest single tests by design; fine, but they are also the only coverage for H1-adjacent
  shapes, so they cannot be sampled away.
- Positively: `test_arch_timing.py` is correctly excluded from required gates with documented rationale.

---

## Prioritized Top-5

1. **H1 — subprocess children unguarded** (`_hermetic_state.py:415-445`): silent real-`.amussis`
   writes from any child interpreter; contradicts the guard's stated completeness. Verified overwrite.
2. **M1 — helper-function asserts unscanned, live rule-2 violation** (`test_command_package_entrypoints_direct.py:35`):
   the meta-gate is green over a tree that breaks its own headline rule; the vacuity class it was
   built to eliminate can return by simple refactoring.
3. **M2 — aliased module-skip spellings defeat rule 7** (`test_test_integrity.py:157,187`):
   `import pytest as pt` / `p.skip(allow_module_level=True)` / `globals()["pytestmark"]` all skip
   whole modules under pytest and are scanner-invisible `[verified]`.
4. **H2 — hardlink-out write channel** (`_hermetic_state.py:431`), with H3 fd/int-truncate as a
   latent companion (`:348,443`): verified unaudited mutation of real state files while
   `_GUARD_ACTIVE` is true; H3's suite-reachable trigger is unshown, so H2 carries the ranking.
5. **C1 — D-enrich stale-active enrich-scope shape unpinned** (`test_empty_triage_scope.py:24-48`
   fixture models only `done`; resolve-path `done` transition itself is pinned at
   `test_sequential_cluster_resolution.py:73-89`): the exact shape that cost a full live cycle has
   no fail-pre/pass-post pin in the enrich-scope context, so that repair can land without evidence.

Next tier: H4 (thread-lifetime race), H5+M4 (silent wheel fallback; py311 syntax crash),
S1 (blanket module entries), S2 (cargo probe vocabulary), R1 (mypy subprocess count).
