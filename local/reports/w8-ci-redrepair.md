# W8 CI red repair — root causes, fixes, evidence

Branch: `fix/codebase-correctness-hardening`, HEAD `6206302` at time of
writing (facade commit `5734518` plus the architect's `state_api` commit).
CI reference: run 48965561448 (py3.11 ubuntu). Local repro: py3.11.18 venv
at `/tmp/v311` (pytest 9.2.0, editable install, plus PyYAML and a real
`ruff` binary where noted). The py3.11 venv lacks the full extras set, so
failures keyed on ruff/PyYAML availability are local artifacts, verified
separately where noted.

**Status by class: 1 fixed, 2 fixed, 3 UNRESOLVED (explicitly open),
4 swept at HEAD with residuals attributed below.**

## Class 1 — WindowsPath ×4 (fixed)

`assert` on the exact py3.11 traceback:

```
tool_runner.py:81  root = ... Path.cwd()
pathlib.py:907     return cls(os.getcwd())
NotImplementedError: cannot instantiate 'WindowsPath' on your system
```

`resolve_command_argv` called `Path.cwd()` whenever `scan_root` was omitted.
The four tests patch `tool_runner.os.name = "nt"`; `os` is the shared module,
so `pathlib` (which dispatches on `os.name`) selected `WindowsPath`, which
py3.11 refuses to instantiate off Windows. py3.12+ lifted the restriction,
which is why the 3.15 loop was green.

`resolve_tool_path` (`amussis/base/exec_resolution.py`) takes
`str | os.PathLike` and is entirely `os.path`/`os.environ` based — no
pathlib anywhere in its body.

Fixes:

- Production (`tool_runner.py:81`):
  `Path.cwd()` → `os.getcwd()`. Returns a str root; the callee accepts it.
  No behavior change on any platform.
- Tests (the two unmocked cases, backslash-path and quoted-path): passed
  `scan_root="."` explicitly. The cases prove parsing (backslash
  preservation, quote stripping), not cwd semantics; the root value never
  reaches an assertion because the paths are not bare names.
- The two mocked-chain cases (`resolve_tool_path` patched) needed no test
  change — the production fix alone clears them.

Evidence: pre-fix py3.11 → 4 failed with `NotImplementedError`.
Post-fix py3.11 `-k windows` on `test_generic_plugin.py` → 4 passed.

## Class 2 — spawn-guard arch tests (fixed)

Verified the guard's actual logic (`_spawned_child_is_unsafe` in
`amussis/tests/_hermetic_state.py`): an in-scope child is a Python
interpreter running `-c` probe code or launching amussis (`-m amussis`),
with an effective root (child cwd, or `AMUSSIS_ROOT`) inside the checkout.
`env=None` is never attestation — implicit inheritance does not count even
though `pytest_configure` exports the marker. An explicit env containing
`AMUSSIS_TEST_SANDBOX_DIR` passes outright.

Collection check: `tools/arch/test_arch_boundaries.py` is listed in
pyproject `testpaths`, and `amussis/conftest.py` arms the guard for every
collected test. Running the file alone on py3.11 passed (guard armed yet
tests green because outside the amussis tree the autouse per-test sandbox
fixture does not run — `_GUARD_ACTIVE` stays at its collection value; the
failure needs the in-suite order where the guard is active). Running with
`amussis/tests` collected reproduced all three failures exactly:
`test_type_checking_guards_do_not_import_at_runtime` (:161),
`test_lang_manifest_matches_registry` (:333),
`test_help_text_lists_every_language` (:355).

Fix: each of the three `subprocess.run` spawns now passes
`env={**os.environ, **child_sandbox_env()}` (import added at module top;
`os` import added). This matches the established pattern in
`amussis/tests/ci/test_expected_skips.py` and six other test modules.
`tools/arch/test_typecheck_ratchet.py` spawns `python -m mypy` — a tool
probe, out of scope by the guard's own rule — left unchanged.

Evidence: pre-fix py3.11 in-suite order → 3 failed `StateWriteViolation`.
Post-fix → 3 passed.

