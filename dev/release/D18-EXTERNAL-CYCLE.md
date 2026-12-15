# D-18 external honest-cycle evidence

Status: **partial cycle only — release gate not yet met**.

The public release gate in `dev/release/PUBLISHING.md` requires a full honest
external cycle: a fresh agent drains the queue on a real external repository
with zero force flags, and the strict score reflects only verified work.

## Recorded external run (partial)

- Repository: `psf/requests` shallow clone (external scratch checkout, not
  part of this repository).
- Scan before: exit 0; 98 open issues; strict 93.2/100; verified 93.2/100.
- Queue context: `amussis next --format json --count 5` listed the
  `smells::src/requests/adapters.py::raise_without_from` finding.
- Fix: added explicit exception chaining (`from e` / `from err` / `from exc`)
  to the 14 in-except raises in `src/requests/adapters.py`. `ruff --select
  B904` reports zero remaining diagnostics on the file.
- Tests: `tests/test_adapters.py` 1 passed; `tests/test_requests.py` 142
  passed, 1 skipped, 1 xfailed, with 197 setup errors from the missing
  `pytest-httpbin` fixture plugin (environmental to that clone).
- Rescan after: exit 0; `-1 resolved`; open issues 98 -> 97;
  `raise_without_from` is gone from `show smells --status open`; strict
  93.2/100 (unchanged at one-decimal precision); verified 93.2/100.
- No force flags were used.

## What this proves

- The scan -> queue item -> behavioral fix -> rescan -> reconciliation
  mechanic works on a real external repository, with a finding genuinely
  resolved and no suppression of the score.

## What this does not prove

- It is not a full cycle: 97 objective items remain, the queue was not
  drained, and the strict score did not move.
- It was not produced by a fresh agent starting from the shipped skill
  document.
- PyPI publishing is still pending the full-cycle gate and an owner-created
  version tag; no release has been published.

## Release gate to clear

Record a new tracked evidence entry (or a release note linked from
`dev/release/PUBLISHING.md`) from a fresh agent running a full honest cycle
on a real external repository with zero force flags, then follow the tag
procedure in `dev/release/PUBLISHING.md`.
