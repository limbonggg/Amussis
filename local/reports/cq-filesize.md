# CQ1 — module-size ratchet (≤500 lines)

Status: done. Branch `fix/filesize-ratchet` in `/home/viclatez/w10-cq`.
No commit, no push. Measurement only — no production module was
shrunk or split.

## What was built

The repository documented a ≤500-line convention for production
modules (structural-split guidance) with nothing enforcing it. The
new instrument follows the established ratchet shape exactly
(machine-generated baseline beside the linter, `--write-baseline`
regeneration, anti-deletion meta-pin, count that may only shrink):

| Piece | Path |
|---|---|
| Linter | `tools/arch/filesize_lint.py` |
| Baseline (generated census) | `tools/arch/filesize_baseline.json` |
| Tests | `tools/arch/test_filesize_ratchet.py` (6 tests) |
| Registration | `pyproject.toml` `testpaths` (runs under `make tests`, same mechanism as the other arch instruments) |
| Anti-deletion | names added to `RATCHET_TESTS` in `tools/arch/test_arch_boundaries.py`; the meta-pin now also scans `test_filesize_ratchet.py` by name, mirroring the state-umbrella handling |
| Docs | `dev/ARCHITECTURE.md` §1 mechanism row, §4 module-size paragraph, §7 honesty row; `AGENTS.md` mechanisms table row |

## Semantics

- **Scope**: `*.py` under `amussis/`, excluding any path with a
  `tests`, `data`, or `__pycache__` component (same exclusion the
  facade/umbrella lints use, so colocated `languages/<lang>/tests/`
  are out of scope like `amussis/tests/`).
- **Measure**: total physical lines (`splitlines()` length, comments
  and blanks included). Chosen deliberately: simplest honest
  measure, cannot be gamed by moving code into comments, matches
  `wc -l` and the examples behind the convention. Documented in the
  linter docstring and `dev/ARCHITECTURE.md` §4.
- **Failures**: (1) a NEW oversized module not in the baseline;
  (2) a grandfathered module grown past its recorded size — the
  baseline number is a per-file ceiling, so there is no headroom to
  spend; (3) a stale baseline entry (file dropped to ≤500 or
  disappeared) — it must leave the baseline, the same two-way
  discipline as the expected-skip manifest.
- **Shrink-only**: `MAX_BASELINE_FILES = 55` in
  `test_filesize_ratchet.py` pins the entry count; admitting a new
  oversized module to the baseline requires editing that pin in
  review, not just regenerating. `MAX_LINES = 500` is pinned by
  `test_filesize_limit_matches_the_convention`.
- **Regeneration**: one command —
  `python tools/arch/filesize_lint.py --write-baseline` — prints the
  census and rewrites the baseline sorted by path. Verified
  idempotent (second run: empty diff).

## Baseline census

55 production modules over 500 lines, individually listed with LOC
in `filesize_baseline.json` (36,349 lines total above the limit;
largest: `intelligence/review/importing/parse.py` at 1140,
`engine/_state/merge_issues.py` at 1005, `engine/_state/schema.py`
at 976). The baseline is the honest current census, expected to be
large; it may only shrink as modules are split. Nothing was shrunk
to make the numbers smaller.

## Verification (fail-pre / pass-post)

- **Fail-pre (new module)**: planted a 601-line probe module at
  `amussis/engine/probe_oversized_filesize.py` —
  `filesize_lint.py --check` exited 1 (`NEW oversized module …`)
  and `test_filesize_ratchet` failed. Probe removed; check passes.
- **Fail-pre (growth)**: appended 5 lines to a grandfathered module
  (501 → 506) — check exited 1 (`grew 501 -> 506`). Restored
  byte-identical (`git diff` empty); check passes.
- **Pass-post**: `--check` exits 0 on the real tree;
  `test_filesize_ratchet.py` 6 passed;
  `test_arch_boundaries.py` + `test_filesize_ratchet.py` +
  `test_state_umbrella_ratchet.py` 47 passed;
  `test_ratchet_assertions_still_exist` passes with the new names;
  `test_ci_contracts.py` 21 passed; `test_test_integrity.py`
  29 passed; `ruff check` clean on all touched files; mypy clean on
  the two new files (outside the allowlist, checked ad hoc).
- **Stale arm**: covered by the synthetic-census self-probe
  `test_filesize_verdict_flags_new_grown_and_stale` (new + grown +
  stale + shrink-passes), so the two-way discipline is pinned
  without mutating the real tree.

## Files changed

- `tools/arch/filesize_lint.py` (new)
- `tools/arch/filesize_baseline.json` (new, generated)
- `tools/arch/test_filesize_ratchet.py` (new)
- `tools/arch/test_arch_boundaries.py` (anti-deletion names + scan)
- `pyproject.toml` (`testpaths` += filesize test file)
- `dev/ARCHITECTURE.md` (§1 row, §4 paragraph, §7 row)
- `AGENTS.md` (mechanisms table row)

## Residual risk / notes

- The count pin (55) was set at the initial census. The first real
  split that drops a module to ≤500 must regenerate the baseline
  and lower `MAX_BASELINE_FILES` in the same change; the stale-entry
  failure is what forces the regeneration, and the count test is
  what stops the number drifting back up silently.
- Physical-line counting means a module at 501 lines whose 501st
  line is a trailing comment still counts as oversized. That is the
  documented, deliberate trade-off (no comment-padding loophole);
  the remedy is the structural split the guidance already prescribes.
- `make tests` runs the new file through `testpaths`; no Makefile
  change was needed (the arch instruments ride `pytest -q` over
  `testpaths`, exactly like `test_arch_boundaries.py`).

## Review fix (growth-by-regeneration)

The count-only pin (`MAX_BASELINE_FILES`) let a grandfathered module
grow and then legitimize the growth by running `--write-baseline`:
count unchanged, so every test still passed. Fixed the same way the
facade ratchet pins sizes:

- `MAX_BASELINE_LINES` in `test_filesize_ratchet.py` pins a per-file
  ceiling for all 55 census entries (the analogue of
  `MAX_BASELINE_PAIRS`). `test_filesize_baseline_size_does_not_grow`
  now fails on: count above 55, a baseline entry with no ceiling, an
  entry above its ceiling, or a ceiling with no baseline entry
  (coupled edit when a module leaves the oversized set).
- Replay of the reported probe (grow `tools_cfg_parser.py`
  501 → 507, `--write-baseline`): `--check` passes against the
  regenerated honest baseline, but the size pin fails —
  `tools_cfg_parser.py 507 > 501` — until the pin is deliberately
  edited. Tree restored byte-identical; all 6 tests pass again.
- Lint docstring now states the exact rule (regeneration records
  honest shrinks; raising a size or admitting a module is a pin
  edit, reviewed as policy). `dev/ARCHITECTURE.md` §1 count corrected
  Four → Five mechanisms; §4 pin description updated; §1 `make arch`
  sufficiency sentence now names module size.
