# Typecheck ratchet

`make typecheck` runs `python -m mypy` over the explicit `[tool.mypy].files`
allowlist in `pyproject.toml`, not over the whole tree.  The allowlist is the
ratchet: it may grow only when a package is already clean, its coverage floor
may only rise, and every not-yet-allowlisted package carries an error budget
that may only fall.

The executable harness is `tools/arch/test_typecheck_ratchet.py`, registered
explicitly in the `testpaths` list in `pyproject.toml`.  It runs in the
required test gate; an unregistered instrument would never run in CI.

## Current state

Measured on the integrated stack by `tools/arch/test_typecheck_ratchet.py`,
which expands the `[tool.mypy].files` list; on this branch alone the same list
expands to 766 package `.py` files:

- 46 allowlist entries expand to 808 package `.py` files; the shrink-only
  `ALLOWLISTED_FILE_FLOOR` is 611.
- `python -m mypy --no-error-summary --no-pretty` exits 0 with no errors,
  including `check_untyped_defs` under the scoped overrides.
- All spine migration rounds 1–4 have zero-error budgets and corresponding package
  coverage.  The harness measures the current tree.

The historical numbers below are the initial pre-migration inventory, not today's
allowlist coverage.

## Measured migration surface

The budgets below are the measured isolated counts for each package, run as:

```bash
python -m mypy <package> --follow-imports=skip --no-error-summary --no-pretty
```

Only output lines starting with the package path and containing `" error: "`
count.  A budget of 0 is valid only after the package itself is onboarded to
`[tool.mypy].files`.

| Migration round | Package                            | Files | Measured errors | `ROUND_BUDGETS` |
| ---: | ---------------------------------- | ----: | --------------: | -------------: |
|    1 | `amussis/base`                     |    56 |               9 |              9 |
|    1 | `amussis/engine/planning`          |    13 |               2 |              2 |
|    1 | `amussis/app/commands/review`      |    17 |               6 |              6 |
|    1 | `amussis/app/commands/helpers`     |    21 |               8 |              8 |
|    2 | `amussis/engine/_scoring`          |    18 |              16 |             16 |
|    2 | `amussis/engine/detectors`         |    41 |              23 |             23 |
|    3 | `amussis/engine/_state`            |    22 |              70 |             70 |
|    3 | `amussis/app/commands/plan`        |    73 |              41 |             41 |
|    4 | `amussis/engine/_plan`             |    75 |             144 |            144 |
|    4 | `amussis/intelligence`             |   106 |              97 |             97 |
|    4 | `amussis/languages/_framework`     |   104 |             140 |            140 |

## Migration rounds

- **Migration round 0 — harness.**  Pin the shrink-only coverage floor at 42 files,
  require the existing allowlist to be clean, and ratchet the unlisted migration round
  budgets.  No package onboarding yet.
- **Migration round 1 — first expansion.**  Add `amussis/base/`,
  `amussis/engine/planning/`, `amussis/app/commands/review/`, and
  `amussis/app/commands/helpers/`; consolidate the seven explicit entries now
  covered by those directories (18 -> 15 entries); raise the floor to 142.
  Enable scoped `check_untyped_defs` for the checked set.
- **Migration round 2 — scoring surface.**  Add `amussis/engine/_scoring/` and
  `amussis/engine/detectors/`; consolidate the three explicit `_scoring`
  entries (15 -> 14 entries); raise the floor to 198.
- **Migration round 3 — state and plan mediums.**  Add `amussis/engine/_state/` and
  `amussis/app/commands/plan/` (16 entries); raise the floor to 293.  Type the
  StateModel seams as part of the fixes.
- **Migration round 4 — large packages.**  Add `amussis/engine/_plan/`,
  `amussis/intelligence/`, and `amussis/languages/_framework/`; consolidate the
  two explicit framework entries (16 -> 17 entries); raise the floor to 576.

## Per-migration round procedure

For every package in the migration round:

1. **Measure the scoped package.**

   ```bash
   python -m mypy <package> --follow-imports=skip --no-error-summary --no-pretty
   ```

2. **Fix the scoped errors to zero**, deliberately annotating untrusted data
   boundaries instead of deleting live guards.  Clean up the migration round's
   `[unreachable]` sites as part of the same change.
3. **Onboard the package directory** in `[tool.mypy].files` and delete every
   explicit entry that directory already covers.  Append; never leave a file
   beside its covering directory.
4. **Set the package's `ROUND_BUDGETS` entry to 0** in
   `tools/arch/test_typecheck_ratchet.py`.  The harness asserts that a budget
   of 0 is paired with the directory entry in `[tool.mypy].files`.
5. **Raise `ALLOWLISTED_FILE_FLOOR`** to the new expanded union of the
   allowlist.
6. **Run the full allowlist** and drive it to zero:

   ```bash
   python -m mypy --no-error-summary --no-pretty
   ```

7. **Run the harness.**

   ```bash
   .venv/bin/python -m pytest tools/arch -q -k typecheck_ratchet
   .venv/bin/python -m pytest tools/arch/test_arch_boundaries.py -q
   ```

The combined allowlist run is authoritative because adding typed base modules
exposes errors in files that were already allowlisted.  Do not stop at the
isolated package count.

## Invariants

- `ROUND_BUDGETS` values never rise; they only fall to 0 as packages are fixed.
- `ALLOWLISTED_FILE_FLOOR` only rises; it never shrinks for convenience.
- Entries are added to `[tool.mypy].files` only after their package is clean.
- Adding a directory means removing every explicit file entry it covers.
- The scoped allowlist run is the reproducible gate.  Do not add a whole-tree
  `mypy amussis` test: it is slow and noisy.  A whole-tree run may be used as a
  one-off audit only.
- If another change moves `.py` files out of an allowlisted directory, add the
  new paths to `[tool.mypy].files` or raise the floor in the same change;
  otherwise the coverage-floor test fails on a legitimate move rather than a
  regression.

## Commands

```bash
# Harness
.venv/bin/python -m pytest tools/arch -q -k typecheck_ratchet
.venv/bin/python -m pytest tools/arch/test_typecheck_ratchet.py -q

# Allowlist gate
python -m mypy --no-error-summary --no-pretty

# Scoped package measurement
python -m mypy amussis/base --follow-imports=skip --no-error-summary --no-pretty
```
