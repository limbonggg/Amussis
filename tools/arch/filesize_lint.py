"""Module-size ratchet for amussis.

The repository convention is that production modules stay at or under
500 lines and an oversized module is a signal for a structural split:
the public facade keeps the public names and new siblings stay at or
under 500 (see ``docs/development/PACKAGE_INTERNALS.md`` in ``AGENTS.md``'s
"Where do I put this?" routing and ``docs/development/ARCHITECTURE.md`` §4's facade
discipline).  Until now that convention was prose only, so a new
oversized module slipped in silently.  This tool makes it a ratchet,
in the same shape as ``facade_lint.py``:

  * every production module under ``amussis/`` over ``MAX_LINES``
    physical lines is a violation, unless it is grandfathered in
    ``filesize_baseline.json`` at (or below) its recorded size;
  * a NEW oversized module (not in the baseline) fails;
  * a grandfathered module that *grows* past its recorded size fails —
    the baseline number is a ceiling per file, not just a membership
    list, so there is no headroom to spend;
  * a baseline entry whose file has dropped to 500 lines or fewer (or
    disappeared) is stale and fails until the baseline is regenerated
    — a file dropping under the limit must leave the baseline, the
    same two-way discipline as the expected-skip manifest
    (``tools/ci/expected_skips.toml``): unused allowances fail, they do
    not linger.
  * the baseline is a machine-generated census.  Regenerate it with
    ``--write-baseline`` and review the diff; entries may only shrink
    or disappear.  ``test_filesize_baseline_size_does_not_grow`` pins
    both the entry count and a per-file size ceiling
    (``MAX_BASELINE_LINES``), so regeneration alone can never
    legitimize growth — raising a recorded size, or recording a new
    module at all, is a deliberate edit to the test pin, reviewed as
    policy (the analogue of the facade ratchet's per-rule
    ``MAX_BASELINE_PAIRS``).  A shrink that stays over the limit
    passes ``--check`` (the recorded ceiling still holds) and is
    recorded by regenerating; lowering the ceiling pin to the new
    honest value in the same change keeps the allowance tight.

Usage:
    python filesize_lint.py --report            # list current violations
    python filesize_lint.py --check             # ratchet check (exit 1 on growth/staleness)
    python filesize_lint.py --write-baseline    # re-baseline (review the diff!)

Measure: total physical lines (``splitlines()`` length), counting
comments and blanks.  That is deliberately the simplest honest
measure: it cannot be gamed by moving code into comments, it needs no
parser, and it matches what ``wc -l`` and the examples behind the
500-line convention cite.  A comment-stripped measure would invite
padding and would still not judge cohesion — size is a tripwire for
the split conversation, not a verdict on it.

Scope: ``*.py`` files under ``amussis/``, excluding any path with a
``tests``, ``data`` or ``__pycache__`` component (the same exclusion
the facade and umbrella lints use, so colocated language tests under
``languages/<lang>/tests/`` are out of scope exactly like
``amussis/tests/``).  Read-only apart from ``--write-baseline``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from repo_root import repo_root
from source_scan import iter_source_files as _scan_source_files

REPO = repo_root(__file__)
PKG = REPO / "amussis"
BASELINE = Path(__file__).with_name("filesize_baseline.json")
EXCLUDE_DIRS = {"tests", "data", "__pycache__"}

# The documented module-size convention.  Pinned by
# ``test_filesize_limit_matches_the_convention`` in
# ``test_filesize_ratchet.py``; changing it means updating
# ``docs/development/ARCHITECTURE.md`` §4 in the same change.
MAX_LINES = 500


def iter_source_files(root: Path = PKG) -> list[Path]:
    return _scan_source_files(
        root,
        exclude_dirs=frozenset(EXCLUDE_DIRS),
        tool_name="filesize_lint",
        empty_refusal="refusing an empty ratchet scan",
    )


def line_count(path: Path) -> int:
    """Physical line count: ``splitlines()`` over the decoded text.

    ``errors="replace"`` keeps an undecodable byte from crashing the
    scan — the line structure survives replacement characters, and a
    file that cannot be decoded cleanly is already somebody's problem
    to see in the report rather than a reason to abort the census.
    """
    return len(path.read_text(encoding="utf-8", errors="replace").splitlines())


def repo_relative(path: Path) -> str:
    """Repo-relative POSIX path — the baseline key form.

    POSIX form on every platform so the baseline does not churn when
    the same tree is checked out on Windows.
    """
    return path.relative_to(REPO).as_posix()


def collect(root: Path = PKG) -> dict[str, int]:
    """Every over-limit production module as ``{repo-relative path: lines}``."""
    out: dict[str, int] = {}
    for path in iter_source_files(root):
        lines = line_count(path)
        if lines > MAX_LINES:
            out[repo_relative(path)] = lines
    return out


def load_baseline() -> dict[str, int]:
    if not BASELINE.exists():
        return {}
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    return {str(path): int(lines) for path, lines in data.items()}


def verdict(
    current: dict[str, int],
    baseline: dict[str, int],
    max_lines: int = MAX_LINES,
) -> list[str]:
    """Sorted failure lines; empty means the ratchet holds.

    Factored out of ``main`` so the test suite can probe the growth
    and staleness arms directly on synthetic censuses — the same
    self-probe shape as ``state_umbrella_lint.verdict``.
    """
    failures: list[str] = []
    for path in sorted(set(current) | set(baseline)):
        now = current.get(path)
        pinned = baseline.get(path)
        if pinned is None:
            # ``now`` cannot be None here: the path came from ``current``.
            failures.append(
                f"NEW oversized module {path} ({now} lines > {max_lines}); "
                "split it (facade keeps the public names, siblings stay "
                f"<= {max_lines}) instead of baselining it"
            )
        elif now is None:
            failures.append(
                f"stale baseline entry {path} (was {pinned} lines): the file "
                "left the oversized set; regenerate the baseline "
                "(filesize_lint.py --write-baseline)"
            )
        elif now > pinned:
            failures.append(
                f"{path} grew {pinned} -> {now} lines; a grandfathered "
                "module may only shrink (regenerate the baseline only "
                "after shrinking it back)"
            )
    return failures


def _emit_baseline_write(current: dict[str, int]) -> int:
    BASELINE.write_text(
        json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {BASELINE}")
    print(f"  {len(current)} oversized module(s) over {MAX_LINES} lines")
    for path, lines in sorted(current.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {lines:5d}  {path}")
    return 0


def _emit_report(current: dict[str, int]) -> int:
    total = sum(current.values())
    print(f"TOTAL {len(current)} oversized module(s) / {total} lines over the {MAX_LINES}-line limit")
    for path, lines in sorted(current.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {lines:5d}  {path}")
    return 0


def _shrunk_paths(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    return [
        path
        for path in sorted(set(current) & set(baseline))
        if current[path] < baseline[path]
    ]


def _emit_shrunk(
    shrunk: list[str],
    current: dict[str, int],
    baseline: dict[str, int],
) -> None:
    if not shrunk:
        return
    print(
        f"  ratchet may tighten by {len(shrunk)} "
        f"(regenerate the baseline):"
    )
    for path in shrunk[:10]:
        print(f"    - {path} {baseline[path]} -> {current[path]}")


def _emit_failures(failures: list[str]) -> bool:
    if not failures:
        return False
    print(f"\nFAIL ({len(failures)}):")
    for line in failures:
        print(f"  {line}")
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write-baseline", action="store_true")
    args = ap.parse_args(argv)

    current = collect()

    if args.write_baseline:
        return _emit_baseline_write(current)

    if args.report or not args.check:
        return _emit_report(current)

    baseline = load_baseline()
    failures = verdict(current, baseline)
    shrunk = _shrunk_paths(current, baseline)
    print(
        f"current={len(current)} oversized module(s), "
        f"baseline={len(baseline)} grandfathered"
    )
    _emit_shrunk(shrunk, current, baseline)
    if _emit_failures(failures):
        return 1
    print("\nOK: no new or grown oversized modules, no stale baseline entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
