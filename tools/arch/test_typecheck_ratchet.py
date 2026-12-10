"""Typecheck ratchet for the ``[tool.mypy].files`` allowlist.

The allowlist is a ratchet, not a wish list:

* every entry must exist and the files it covers may only grow
  (``ALLOWLISTED_FILE_FLOOR`` rises as packages onboard),
* the allowlist itself must stay clean (plain ``python -m mypy`` exits 0),
* every package not yet allowlisted carries a measured error budget that may
  only fall; a budget of 0 is allowed only after the package is onboarded.

The per-wave protocol is documented in ``dev/typecheck-ratchet.md``.

Run directly:

    python -m pytest tools/arch/test_typecheck_ratchet.py -q
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from repo_root import repo_root  # noqa: E402

REPO_ROOT = repo_root(__file__)
PYPROJECT = REPO_ROOT / "pyproject.toml"

# Shrink-only: the coverage floor follows the expanded allowlist. Each wave
# raises this to the union after its directories are clean.
ALLOWLISTED_FILE_FLOOR = 608

# Measured isolated error counts for packages that are not yet in the mypy
# allowlist.  Budgets never rise; a wave fixes its package and sets the entry
# to 0, then adds the directory to [tool.mypy].files.
WAVE_BUDGETS: dict[str, int] = {
    "amussis/base": 0,
    "amussis/engine/planning": 0,
    "amussis/app/commands/review": 0,
    "amussis/app/commands/helpers": 0,
    "amussis/engine/_scoring": 0,
    "amussis/engine/detectors": 0,
    "amussis/engine/_state": 0,
    "amussis/app/commands/plan": 0,
    "amussis/engine/_plan": 0,
    "amussis/intelligence": 0,
    "amussis/languages/_framework": 0,
}



def _mypy_files() -> list[str]:
    """Return the explicit ``[tool.mypy].files`` allowlist."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    files = data["tool"]["mypy"]["files"]
    assert isinstance(files, list), "[tool.mypy].files must be a list"
    assert all(isinstance(entry, str) for entry in files), (
        "[tool.mypy].files must contain only strings"
    )
    return files


def _normalise_entry(entry: str) -> Path:
    """Normalise a trailing slash; allowlist paths are repository-relative."""
    return Path(entry.rstrip("/"))


def _is_directory_entry(entry: str) -> bool:
    return entry.endswith("/") or (REPO_ROOT / entry).is_dir()


def _expanded_allowlist(entries: Sequence[str]) -> set[Path]:
    """Expand directory entries with ``rglob("*.py")``; union explicit files."""
    covered: set[Path] = set()
    for entry in entries:
        path = REPO_ROOT / entry
        if path.is_dir():
            covered.update(
                found.relative_to(REPO_ROOT) for found in path.rglob("*.py")
            )
        else:
            covered.add(_normalise_entry(entry))
    return covered


def _nested_entries(entries: Sequence[str]) -> list[tuple[str, str]]:
    """Return ``(outer, inner)`` pairs where one entry is nested under another.

    Keeping an explicit file beside the directory that covers it makes mypy
    exit 2 with ``Duplicate module named ...`` before it reports errors, so a
    wave must consolidate entries rather than append beside them.
    """
    normalised = {entry: _normalise_entry(entry) for entry in entries}
    nested: list[tuple[str, str]] = []
    for outer, outer_path in normalised.items():
        for inner, inner_path in normalised.items():
            if outer == inner or outer_path == inner_path:
                continue
            if inner_path.is_relative_to(outer_path):
                nested.append((outer, inner))
    return nested


