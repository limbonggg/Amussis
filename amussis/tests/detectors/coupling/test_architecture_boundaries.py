"""Architecture guardrails for detector/language boundaries."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from amussis.tests._import_edges import absolute_imports, offending_files

_REPO_ROOT = Path(__file__).resolve().parents[4]
_DETECTORS_DIR = _REPO_ROOT / "amussis" / "engine" / "detectors"
_ENGINE_DIR = _REPO_ROOT / "amussis" / "engine"
_APP_DIR = _REPO_ROOT / "amussis" / "app"
_DOT_LANG_PATTERN = re.compile(r"\.languages?\.")
_APP_IMPORT_PATTERN = re.compile(r"amussis\.app\b")

_ENGINE_VALIDATION_DIR = (
    _REPO_ROOT / "amussis" / "engine" / "_plan" / "triage" / "validation"
)
_ENRICH_VALIDATION_MODULES = ("enrich_checks.py", "enrich_quality.py")


def _detector_files() -> list[Path]:
    assert _DETECTORS_DIR.is_dir(), f"missing {_DETECTORS_DIR}"
    files = sorted(
        p
        for p in _DETECTORS_DIR.rglob("*.py")
        if p.is_file() and p.name != "__init__.py"
    )
    assert files, f"guard vacuous: no Python files under {_DETECTORS_DIR}"
    return files


def _is_language_module(module: str) -> bool:
    return module == "amussis.languages" or module.startswith("amussis.languages.")


def _is_relative_language_module(relative_module: str) -> bool:
    return relative_module.startswith("..lang") or relative_module.startswith(".lang")


def _import_alias_offenders(file_path: Path, node: ast.Import) -> list[str]:
    offenders: list[str] = []
    for alias in node.names:
        if _is_language_module(alias.name):
            offenders.append(f"{file_path}:{node.lineno} imports {alias.name}")
    return offenders


def _import_from_offender(
    file_path: Path, node: ast.ImportFrom
) -> str | None:
    module = node.module or ""
    if _is_language_module(module):
        return f"{file_path}:{node.lineno} imports from {module}"
    relative_module = "." * (node.level or 0) + module
    if _is_relative_language_module(relative_module):
        return (
            f"{file_path}:{node.lineno} imports from relative module {relative_module}"
        )
    return None


def _node_import_offenders(file_path: Path, node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return _import_alias_offenders(file_path, node)
    if isinstance(node, ast.ImportFrom):
        offender = _import_from_offender(file_path, node)
        return [offender] if offender is not None else []
    return []


def _file_import_offenders(file_path: Path) -> list[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    offenders: list[str] = []
    for node in ast.walk(tree):
        offenders.extend(_node_import_offenders(file_path, node))
    return offenders


def test_detectors_do_not_import_language_modules() -> None:
    offenders: list[str] = []
    for file_path in _detector_files():
        offenders.extend(_file_import_offenders(file_path))
    assert not offenders, "\n".join(offenders)


def test_detectors_do_not_use_dynamic_lang_import_strings() -> None:
    offenders: list[str] = []

    for file_path in _detector_files():
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if _DOT_LANG_PATTERN.search(node.value):
                offenders.append(
                    f"{file_path}:{node.lineno} contains string {node.value!r}"
                )

    assert not offenders, "\n".join(offenders)


def test_engine_does_not_import_app() -> None:
    """Engine domain logic must depend inward, never on the app layer."""
    assert _ENGINE_DIR.is_dir(), f"missing {_ENGINE_DIR}"
    assert any(_ENGINE_DIR.rglob("*.py")), (
        f"guard vacuous: no Python files under {_ENGINE_DIR}"
    )
    assert offending_files(_ENGINE_DIR, "amussis.app", package="amussis.engine") == {}


def test_engine_boundary_catches_relative_app_import(tmp_path, monkeypatch) -> None:
    engine_dir = tmp_path / "engine"
    module_dir = engine_dir / "_plan"
    module_dir.mkdir(parents=True)
    (module_dir / "probe.py").write_text("from ...app.commands import x\n")
    monkeypatch.setitem(globals(), "_ENGINE_DIR", engine_dir)

    with pytest.raises(AssertionError):
        test_engine_does_not_import_app()


def test_app_does_not_import_cluster_ids_from_triage_snapshot() -> None:
    assert _APP_DIR.is_dir(), f"missing {_APP_DIR}"
    offenders: list[str] = []
    for file_path in sorted(_APP_DIR.rglob("*.py")):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "amussis.engine._plan.triage.snapshot"
                and any(alias.name == "cluster_issue_ids" for alias in node.names)
            ):
                offenders.append(f"{file_path}:{node.lineno}")
    assert not offenders, "\n".join(offenders)


def test_engine_has_no_dynamic_app_import_strings() -> None:
    """Tripwire for dynamic ``app`` imports that the AST pin cannot see."""
    assert _ENGINE_DIR.is_dir(), f"missing {_ENGINE_DIR}"
    assert any(_ENGINE_DIR.rglob("*.py")), (
        f"guard vacuous: no Python files under {_ENGINE_DIR}"
    )
    offenders: list[str] = []
    for file_path in sorted(_ENGINE_DIR.rglob("*.py")):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if _APP_IMPORT_PATTERN.search(node.value):
                offenders.append(
                    f"{file_path}:{node.lineno} contains string {node.value!r}"
                )
    assert not offenders, "\n".join(offenders)


def _is_app_layer_import(imported: str) -> bool:
    return imported == "amussis.app" or imported.startswith("amussis.app.")


def _is_colorize_import(imported: str) -> bool:
    return imported == "colorize" or imported.endswith(".colorize")


def _is_terminal_ui_import(imported: str) -> bool:
    return ".dashboard" in imported or ".rendering" in imported


def _record_boundary_import_offenders(
    offenders: list[str], module_path: Path, imported: str
) -> None:
    message = f"{module_path}:{module_path.name} imports {imported}"
    if _is_app_layer_import(imported):
        offenders.append(message)
    if _is_colorize_import(imported):
        offenders.append(message)
    if _is_terminal_ui_import(imported):
        offenders.append(message)


def _module_import_offenders(module_path: Path) -> list[str]:
    package_parts = module_path.relative_to(_REPO_ROOT).with_suffix("").parent.parts
    imports = absolute_imports(module_path, package=".".join(package_parts))
    offenders: list[str] = []
    for imported in sorted(imports):
        _record_boundary_import_offenders(offenders, module_path, imported)
    return offenders


def _name_reference_offender(node: ast.AST, module_path: Path) -> str | None:
    if isinstance(node, ast.Name) and node.id in {"print", "colorize"}:
        return f"{module_path}:{node.lineno} references {node.id}"
    return None


def _attribute_reference_offender(node: ast.AST, module_path: Path) -> str | None:
    if isinstance(node, ast.Attribute) and node.attr in {"print", "colorize"}:
        return f"{module_path}:{node.lineno} references {node.attr}"
    return None


def _string_reference_offender(node: ast.AST, module_path: Path) -> str | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _APP_IMPORT_PATTERN.search(node.value)
    ):
        return f"{module_path}:{node.lineno} contains string {node.value!r}"
    return None


def _node_reference_offenders(node: ast.AST, module_path: Path) -> list[str]:
    offenders: list[str] = []
    for offender in (
        _name_reference_offender(node, module_path),
        _attribute_reference_offender(node, module_path),
        _string_reference_offender(node, module_path),
    ):
        if offender is not None:
            offenders.append(offender)
    return offenders


def _module_reference_offenders(module_path: Path) -> list[str]:
    tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    offenders: list[str] = []
    for node in ast.walk(tree):
        offenders.extend(_node_reference_offenders(node, module_path))
    return offenders


def _module_purity_offenders(module_path: Path) -> list[str]:
    offenders = _module_import_offenders(module_path)
    offenders.extend(_module_reference_offenders(module_path))
    return offenders


def _assert_enrich_validation_domain_is_pure(module_dir: Path) -> None:
    module_paths = [module_dir / name for name in _ENRICH_VALIDATION_MODULES]
    missing = [str(path) for path in module_paths if not path.is_file()]
    assert not missing, f"missing enrich validation modules: {missing}"

    offenders: list[str] = []
    for module_path in module_paths:
        offenders.extend(_module_purity_offenders(module_path))
    assert not offenders, "\n".join(offenders)


def test_enrich_validation_domain_is_pure() -> None:
    """Moved enrich checks evaluate readiness without app or terminal dependencies."""
    _assert_enrich_validation_domain_is_pure(_ENGINE_VALIDATION_DIR)
