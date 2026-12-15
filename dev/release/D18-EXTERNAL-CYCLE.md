# D-18 external honest-cycle evidence

Status: **full honest cycle recorded — public PyPI release remains
owner-triggered.**

The public release gate in `dev/release/PUBLISHING.md` requires a full honest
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
  the new annotations use Python 3 syntax; no behavioral change.
- Tests: scratch venv `pytest test_texttable.py -q` -> 66 passed; default
  discovery `pytest -q` -> 66 passed after the rename. Workspace venv without
  cjkwrap: 65 passed, 1 honest skip.
- After corroborating rescan: 40 -> 1 open, 6 fixed, 0 wontfix; strict
  98.2/100, verified 98.2/100, objective 98.2/100, overall 98.2/100.
- Queue-empty proof: `amussis next` reports `Queue: 0 items` / `Queue
  cleared!`; `amussis next --format json` reports `total: 0`, `items: []`;
  `amussis backlog` reports `Queue: 0 items` / `Nothing to do!`.
- Zero `--force*` flags; no skip, suppress, exclude, zone, config edit, or
  suppression comments were used. All six resolutions were corroborated by
  rescan; strict == verified == overall.

### Known limits of this cycle

- The score increase includes a scope correction: renaming `tests.py` to
  `test_texttable.py` correctly moves the real test suite out of production
  scope, so assertions in the test file and the prior `untested_module`
  finding leave production scope. The six queue fixes themselves were real
  changes, not suppression.
- One structural finding remains open: `structural::texttable.py` (large
  single cohesive module, T3). It was never in the execution queue during
  this cycle; splitting the distributed single-module library was judged
  harmful churn and it was not marked wontfix or false-positive.
- `boilerplate_duplication` coverage was reduced (jscpd/npx unavailable) in
  both scans; no subjective review was performed, so all scores are
  mechanical-only.
- Legacy Python 2 compatibility branches remain dead code after the Python 3
  annotation change; declared support was trimmed in the follow-up commit.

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
release criteria in `dev/release/PUBLISHING.md` (green required CI, finalized
CHANGELOG/version, annotated tag, owner approval). No tag or PyPI release has
been published.
