"""Architecture guardrails for detector/language boundaries."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from amussis.tests._import_edges import absolute_imports, offending_files

# parents[4] is the repository root: tests/detectors/coupling -> tests -> amussis -> repo.
# (parents[2] used to land on ``amussis/tests``, which silently made the two
# detector tests below scan a nonexistent directory and pass vacuously.)
_REPO_ROOT = Path(__file__).resolve().parents[4]
_DETECTORS_DIR = _REPO_ROOT / "amussis" / "engine" / "detectors"
_ENGINE_DIR = _REPO_ROOT / "amussis" / "engine"
_APP_DIR = _REPO_ROOT / "amussis" / "app"
_REVIEW_BATCH_DIR = _REPO_ROOT / "amussis" / "intelligence" / "review" / "batch"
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


def test_detectors_do_not_import_language_modules() -> None:
    offenders: list[str] = []

    for file_path in _detector_files():
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    name = alias.name
                    if name == "amussis.languages" or name.startswith("amussis.languages."):
                        offenders.append(f"{file_path}:{node.lineno} imports {name}")
                continue

            if not isinstance(node, ast.ImportFrom):
                continue

            module = node.module or ""
            level = node.level or 0
            if module == "amussis.languages" or module.startswith("amussis.languages."):
                offenders.append(f"{file_path}:{node.lineno} imports from {module}")
                continue

            relative_module = "." * level + module
            if relative_module.startswith("..lang") or relative_module.startswith(
                ".lang"
            ):
                offenders.append(
                    f"{file_path}:{node.lineno} imports from relative module {relative_module}"
                )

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


def test_review_batch_intelligence_does_not_import_app() -> None:
    """The review batch core is domain logic and must never reach into ``app``.

    These modules moved down from ``app.commands.review.batch``; the boundary
    is one-way, so a re-export shim in ``app`` is never the fix for an import
    error here.
    """
    assert _REVIEW_BATCH_DIR.is_dir(), f"missing {_REVIEW_BATCH_DIR}"
    assert any(_REVIEW_BATCH_DIR.glob("*.py")), (
        f"guard vacuous: no Python files under {_REVIEW_BATCH_DIR}"
    )
    assert (
        offending_files(
            _REVIEW_BATCH_DIR,
            "amussis.app",
            package="amussis.intelligence.review.batch",
        )
        == {}
    )


def test_review_batch_has_no_dynamic_app_import_strings() -> None:
    """Tripwire for dynamic ``app`` imports that the AST pin cannot see.

    ``offending_files`` only inspects ``ast.Import``/``ast.ImportFrom``; a
    ``amussis.app`` string inside ``importlib.import_module``,
    ``sys.modules[...]``, ``__import__``, or a ``mock.patch`` target slips past
    it (precedent for the dynamic form exists in
    ``app/commands/helpers/dynamic_loaders.py`` and ``engine/hook_registry.py``).
    Honest limits: f-strings and ``"amussis." + "app"`` concatenation evade
    this too — it matches the strength of the ``.lang.`` scan above, not a
    proof. Docstrings are also Constants, so a ``amussis.app`` mention in a
    moved module's docs trips the guard — acceptable, since nothing here
    should reference the forbidden target anyway.
    """
    assert _REVIEW_BATCH_DIR.is_dir(), f"missing {_REVIEW_BATCH_DIR}"
    assert any(_REVIEW_BATCH_DIR.glob("*.py")), (
        f"guard vacuous: no Python files under {_REVIEW_BATCH_DIR}"
    )
    offenders: list[str] = []
    for file_path in sorted(_REVIEW_BATCH_DIR.rglob("*.py")):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if _APP_IMPORT_PATTERN.search(node.value):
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


def test_app_does_not_import_cluster_ids_from_review_coverage() -> None:
    assert _APP_DIR.is_dir(), f"missing {_APP_DIR}"
    offenders: list[str] = []
    for file_path in sorted(_APP_DIR.rglob("*.py")):
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "amussis.engine._plan.triage.review_coverage"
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


def _assert_enrich_validation_domain_is_pure(module_dir: Path) -> None:
    module_paths = [module_dir / name for name in _ENRICH_VALIDATION_MODULES]
    missing = [str(path) for path in module_paths if not path.is_file()]
    assert not missing, f"missing enrich validation modules: {missing}"

    offenders: list[str] = []
    for module_path in module_paths:
        package_parts = module_path.relative_to(_REPO_ROOT).with_suffix("").parent.parts
        imports = absolute_imports(module_path, package=".".join(package_parts))
        for imported in sorted(imports):
            if imported == "amussis.app" or imported.startswith("amussis.app."):
                offenders.append(f"{module_path}:{module_path.name} imports {imported}")
            if imported == "colorize" or imported.endswith(".colorize"):
                offenders.append(f"{module_path}:{module_path.name} imports {imported}")
            if ".dashboard" in imported or ".rendering" in imported:
                offenders.append(f"{module_path}:{module_path.name} imports {imported}")

        tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in {"print", "colorize"}:
                offenders.append(f"{module_path}:{node.lineno} references {node.id}")
            if isinstance(node, ast.Attribute) and node.attr in {"print", "colorize"}:
                offenders.append(f"{module_path}:{node.lineno} references {node.attr}")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _APP_IMPORT_PATTERN.search(node.value)
            ):
                offenders.append(
                    f"{module_path}:{node.lineno} contains string {node.value!r}"
                )
    assert not offenders, "\n".join(offenders)


def test_enrich_validation_domain_is_pure() -> None:
    """Moved enrich checks evaluate readiness without app or terminal dependencies."""
    _assert_enrich_validation_domain_is_pure(_ENGINE_VALIDATION_DIR)