def _run_mypy(*args: str) -> subprocess.CompletedProcess[str]:
    """Run mypy from the repository root with captured output and no summary.

    The allowlist is a Linux contract: the platform is pinned so the
    ratchet evaluates the same types on every host (a Windows runner would
    otherwise flag POSIX-only ``os`` members and platform branches as errors
    the Linux allowlist never contained).
    """
    return subprocess.run(
        [sys.executable, "-m", "mypy", "--platform", "linux", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _errors(output: str) -> list[str]:
    return [line for line in output.splitlines() if " error: " in line]


def _package_errors(package: str, output: str) -> list[str]:
    """Count only errors attributed to ``package`` (relative mypy paths)."""
    prefix = f"{package}/"
    return [
        line
        for line in output.splitlines()
        if line.startswith(prefix) and " error: " in line
    ]


def _package_is_allowlisted(package: str, entries: Sequence[str]) -> bool:
    """True when a directory entry covers the whole package."""
    package_path = package.rstrip("/")
    for entry in entries:
        if not _is_directory_entry(entry):
            continue
        entry_path = entry.rstrip("/")
        if package_path == entry_path or package_path.startswith(entry_path + "/"):
            return True
    return False


def test_allowlist_entries_exist_and_coverage_does_not_shrink() -> None:
    """Every entry exists, is non-overlapping, and covers at least 42 files.

    The entry count is deliberately not pinned: waves replace explicit files
    with the directory that covers them (18 -> 15 -> 14 -> 16 -> 17).
    """
    entries = _mypy_files()

    missing = [entry for entry in entries if not (REPO_ROOT / entry).exists()]
    assert not missing, "allowlist entries do not exist:\n" + "\n".join(missing)

    nested = _nested_entries(entries)
    assert not nested, (
        "allowlist entries are nested; mypy exits 2 with 'Duplicate module "
        "named ...'.  Consolidate each covered file into its directory:\n"
        + "\n".join(f"  {outer} covers {inner}" for outer, inner in nested)
    )

    covered = _expanded_allowlist(entries)
    assert len(covered) >= ALLOWLISTED_FILE_FLOOR, (
        f"allowlist covers {len(covered)} file(s), floor is "
        f"{ALLOWLISTED_FILE_FLOOR}.  Add clean package directories and raise "
        "ALLOWLISTED_FILE_FLOOR to the new expanded union."
    )


def test_allowlist_is_clean() -> None:
    """Plain ``python -m mypy`` over the allowlist must exit 0 with no errors."""
    proc = _run_mypy("--no-error-summary", "--no-pretty")
    output = proc.stdout + proc.stderr
    errors = _errors(output)
    assert proc.returncode == 0, (
        f"mypy over the allowlist exited {proc.returncode}; first 20 errors:\n"
        + "\n".join(errors[:20] if errors else output.splitlines()[:20])
    )
    assert not errors, (
        f"mypy over the allowlist reported {len(errors)} error(s); first 20:\n"
        + "\n".join(errors[:20])
    )


def test_unlisted_wave_budgets_do_not_grow() -> None:
    """Each not-yet-allowlisted package stays at or below its error budget.

    A budget of 0 means the package was onboarded to ``[tool.mypy].files``;
    retiring a budget without onboarding is the failure this couples together.
    """
    entries = _mypy_files()
    failures: list[str] = []

    for package, budget in WAVE_BUDGETS.items():
        proc = _run_mypy(
            package,
            "--follow-imports=skip",
            "--no-error-summary",
            "--no-pretty",
        )
        output = proc.stdout + proc.stderr
        errors = _package_errors(package, output)

        if len(errors) > budget:
            failures.append(
                f"{package}: {len(errors)} errors > budget {budget}\n"
                + "\n".join(f"  {line}" for line in errors[:5])
            )
        if budget == 0 and not _package_is_allowlisted(package, entries):
            failures.append(
                f"{package}: budget is 0 but the package is not in "
                "[tool.mypy].files"
            )
        if proc.returncode not in (0, 1):
            failures.append(
                f"{package}: mypy exited {proc.returncode}\n"
                + "\n".join(f"  {line}" for line in output.splitlines()[:10])
            )

    assert not failures, "wave budgets grew:\n" + "\n".join(failures)
