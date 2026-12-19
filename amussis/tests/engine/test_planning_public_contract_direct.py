"""Direct coverage for planning package public-contract documentation."""

from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys


def _imported_names(source: str, module: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == module:
            names.update(alias.name for alias in node.names)
    return names


def test_runtime_modules_use_canonical_state_and_plan_surfaces() -> None:
    package_root = Path(__file__).resolve().parents[2]
    checks = {
        "cli.py": (
            ["from amussis.state_io import"],
            ["from amussis.state import"],
        ),
        "app/commands/review/preflight.py": (
            ["from amussis.state_io import StateModel, save_state"],
            ["from amussis.state import"],
        ),
        "app/commands/plan/override/io.py": (
            ["from amussis.state_io import StateModel, get_state_file"],
            ["from amussis.state import"],
        ),
        "app/commands/helpers/queue_progress.py": (
            [
                "from amussis.engine.plan_state import load_plan",
                "from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot",
            ],
            [
                "from amussis.engine import plan",
                "from amussis import state as state_mod",
            ],
        ),
        "engine/_work_queue/core.py": (
            ["from amussis.engine.contracts.state_types import StateModel"],
            ["from amussis.state import"],
        ),
    }

    cli_source = (package_root / "cli.py").read_text(encoding="utf-8")
    assert {
        "get_state_dir",
        "load_state",
        "resolve_state_path",
        "state_dir_anchor",
    } <= _imported_names(cli_source, "amussis.state_io")

    for rel, (required, forbidden) in checks.items():
        source = (package_root / rel).read_text(encoding="utf-8")
        for token in required:
            assert token in source, f"missing canonical import {token!r} in {rel}"
        for token in forbidden:
            assert token not in source, f"legacy import {token!r} still present in {rel}"


def _private_plan_import_offenders(package_rel: str) -> list[str]:
    package_root = Path(__file__).resolve().parents[2]
    search_root = package_root / package_rel
    if not search_root.exists():
        return []
    offenders: list[str] = []
    for module_path in search_root.rglob("*.py"):
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        has_private_import = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.startswith("amussis.engine._plan"):
                    has_private_import = True
                    break
            elif isinstance(node, ast.Import):
                if any(
                    alias.name.startswith("amussis.engine._plan")
                    for alias in node.names
                ):
                    has_private_import = True
                    break
        if has_private_import:
            offenders.append(str(module_path.relative_to(package_root)))
    return offenders


def test_planning_avoids_private_plan_imports() -> None:
    """Planning package must not import from _plan directly."""
    offenders = _private_plan_import_offenders("engine/planning")
    assert offenders == []


def test_plan_state_cluster_membership_public_import() -> None:
    """The public facade re-export must import without a private-package cycle."""
    import os as _os

    from amussis.tests._hermetic_state import child_sandbox_env

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from amussis.engine.plan_state import cluster_issue_ids; "
                "assert cluster_issue_ids({'issue_ids': [' a ', 'a', 'b']}) "
                "== ['a', 'b']"
            ),
        ],
        env={**_os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.returncode == 0
    assert completed.stdout == ""

def _legacy_state_importers(root: Path) -> list[str]:
    """Runtime modules importing ``amussis.state``, by either import form."""
    offenders: list[str] = []
    for module_path in sorted(root.rglob("*.py")):
        if "tests" in module_path.parts:
            continue
        tree = ast.parse(module_path.read_text(encoding="utf-8"))
        uses_legacy = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "amussis.state":
                    uses_legacy = True
                    break
                if mod == "amussis" and any(
                    alias.name == "state" for alias in node.names
                ):
                    uses_legacy = True
                    break
            elif isinstance(node, ast.Import) and any(
                alias.name == "amussis.state" for alias in node.names
            ):
                uses_legacy = True
                break
        if uses_legacy:
            offenders.append(str(module_path.relative_to(root)))
    return offenders


def test_legacy_state_umbrella_importer_count_is_ratcheted() -> None:
    """``amussis.state`` is a frozen legacy surface; the migration may only shrink.

    Twenty-one runtime modules still import the legacy umbrella.  New code must
    use the canonical facades (``state_io`` / ``state_scoring`` /
    ``state_score_snapshot`` / ``state_ops``); pinning the count keeps the
    legacy door visible and monotone shrinking instead of silently re-growing.
    """
    package_root = Path(__file__).resolve().parents[2]
    offenders = _legacy_state_importers(package_root)

    assert len(offenders) <= 21, (
        f"{len(offenders)} runtime modules import the legacy amussis.state"
        " umbrella; budget is 21 and may only shrink:\n" + "\n".join(offenders)
    )


def test_legacy_state_pin_counts_both_import_forms(tmp_path) -> None:
    """Both idioms count; a ``state_ops`` import must not be mistaken for one."""
    (tmp_path / "a_plain.py").write_text(
        "import amussis.state as m\n", encoding="utf-8"
    )
    (tmp_path / "b_from.py").write_text(
        "from amussis import state as m\n", encoding="utf-8"
    )
    (tmp_path / "c_compat.py").write_text(
        "import amussis.state_ops as m\n", encoding="utf-8"
    )

    assert _legacy_state_importers(tmp_path) == ["a_plain.py", "b_from.py"]
