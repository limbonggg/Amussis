"""Direct contract tests for plan command and compatibility-surface boundaries."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

from amussis.tests._import_edges import imports_from_module, offending_files


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def test_app_command_modules_avoid_engine_plan_compat_facade() -> None:
    root = _repo_root()
    app_cmd_dir = root / "app" / "commands"
    offenders: list[str] = []
    for path in app_cmd_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        rel = str(path.relative_to(root))
        has_compat_import = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if (node.module or "") == "amussis.engine.plan":
                    has_compat_import = True
                    break
                if (node.module or "") == "amussis.engine" and any(
                    alias.name == "plan" for alias in node.names
                ):
                    has_compat_import = True
                    break
            elif isinstance(node, ast.Import):
                if any(alias.name == "amussis.engine.plan" for alias in node.names):
                    has_compat_import = True
                    break
        if has_compat_import:
            offenders.append(rel)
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


def test_plan_command_modules_avoid_legacy_plan_queue_facade() -> None:
    root = _repo_root()
    plan_cmd_dir = root / "app" / "commands" / "plan"
    offenders: list[str] = []
    for path in plan_cmd_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        rel = str(path.relative_to(root))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "amussis.engine.plan_queue":
                    offenders.append(rel)
                    break
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name
                    if mod == "amussis.engine.plan_queue":
                        offenders.append(rel)
                        break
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
        "amussis.app.commands.plan.triage.command": "cmd_plan_triage",
    }
    for target, symbol in expected.items():
        assert symbol in imports_from_module(module, target), target

    # The override package is a grouped import; assert it is used, not just
    # present in the text.
    assert "cmd_plan_resolve" in imports_from_module(
        module, "amussis.app.commands.plan.override"
    )


def test_development_philosophy_documents_passthrough_shim_exception() -> None:
    root = _repo_root()
    text = (root.parent / "dev" / "DEVELOPMENT_PHILOSOPHY.md").read_text(
        encoding="utf-8"
    )
    assert "Functionality compatibility shims are disallowed by default" in text
    assert "temporary passthrough-only compatibility facades" in text
    assert "owner + removal issue/date" in text
