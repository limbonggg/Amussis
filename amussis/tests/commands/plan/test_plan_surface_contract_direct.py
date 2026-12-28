"""Direct contract tests for plan command and compatibility-surface boundaries."""

from __future__ import annotations

import ast
import importlib
from collections.abc import Callable
from pathlib import Path

from amussis.tests._import_edges import imports_from_module, offending_files


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _import_from_targets_engine_plan(node: ast.ImportFrom) -> bool:
    module = node.module or ""
    if module == "amussis.engine.plan":
        return True
    return module == "amussis.engine" and any(
        alias.name == "plan" for alias in node.names
    )


def _import_has_name(node: ast.Import, module: str) -> bool:
    for alias in node.names:
        if alias.name == module:
            return True
    return False


def _imports_facade(
    tree: ast.AST, module: str, from_predicate: Callable[[ast.ImportFrom], bool]
) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and from_predicate(node):
            return True
        if isinstance(node, ast.Import) and _import_has_name(node, module):
            return True
    return False


def _imports_engine_plan_facade(tree: ast.AST) -> bool:
    return _imports_facade(
        tree, "amussis.engine.plan", _import_from_targets_engine_plan
    )


def test_app_command_modules_avoid_engine_plan_compat_facade() -> None:
    root = _repo_root()
    app_cmd_dir = root / "app" / "commands"
    offenders: list[str] = []
    for path in app_cmd_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        if _imports_engine_plan_facade(tree):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_plan_command_modules_avoid_legacy_plan_api_hub() -> None:
    """No module under `plan/` may import the removed `plan_api` hub.

    Read from the AST: the text form tripped on a docstring that merely named
    the module, and it missed `from . import plan_api` / `import ...plan_api`,
    which are the same violation written differently.
    """
    root = _repo_root()
    hits = offending_files(
        root / "app" / "commands" / "plan",
        "amussis.app.commands.plan.plan_api",
        package="amussis.app.commands.plan",
    )
    assert sorted(str(Path(path).relative_to(root)) for path in hits) == []


def _import_from_targets_plan_queue(node: ast.ImportFrom) -> bool:
    return (node.module or "") == "amussis.engine.plan_queue"


def _imports_plan_queue_facade(tree: ast.AST) -> bool:
    return _imports_facade(
        tree, "amussis.engine.plan_queue", _import_from_targets_plan_queue
    )


def test_plan_command_modules_avoid_legacy_plan_queue_facade() -> None:
    root = _repo_root()
    plan_cmd_dir = root / "app" / "commands" / "plan"
    offenders: list[str] = []
    for path in plan_cmd_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        if _imports_plan_queue_facade(tree):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


def test_plan_cmd_routes_through_capability_packages() -> None:
    """`plan/cmd.py` must delegate to the capability packages, by symbol.

    Read from the AST rather than the file text: the text form passed when the
    import was merely reformatted onto a different line shape, and it did not
    distinguish importing ``cmd_cluster_dispatch`` from importing the module and
    calling something else.
    """
    module = importlib.import_module("amussis.app.commands.plan.cmd")

    expected = {
        "amussis.app.commands.plan.cluster": "cmd_cluster_dispatch",
        "amussis.app.commands.plan.commit_log": "cmd_commit_log_dispatch",
        "amussis.app.commands.plan.triage.cmd": "cmd_plan_triage",
    }
    for target, symbol in expected.items():
        assert symbol in imports_from_module(module, target), target

    assert "cmd_plan_resolve" in imports_from_module(
        module, "amussis.app.commands.plan.override"
    )
