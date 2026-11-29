"""Import boundary and layering regression tests."""

from __future__ import annotations

import ast
from pathlib import Path

# parents[4]: tests/lang/common -> tests/lang -> tests -> amussis -> repo.
# Resolving from the test file keeps the scan independent of the cwd pytest
# was started from; a relative Path was resolved against the cwd and silently
# scanned nothing.
_REPO_ROOT = Path(__file__).resolve().parents[4]


def _module_name_from_import(node: ast.AST) -> str:
    if isinstance(node, ast.Import):
        if not node.names:
            return ""
        return node.names[0].name
    if isinstance(node, ast.ImportFrom):
        return node.module or ""
    return ""


def test_detectors_layer_does_not_import_lang_layer():
    detector_dir = _REPO_ROOT / "amussis" / "engine" / "detectors"
    assert detector_dir.is_dir(), f"missing {detector_dir}"
    detector_files = [
        path
        for path in sorted(detector_dir.rglob("*.py"))
        if path.name != "__init__.py"
    ]
    assert detector_files, f"guard vacuous: no Python files under {detector_dir}"
    offenders: list[tuple[str, str]] = []

    for py_file in detector_files:
        tree = ast.parse(py_file.read_text(), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Import | ast.ImportFrom):
                continue
            module_name = _module_name_from_import(node)
            if module_name.startswith("amussis.languages"):
                offenders.append((str(py_file), module_name))

    assert offenders == [], f"detectors imported lang modules: {offenders}"


def test_review_cmd_uses_split_modules():
    entrypoint_src = (
        _REPO_ROOT / "amussis" / "app" / "commands" / "review" / "cmd.py"
    ).read_text()
    assert "from .batch.orchestrator import" in entrypoint_src
    assert "do_run_batches" in entrypoint_src
    assert "do_import_run" in entrypoint_src
    assert "from .importing.cmd import do_import" in entrypoint_src
    assert "from .prepare import do_prepare" in entrypoint_src
    # registry imports packaged command handlers from package-root entrypoints.
    registry_src = (
        _REPO_ROOT / "amussis" / "app" / "commands" / "registry.py"
    ).read_text()
    assert "from amussis.app.commands.review import cmd_review" in registry_src


def test_scan_reporting_aggregator_uses_split_modules():
    src = (
        _REPO_ROOT
        / "amussis"
        / "app"
        / "commands"
        / "scan"
        / "reporting"
        / "dimensions.py"
    ).read_text()
    assert "from . import presentation as presentation_mod" in src
    assert "from amussis.app.commands.scan.reporting.subjective import" in src


def test_scan_subjective_paths_aggregator_removed():
    assert not (
        _REPO_ROOT
        / "amussis"
        / "app"
        / "commands"
        / "scan"
        / "scan_reporting_subjective_paths.py"
    ).exists()


def test_cli_parser_uses_group_module():
    src = (_REPO_ROOT / "amussis" / "app" / "cli_support" / "parser.py").read_text()
    assert "parser_groups import" in src