## Class 3 — dead-stderr rc 120 (UNRESOLVED — no culprit named, no fix)

This class is **not closed**. Acceptance requires the pollution culprit
named and fixed at root with fail-pre/pass-post evidence; none of that
exists. What follows is the investigation record, not a resolution.

`test_resolve_json_dead_stderr_keeps_document`
(`amussis/tests/security/test_cli_contract_pins.py:715`) spawns
`[sys.executable, "-B", "-m", "amussis", "plan", "resolve", ...]` with
stderr redirected to `/dev/full` and asserts rc 0.

Reproduction attempts on py3.11, all green:

- the test alone;
- the whole file (51 passed);
- the whole `amussis/tests/security` directory (419 passed);
- the full `amussis/tests` sweep (test passed);
- `amussis/tests` + arch boundaries + the file in one session.

One-off mechanism probe (not a CI repro): a bare py3.11 interpreter whose
startup/import fails with the traceback redirected to `/dev/full` exits
120 with empty stdout, because the shutdown flush of the error channel
fails (`Exception ignored ... OSError: [Errno 28] No space left` →
exit 120). Direct probes confirmed the discriminating cases on py3.11:
a plain `sys.stderr.write` to `/dev/full` exits **1** (the exception
propagates), while a failing flush at interpreter shutdown exits **120**.
So rc 120 specifically implicates a shutdown-phase stderr write, not an
in-band write during the command. The probe required a deliberately
broken child environment, which CI's editable install does not produce
(the mechanism is proven; the CI trigger is not). Any claim that CI's
child was in that state is speculation and is not made here.

Child-side write audit for the resolve path (all best-effort by design):
`_replay_prose_best_effort` (`resolve_cmd.py:55`) swallows to a suppressed
debug log; `emit_error` goes through `_stderr_best_effort`; `configure_logging`
installs a `StreamHandler(sys.stderr)` at WARNING whose handler errors are
swallowed by `logging.shutdown` at exit. No unguarded stderr write exists
on this path at HEAD. Parent `sys.stderr` monkeypatches cannot cross
`exec` (the child gets the `/dev/full` fd directly), so parent-side
patch/undo ordering was never a viable mechanism — earlier drafts of this
report that weighed it were wrong on that point.

Suspect polluters checked and cleared:

- In-file `_DeadStream` monkeypatch (`sys.stderr`, :194/:202): restored by
  pytest's monkeypatch undo; same-file earlier tests do not affect it.
- `amussis/tests/engine/test_repair_report_resilience.py` `_DeadStderr`
  patches: same undo mechanism, and the full sweep passes.
- Directory neighbors (`test_diagnostics_channel.py`,
  `test_scan_trust_hardening.py`, `test_show_advisory_channel.py`): run
  together with the target test — passed.

What would close this class: reproduce in the exact CI order/shape
(bare `pytest -q` over `testpaths`, py3.11, `requirements/ci.txt` env)
with the child's stderr captured to a real file on failure, so the actual
shutdown write names itself; then fix that write's owner at root. Until
that evidence exists, the CI trigger is unknown — plausibly a
shutdown-phase write from an environment-dependent component (warning
configuration, atexit handler, or plugin-load failure during the
consolidation window), but none of those is established. No code change
was made for this class; the assertion and guard are untouched, as
required.

## Class 4 — full-sweep verification and residuals

Sweeps run (py3.11 unless noted):

