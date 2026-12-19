# D-18 external honest-cycle evidence

Status: **full honest cycle recorded — public PyPI release remains
owner-triggered.**

The public release gate in `docs/development/release/PUBLISHING.md` requires a full honest
external cycle: a fresh agent drains the queue on a real external repository
with zero force flags, and the strict score reflects only verified work.

## Full cycle — `foutaise/texttable`

- Repository: `https://github.com/foutaise/texttable.git` (Python), pinned at
  `60245bbdc680b91b7ed1561e3f1755f0ed8dbfa6` ("Switch to version 1.7.5").
- Run by a fresh agent starting from `docs/SKILL.md`, on a shallow scratch
  clone outside this repository.
- Before: 40 open issues; execution queue 6 items; strict 60.8/100, verified
  60.8/100, overall 60.8/100.
- Queue items fixed in order (all actual code/test/docs changes):
  1. `smells::texttable.py::annotation_quality` (13 findings): specific
     return annotations on the 13 public functions (`Texttable` self returns,
     `obj2unicode -> str`, `draw -> Optional[str]`).
  2. `smells::texttable.py::raise_without_from` (2): bound `as err` and
     chained both `FallbackToText` raises with `from err`.
  3. `smells::texttable.py::silent_except` (1): removed `except ValueError:
     pass` in `_fmt_int`, routing non-integer-literal input through
     `_to_float`; fallback semantics verified.
  4. `orphaned::tests.py`: renamed `tests.py` to `test_texttable.py` and
     updated tox paths so default pytest discovery finds the real suite.
  5. `smells::texttable.pyi::star_import`: replaced `from typing import *`
     with the four names the stub uses.
  6. `unused::tests.py::cjkwrap`: replaced the presence-only import with
     `pytest.importorskip("cjkwrap")` and removed the try/except wrapper, so
     the CJK test genuinely skips when cjkwrap is absent and asserts when it
     is present.
- Follow-up commit reconciled the stub's `draw` type, fixed the
  `set_precision` error text, and dropped Python 2 classifiers/tox env because
  the new annotations use Python 3 syntax; there is no behavioral change for
  supported Python 3 versions, while Python 2 support was intentionally
  dropped (legacy Python 2 branches remain as dead code).
- Tests: scratch venv `pytest test_texttable.py -q` -> 66 passed; default
  discovery `pytest -q` -> 66 passed after the rename. Workspace venv without
  cjkwrap: 65 passed, 1 honest skip.
- After corroborating rescan: 40 -> 1 open, 6 fixed, 0 wontfix; strict
  98.2/100, verified 98.2/100, objective 98.2/100, overall 98.2/100
  (see the issue-record reconciliation below).
- Final-tree rescan after follow-up commit `9995699` (2026-12-16): exit 0;
  40 total, 1 open, 6 fixed, 0 wontfix; strict 98.2/100, verified 98.2/100,
  objective 98.2/100, overall 98.2/100; `amussis next --format json` reports
  `total: 0`, `items: []`.
- Queue-empty proof: `amussis next` reports `Queue: 0 items` / `Queue
  cleared!`; `amussis next --format json` reports `total: 0`, `items: []`;
  `amussis backlog` reports `Queue: 0 items` / `Nothing to do!`.
- Zero `--force*` flags; no skip, suppress, exclude, zone, config edit, or
  suppression comments were used. All six resolutions were corroborated by
  rescan; strict == verified == overall.

### Issue-record reconciliation

The 40 before-scan issue records reconcile exactly as:

- **6 fixed queue records** covering 19 detector findings: 13
  `annotation_quality` + 2 `raise_without_from` + 1 `silent_except` +
  `orphaned::tests.py` + `star_import` + `unused::tests.py::cjkwrap`.
- **33 auto-resolved scope-out records** (`auto_resolved`): 30 `B101`
  assert findings in `tests.py` (`file_deleted` after the test-file rename),
  `smells::tests.py::deferred_import` (`file_deleted`),
  `test_coverage::tests.py` (`file_deleted`), and
  `test_coverage::texttable.py` (`scan_absent`, satisfied by recognizing the
  renamed test suite).
- **1 open record**: `structural::texttable.py` (T3, large cohesive module).

6 + 33 + 1 = 40. The score attribution is dominated by the test-zone
correction: `test_coverage` contributes +35 points (denominator 49 -> 28) and
`security` +1 point (the 30 test `assert` findings leave production scope),
alongside the six queue fixes; the 33 scope-out records are re-zoning and
test-recognition effects, not rewrites of those findings.

### Known limits of this cycle

- The score increase includes the scope correction above: renaming `tests.py`
  to `test_texttable.py` correctly moves the real test suite out of
  production scope, so the 30 test assertions and the prior `untested_module`
  records leave production scope. The six queue fixes themselves were real
  changes, not suppression.
- One structural finding remains open: `structural::texttable.py` (large
  single cohesive module, T3). It was never in the execution queue during
  this cycle; splitting the distributed single-module library was judged
  harmful churn and it was not marked wontfix or false-positive.
- `boilerplate_duplication` coverage was reduced (jscpd/npx unavailable) in
  both scans; no subjective review was performed, so all scores are
  mechanical-only.
- Legacy Python 2 compatibility branches remain dead code after the Python 3
  annotation change; it is not a behavioral no-op on Python 2, and declared
  support was trimmed in the follow-up commit.

## Gate statement

- **Fresh agent following `docs/SKILL.md`:** yes; the cycle was run in a
  fresh-context agent on a scratch clone outside this repository.
- **Execution queue drained:** yes; `amussis next` reports 0 items and
  `backlog` reports 0 items. One judged T3 structural finding
  (`structural::texttable.py`) remains open by design; it was never in the
  execution queue and was not marked wontfix or false-positive.
- **Zero force flags:** yes; no `--force*`, skip, suppress, exclude, zone, or
  config edit was used.
- **Strict score reflects verified work:** strict == verified == 98.2, all
  six queue records are `scan_corroborated`, and there are 0 wontfix items.
  The score jump is dominated by the test-zone correction described above
  (`test_coverage` +35 from denominator 49 -> 28; `security` +1 from 30 test
  asserts leaving production scope); the six queue fixes are genuine, but
  the headline rise is not solely per-finding repair.
- **Final tree rescanned:** yes; the 2026-12-16 rescan above ran after the
  last follow-up commit `9995699`, confirming 1 open / 6 fixed / 0 wontfix
  and queue 0.
- **Public PyPI release:** still owner-triggered; no tag or PyPI release has
  been published.

## Earlier partial run — `psf/requests` (superseded for the gate)

- Repository: `psf/requests` shallow clone (external scratch checkout).
- Before: 98 open issues; strict 93.2/100; verified 93.2/100.
- Fix: added explicit exception chaining to the 14 in-except raises in
  `src/requests/adapters.py` (`smells::src/requests/adapters.py::raise_without_from`).
  `tests/test_adapters.py` 1 passed; `tests/test_requests.py` 142 passed,
  1 skipped, 1 xfailed, 197 setup errors from the missing `pytest-httpbin`
  fixture plugin.
- Rescan: 98 -> 97 open; strict unchanged at 93.2/100; verified 93.2/100.
- This was not a full cycle (97 objective items remained; strict unchanged),
  so it is kept as mechanics evidence only and does not satisfy the gate.

## Public release

The external honest-cycle criterion is met by the `texttable` run. PyPI
publishing itself remains owner-triggered and still requires the other
release criteria in `docs/development/release/PUBLISHING.md` (green required CI, finalized
CHANGELOG/version, annotated tag, owner approval). No tag or PyPI release has
been published.