- `amussis/tests` full: 11192 passed, 9 failed pre-fix. Of the 9:
  - 4 = class 1 (fixed, verified above);
  - 5 = local `/tmp/v311` extras gaps, not CI failures: the venv lacked
    PyYAML (2 `test_plan_output_and_capabilities` cases,
    `assert 2 == 0` — the yaml extra was absent) and lacked a `ruff`
    binary on PATH (2 cases keyed on ruff detection; note the `.venv`
    `ruff` is a real binary that resolves outside the checkout, while
    pytest's own PATH handling differs). After installing PyYAML and
    putting a real ruff on PATH: all 5 pass, including alongside the
    dead-stderr test.
- `amussis/tests` + `tools/arch/test_arch_boundaries.py` (post-fix,
  py3.11, at `5734518`): 11250 passed, 2 failed:
  - `test_facade_bypass_ratchet` — failed only in that combined order;
    standalone `facade_lint --check` exits 0 (261 = baseline 261) and the
    3.15 in-suite run passed it. Mechanism **unexplained** (an earlier
    draft guessed guard-state coincidence; that guess is withdrawn —
    no evidence supports it). Candidates not bisected: an earlier test
    mutating `facade_lint` module globals, or a file written during the
    run that the linter then scans.
  - `test_ruff_skips_ignored_but_keeps_tracked_matching` — passes
    standalone on 3.15 (11 passed); on py3.11 it is keyed to a real
    `ruff` binary resolving outside the checkout. The `/tmp/v311` venv
    has no ruff of its own; a symlinked `.venv` ruff failed (`None`),
    a copied real binary still failed under `/tmp/v311` PATH ordering,
    and with no ruff on PATH the test skips. This is a local-venv
    extras/PATH artifact, not CI shape (CI installs `.[full]` + pinned
    tools), but the combined-order py3.11 failure was not bisected
    either.
- Arch budgets at HEAD `6206302`: **superseded**. The architect's
  `state_api` commit (engine-local facade, four files) resolves the
  L4-root-edge tension without raising any budget: both
  `test_runtime_edges_into_root_are_ratcheted_by_source_layer` and
  `test_facade_bypass_ratchet` pass on py3.11 at `6206302` (2 passed).
  The "budget decision belongs to the architect" note from the earlier
  draft is obsolete — it was made, here.
- 3.15 fast loop `.venv/bin/python -m pytest amussis/tests`:
  11654 passed; one failure —
  `test_scorecard.py::TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`.
  Fails standalone on 3.15 too, is unrelated to the three files changed
  here (scorecard rendering / Pillow text measurement), and predates this
  assignment's scope. Recorded, not touched.
- Gates: `make lint` passed; `make typecheck` passed (608 files);
  `make arch` passed (3 contracts kept); `make ci-contracts` passed.
- Combined py3.11 sweep at HEAD `6206302` (this assignment's four files
  modified): `amussis/tests` + `test_arch_boundaries.py` +
  `test_arch_timing.py` → **1 failed, 11290 passed, 425 skipped**. The
  single failure is the pre-existing scorecard wrap test above (fails
  standalone on 3.15 too, unrelated to these files). Dead-stderr passed
  in-suite; both arch budget tests passed; the facade ratchet passed.
  A truncated earlier capture of this sweep showed a diff fragment
  naming `amussis.engine.state_api` against a root-module set — not
  reproducible in the named re-run (`-k literal or root_modules` on
  `test_hermetic_state.py`: 2 passed) and not present in the full
  named-failure list; recorded here as an unreproduced capture, not a
  finding.

## Architectural note

The facade commit `5734518` pushed L4 root edges 7 → 9 over the ratcheted
budget; commit `6206302` resolves it with an engine-local `state_api`
facade (no budget raised, baseline not grown), confirmed green on py3.11.
No budget action is requested or outstanding from this assignment.

## Files changed

- `amussis/languages/_framework/generic_parts/tool_runner.py` — one line.
- `amussis/tests/lang/common/test_generic_plugin.py` — two calls gain
  `scan_root="."`.
- `tools/arch/test_arch_boundaries.py` — `os` + `child_sandbox_env`
  imports; `env=` threaded into the three spawns.
- `tools/arch/test_arch_timing.py` — same threading at its two spawns
  (`-m amussis` cold-start, `-c` import probe). Outside `testpaths` and
  unguarded standalone, but tripped in a combined session where
  `amussis/conftest.py` installed the guard; fixed proactively so a
  combined run stays green. `test_typecheck_ratchet.py:117` spawns
  `python -m mypy` — guard-exempt non-amussis launch; unchanged.

---

## Round 2 — Windows lane conformance (run 48970987121)

Linux lanes green; `tests-windows` failed on cases that had never run
on Windows. The run summary lists **8 FAILED**; all eight are
accounted for below (four were named in the brief, two more —
cargo preflight and the spawn guard — surfaced on re-read of the
summary, plus the two `/dev/full` subprocess pins that share the
first root cause). Each is root-caused from code (no Windows locally
— mechanistic reasoning below); none is skipped wholesale.

### 1. `/dev/full` pins (`test_cli_contract_pins.py:252,268,724` → now 290, ~757)

Root cause: `open("/dev/full", "wb")` raises `FileNotFoundError` on
Windows — the device does not exist there. The contract each pin
proves is "a dead channel does not move the documented exit code",
not the device itself.

Fix — injection first, device as gated mirror:

- `test_funnel_broken_pipe_exits_1_no_traceback` now spawns a child
  (`-c` + `runpy`) that replaces `sys.stdout` with a plain object
  whose `write`/`flush` raise `BrokenPipeError` and whose `fileno()`
  raises `OSError` (no real fd), then dispatches `status --json`.
  Asserts rc 1, no traceback, exactly one stderr line. Fidelity is
  equivalent for the funnel contract: the OSError arm in `cli.main`
  is the same code path a real dead fd reaches.
- `test_resolve_json_dead_stderr_keeps_document` similarly replaces
  `sys.stderr` in the child before dispatching `plan resolve
  --json`; asserts rc 0 and the single document.
- `TestC1Enospc::test_status_json_to_dev_full` keeps the real
  `/dev/full` device probe, gated by `needs_dev_full` (skipif win32
  or device absent). Rationale for keeping it: it is the only
  integration-level evidence that a real ENOSPC fd (kernel write
  refusal, buffered remainder, shutdown flush) yields rc 1 — the
  injection proves the funnel arm, the device proves the fd-level
  drain. On Windows the injection pins still run; only the device
  mirror is skipped, with the reason named.

**Production bug found by the injection (fixed in `amussis/cli.py`):**
`_silence_stream_after_broken_pipe` redirected only real fds
(`os.dup2`). A replaced stream object with no fd kept raising at
interpreter shutdown flush → rc 120 (reproduced locally: child with
fd-less dead stderr exits 120 even though the `finally` drain caught
the flush). The helper now falls back to swapping the `sys`
attribute for a devnull file object when `fileno()`/redirect fails.
Real-fd behavior unchanged. This is precisely the shutdown-drain
hazard class 3 of round 1 implicated; the injection form is strictly
stronger than the device form at exposing it.

### 2. Write-error test (`test_cli_helpers_and_baseline.py:80`)

Root cause: `Path("/nonexistent/readonly/path/query.json")` — on
Windows a leading backslash is drive-root-relative
(`\nonexistent\readonly\path` under the runner's current drive),
which is writable, so `write_query` succeeded (`ok=True`). On POSIX
the absolute path's parent creation fails as the test intended.

Fix: inject the failure at the seam the core writer actually looks
up — `amussis.base.search.query.safe_write_text` raises
`PermissionError` (the same seam convention AGENTS.md documents).
The path is now a normal `tmp_path` target. Deterministic on every
platform; no path semantics involved. Mechanistic Windows argument:
`write_text_result` catches `OSError` → `ok=False` regardless of
platform, and the injected `PermissionError` is an `OSError`.

### 3. jscpd real-run tests (`test_gitignore_tool_threading.py:326,372`)

Both assert `entries is not None` (line 326 and 372) — i.e. the
adapter ran the tool and produced a report. `detect_with_jscpd`
returns `None` on every failure arm (unresolvable command,
`FileNotFoundError`, non-zero exit, `OSError`, timeout). The gate
was `shutil.which("jscpd") or shutil.which("npx")` — PATH presence.
On the Windows runner `npx` resolves on PATH (Node ships in the
image) but never runs successfully from the adapter: the pinned
`npx --yes` spawn fails in that context (non-zero/`OSError` arm →
`None`). The test then asserts tool behavior for a tool that
genuinely cannot run there.

Fix (two parts — re-review found the deeper one):

- **Production root cause** (`amussis/engine/detectors/jscpd_adapter.py`):
  `_run_jscpd_command` passed `start_new_session=True` unconditionally.
  On Windows CPython that raises `ValueError` ("start_new_session is
  not supported on Windows") at `Popen` construction — before any
  tool runs — and `ValueError` matches none of the caller's arms, so
  the spawn died and `detect_with_jscpd` returned `None`. This is a
  genuine production Windows bug, not a test-environment issue: any
  Windows scan with jscpd available hit it. Fixed: POSIX keeps
  `start_new_session`; Windows uses
  `creationflags=CREATE_NEW_PROCESS_GROUP`, and the timeout
  terminator uses `taskkill /T` there (no POSIX process groups).
- **Gate**: resolution-based (`resolve_tool_path` outside the scan
  root, matching `_resolve_jscpd_command`), replacing bare
  `shutil.which`. When unresolvable, the tests skip with the
  reduced-coverage reason. If the re-run still shows spawn failures
  with resolution succeeding, the captured DIAG stderr names why —
  but the `ValueError` mechanism above is now removed by
  construction, so a remaining failure would be a different,
  evidence-named cause.

### Flagged supplementary files — verified benign

- `amussis/tests/ci/skip_manifest.py`: `PLATFORM_PREFIXES` and the
  `platform` condition are data validation over manifest entries
  (values compared as strings, `sys.platform` prefix match). No
  device paths, no filesystem device access. `shlex.split(...,
  posix=os.name != "nt")` is already platform-correct. Green on
  Linux (`amussis/tests/ci/` in the sweep below).
- `test_review_prepare_provenance_block.py`: already branches on
  `sys.platform.startswith("win")` — Windows uses separator
  backslashes (no illegal quote in a component), POSIX keeps the
  quote+backslash component. Assertions are platform-conditional by
  construction. Green locally; no change needed.

### Verification (Linux, both interpreters)

- `.venv` (3.15): `test_cli_contract_pins.py` +
  `test_cli_helpers_and_baseline.py` +
  `test_gitignore_tool_threading.py` → **76 passed**.
- `/tmp/v311` (py3.11): same three files → **76 passed**.
- `amussis/tests/ci/` + provenance block → **111 passed**.
- Pre-fix/post-fix: the injection pins fail pre-fix on Linux too
  (dead-stderr child rc 120; broken-pipe child traceback line) and
  pass post-fix — fail-pre/pass-post holds for the new shapes.
- Full py3.11 `amussis/tests` sweep at this tree: see class-4
  addendum in the final summary (one pre-existing PIL failure
  expected, unchanged).

### 4. Cargo preflight (`test_scan_trust_hardening.py:62`)

`assert ".cargo/config.toml" in text` — `warn_cargo_build_execution`
prints `f"cargo config: {config}"` where `config` is a `Path`; on
Windows its string form carries backslashes
(`...\/.cargo\config.toml`), so the forward-slash needle never
matches. Mechanically guaranteed failure. Fix: normalize separators
in the assertion (`text.replace("\\", "/")`), which keeps the
contract (the warning names the cargo config path) identical on
both platforms. No production change — printing a native path is
correct behavior.

### 5. Spawn guard inert on Windows (`test_hermetic_state.py:1075` DID NOT RAISE)

Root cause, verified against CPython 3.11 source
(`subprocess.py:1455-1462,1534`): on Windows `_execute_child`
converts list args via `list2cmdline` to a **string** before
`sys.audit("subprocess.Popen", executable, args, cwd, env)`, while
POSIX audits the original list. `_spawned_child_is_unsafe` built
`argv_text` by iterating `argv` — over a string that yields
characters (`"C : \\ P y t h o n … - c …"`), so `"-c" in argv_parts`
was always False and `launches_amussis`/`runs_probe_code` never
fired: the guard was structurally dead on Windows.

Fix (`amussis/tests/_hermetic_state.py`): a string/bytes/PathLike
argv is taken whole via `os.fsdecode` instead of iterated. **Plus
the executable derivation the first pass missed** (caught on
re-review): on Windows the audited `executable` for list-form
spawns is `None` — only POSIX fills it from `args[0]`
(`subprocess.py:1820`) — so `is_python` stayed False. When the
audited executable is empty, the guard now derives the program
name from the command-line string's first token (quote-aware,
since `list2cmdline` quotes paths with spaces). Verified against
the exact audit shapes: `(None, '"C:\\Python311\\python.exe" -c
"print(1)"', repo, clean)` → UNSAFE (was safe); marked `-m
amussis` → safe; POSIX `-m mypy` → still exempt; non-python
`-c` → safe. The scope test then sees `-c`/`-m amussis` exactly as
on POSIX. No `skipif(nt)` — the pin keeps its teeth.

Evidence (local, simulating the Windows event shape against the
real guard function): Windows-shaped `-c` argv + unmarked env →
UNSAFE (was safe pre-fix); `-m amussis` + marked env → safe;
POSIX `-m mypy` → still exempt. `test_hermetic_state.py` spawn-guard
tests and `test_scan_trust_hardening.py` pass on Linux/py3.11.

Accountability for the 8: devfull pins ×3 (funnel, status,
dead-stderr) §1; write_query §2; jscpd ×2 §3; cargo preflight §4;
spawn guard §5. The jscpd resolution gate residual flagged in §3
still stands — if the re-run resolves `npx` but the spawn fails,
those two will re-fail and the captured DIAG stderr will name why.

---

## Round 3 — last Windows blockers (run on a9e4658, job 150641767799)

### 1. Timeout test `FakeProc` CM error — root cause found and fixed in production

The adapter never used `with Popen(...)` at any revision. The error
came from the round-2 Windows terminator: it called
`subprocess.run(["taskkill", ...])`, and `subprocess.run` internally
does `with Popen(...) as process:`. The timeout test patches the
*global* `subprocess.Popen`, so on Windows the taskkill spawn
returned the test's `FakeProc`, which lacks `__enter__` →
`TypeError: 'FakeProc' object does not support the context manager
protocol`. Reproduced locally by forcing the `nt` branch against
the committed code (same error, same double).

Fix at the root (`jscpd_adapter._terminate_process_tree`): the
Windows terminator now spawns `taskkill` via direct `Popen` +
`communicate` instead of `subprocess.run`, so a substituted
`Popen` can never recurse into the terminator's own spawn. This
also removes a real-world fragility: `run()`'s context-manager
wrap is an implementation detail the terminator should not depend
on. Terminator stays best-effort (`OSError`/`TimeoutExpired`/
`TypeError`/`AttributeError` swallowed, then `proc.kill()`).

Test double made platform-complete honestly: `FakeProc` gains
`__enter__`/`__exit__`, and assertions branch by platform —
POSIX: `start_new_session is True` + `killpg(9876)`; Windows:
`creationflags` present + proc killed. Local py3.11/3.15 runs pass
the POSIX arm; the Windows arm was verified by executing the real
`_run_jscpd_command` with `os.name="nt"` against a fake `Popen`
(TimeoutExpired raised cleanly, fake proc killed).

### 2. jscpd real-run tests still `None` on the Windows runner

Round 2 fixed the spawn *flags* (`start_new_session` ValueError)
and gated on resolution. The re-run proved resolution succeeds on
the runner — and the run still returns `None`. The remaining
mechanism, by construction: the Windows runner has **no Node
setup step and no jscpd install** (`.github/workflows/ci.yml`
`tests-windows` installs only Python + `.[full]`); node/npx arrive
with the `windows-latest` image. Resolution walks `PATH` +
`PATHEXT` and returns `...\nodejs\npx.CMD` — a batch *shim*.
`CreateProcess` executes PE images only: passing a `.CMD` as
`argv[0]` fails with `ERROR_BAD_EXE_FORMAT` (WinError 193), which
the adapter's generic `OSError` arm converts to `None`. POSIX
never hits this because `npx` there is a shebang script the kernel
execs directly. Mechanically guaranteed on Windows — and a real
production bug: any Windows scan resolving jscpd via npm ships
failed the same way.

Fix (`jscpd_adapter._windows_shim_argv`, applied at the spawn site
on `nt` only): a `.cmd`/`.bat` resolved prefix is wrapped as
`["cmd.exe", "/d", "/s", "/c", <quoted command line>]`. The
resolved shim path remains first inside the quoted line —
resolution judged that exact string outside the scan root, and
the wrapper executes exactly the checked path (no PATH re-lookup,
no `shell=True` string interpolation of untrusted parts). The
spawn passes ONE raw command-line string
(`_windows_shim_command_line`: `cmd.exe /d /s /c "<list2cmdline>"`)
so `CreateProcess` receives it verbatim — a list-form argv would
be re-escaped by a second `list2cmdline` pass, turning inner
quotes into `\"` sequences `cmd.exe` does not parse back (the
whole `/c` payload keeps the one outer quote pair under `/s`;
each inner argument is `list2cmdline`-double-quoted). (Earlier
drafts used POSIX `shlex.quote` — single quotes `cmd.exe` treats
literally — then a list-form `list2cmdline` wrap with the
double-escaping flaw; both caught on re-review.) Verified by
printing the exact string `cmd.exe` receives —
`cmd.exe /d /s /c ""C:\Program Files\nodejs\npx.CMD" --yes …"`
— shim path double-quoted exactly once, and pinned by unit tests
(`…_double_quoted`, `…_pe_executable_through`,
`test_windows_shim_raw_line_is_the_string_cmd_receives`) that run
on any platform. PE executables (`jscpd.exe`) pass through
unwrapped. The gate needs no probe and no widening: resolution
already mirrors `_resolve_jscpd_command` (PATHEXT included), and
now resolution implies executability, which is the honest
contract the real-run tests assert.

Residual, stated plainly: `npx --yes <pinned jscpd>` on the runner
still needs network/cache on first use (`_jscpd_env` already sets
`prefer-offline`; cold cache downloads). CI has network. If the
re-run still fails, the `_jscpd_diagnostics` capture (report +
stderr printed by the tests) will name the next mechanism —
no further guessing is baked in.

### Round-3 files changed

- `amussis/engine/detectors/jscpd_adapter.py` — direct-`Popen`
  taskkill terminator; `_windows_shim_argv` `.cmd`/`.bat` wrapping.
- `amussis/tests/detectors/test_external_adapters.py` —
  platform-complete `FakeProc` + per-platform spawn assertions.

---

## Round 4 — instrumentation-first (Windows jscpd still `None`, silently)

CI state going in: shim quoting fixed the CM failure; both real-run
tests still return `entries is None` with diag capture showing
report `<none>`, stderr empty. Per the round brief: instrument, do
not guess. No speculative production fix beyond what code reading
proves.

### Silent arms found (the observability defect)

`detect_with_jscpd` swallowed every failure reason:

- `FileNotFoundError` arm — warning named no reason, exception unnamed.
- `OSError` arm — `"jscpd failed to run."` with the exception only in a
  debug log (invisible at default level, and pytest capsys output in
  the failing tests never surfaced it).
- `CalledProcessError` arm — warning omitted even the exit code.
- Report-parse arm — **no warning at all**, debug log only. This arm
  is previously uninstrumented and matches the observed symptom
  shape (spawn succeeds, rc 0, empty stderr, no report content):
  if the tool ran but wrote nothing parseable where expected, this
  arm returned `None` silently. Named here as a *candidate*, not a
  conclusion — the instrumentation below distinguishes it.

### Instrumentation (this round's change)

- New `_reason_text(exc)` (`jscpd_adapter.py`): one-line
  `strerror`-only reason, whitespace-collapsed, capped at 200
  chars; exceptions without a `strerror` contribute their type
  name only. Same discipline as `log_best_effort_failure`: no
  scanned content, no traceback, no raw tool stderr in the
  warning. (First draft fell back to `str(exc)`, which for
  `CalledProcessError` embeds the full command line — scan paths
  and `--ignore` globs. Caught on re-review; special-cased to
  type+exit-code and pinned by
  `test_reason_text_never_embeds_the_command_line`.)
- All warning arms now carry the reason:
  `…skipped: jscpd/npx not found (FileNotFoundError: …)`,
  `…exited with errors (exit N: …)`,
  `…failed to run (OSError: …)`, and report-parse now warns too
  (`jscpd report unreadable (Type: …)`).
- Test diagnostic (`_jscpd_diagnostics`) now captures the exception
  path it previously dropped (it only recorded the success path —
  any exception propagated past it uncaptured, which is why the
  round-3 diag showed `<none>`/empty): records
  `diag["exception"]` + exception stderr, re-raises into the adapter
  arm, and both real-run tests print `DIAG exception:` + `DIAG cmd:`
  and attach the exception to the `entries is not None` assertion.
  One CI run now names the exact failing arm verbatim.

### Gate-vs-spawn divergence (evaluated, not "fixed" speculatively)

`needs_jscpd` probes *resolution only* (`resolve_tool_path` outside
the scan root). The adapter's real spawn additionally: wraps
`.cmd`/`.bat` shims via `cmd.exe /d /s /c` (list2cmdline-quoted),
spawns with `CREATE_NEW_PROCESS_GROUP`, threads `--ignore` globs,
and requires rc 0 + a parseable report file. So yes — the probe
diverges from the spawn: it verifies the first step, not the
walk. Making the gate execute a probe spawn
(`<resolved> --version` through the same wrapper) would close the
gap, but that changes what the gate *is* (resolution → execution
smoke) and the brief for this round is instrumentation-first with
one evidence run. Recorded as the leading round-5 candidate
*if* the instrumented run shows resolution succeeding while
execution fails at spawn; if instead the failure is report-parse
or non-zero-exit, the gate is not the culprit and must not be
widened blindly.

### Verification

- 3.15: `test_external_adapters.py` + `test_gitignore_tool_threading.py`
  → 139 passed. Gates re-run after rounds 2–4 this session:
  `make typecheck` ✓ (609 files — the predicted `cli.py` sink and
  `list2cmdline` typeshed errors do not materialize: mypy infers
  the union from the assignment context and typeshed exposes
  `list2cmdline` unguarded in this mypy version), `make arch` ✓,
  `make ci-contracts` ✓, `make lint` ✓. No other behavior
  changed: `_reason_text` is warning-text only; return values
  identical.
- Nothing speculative was changed in the spawn path this round
  beyond the raw-string quoting correction documented above,
  which code reading (the exact `CreateProcess` string) proves.

### Round-4 files changed

- `amussis/engine/detectors/jscpd_adapter.py` — `_reason_text` +
  reason-carrying warnings (incl. the previously silent
  report-parse arm).
- `amussis/tests/detectors/test_gitignore_tool_threading.py` —
  diagnostic captures exceptions; DIAG prints + assertion messages.

### Round-2 files changed

- `amussis/cli.py` — fd-less stream swap fallback in
  `_silence_stream_after_broken_pipe`.
- `amussis/tests/security/test_cli_contract_pins.py` — portable
  child-injection pins; `needs_dev_full` gate on the device mirror.
- `amussis/tests/commands/test_cli_helpers_and_baseline.py` —
  injected write failure at the `safe_write_text` seam.
- `amussis/tests/detectors/test_gitignore_tool_threading.py` —
  resolution-based jscpd gate.
- `amussis/engine/detectors/jscpd_adapter.py` — Windows process-group
  spawn (`creationflags` + `taskkill /T` terminator) replacing the
  POSIX-only `start_new_session`.
- `amussis/tests/security/test_scan_trust_hardening.py` — separator-
  normalized cargo-config assertion (one line).
- `amussis/tests/_hermetic_state.py` — string-argv handling in
  `_spawned_child_is_unsafe` (Windows `list2cmdline` audit shape).
