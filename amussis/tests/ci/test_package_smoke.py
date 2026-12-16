"""Focused tests for the stdlib packaging smoke script and its assertions."""

from __future__ import annotations

import ast
import importlib.metadata
import importlib.util
import io
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / ".github" / "scripts" / "package_smoke.py"

SYNTHETIC_VERSION = "9.9.9"
SYNTHETIC_METADATA = (
    "Metadata-Version: 2.3\n"
    "Name: amussis\n"
    f"Version: {SYNTHETIC_VERSION}\n"
    "Provides-Extra: treesitter\n"
)


@pytest.fixture(scope="module")
def smoke():
    spec = importlib.util.spec_from_file_location("ci_package_smoke", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write(path: Path, data: bytes | str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)


def _create_synthetic_source(source_root: Path) -> None:
    _write(
        source_root / "pyproject.toml",
        "[project]\n"
        'name = "amussis"\n'
        f'version = "{SYNTHETIC_VERSION}"\n'
        "\n"
        "[project.optional-dependencies]\n"
        'treesitter = ["tree-sitter>=0.25,<0.28"]\n'
        "\n"
        "[project.scripts]\n"
        'amussis = "amussis.cli:main"\n'
        "\n"
        "[tool.setuptools.package-data]\n"
        '"amussis.app.output" = ["_viz.html"]\n'
        '"amussis.data.global" = ["*.md"]\n',
    )
    _write(source_root / "README.md", "# Amussis synthetic\n")
    _write(source_root / "LICENSE", "MIT\n")
    _write(source_root / "docs" / "guide.md", "# Guide\n")
    _write(source_root / "amussis" / "__init__.py", 'VALUE = "installed"\n')
    _write(source_root / "amussis" / "cli.py", "def main():\n    return 0\n")
    _write(
        source_root / "amussis" / "app" / "output" / "_viz.html",
        "<html>template</html>\n",
    )
    _write(source_root / "amussis" / "data" / "global" / "guide.md", "# Guide\n")


def _synthetic_files(source_root: Path) -> dict[str, bytes]:
    return {
        "amussis/__init__.py": (
            source_root / "amussis" / "__init__.py"
        ).read_bytes(),
        "amussis/cli.py": (source_root / "amussis" / "cli.py").read_bytes(),
        "amussis/app/output/_viz.html": (
            source_root / "amussis" / "app" / "output" / "_viz.html"
        ).read_bytes(),
        "amussis/data/global/guide.md": (
            source_root / "amussis" / "data" / "global" / "guide.md"
        ).read_bytes(),
    }


def _write_wheel(
    wheel_path: Path,
    source_root: Path,
    *,
    omit: tuple[str, ...] = (),
    replacements: dict[str, bytes] | None = None,
    metadata: str = SYNTHETIC_METADATA,
) -> None:
    members = dict(_synthetic_files(source_root))
    members["amussis-9.9.9.dist-info/METADATA"] = metadata.encode("utf-8")
    members["amussis-9.9.9.dist-info/entry_points.txt"] = (
        b"[console_scripts]\namussis = amussis.cli:main\n"
    )
    if replacements:
        members.update(replacements)
    with zipfile.ZipFile(wheel_path, "w") as archive:
        for name, data in members.items():
            if name in omit:
                continue
            archive.writestr(name, data)


def _write_sdist(
    sdist_path: Path,
    source_root: Path,
    *,
    omit: tuple[str, ...] = (),
    replacements: dict[str, bytes] | None = None,
    metadata: str = SYNTHETIC_METADATA,
) -> None:
    members = {
        "pyproject.toml": (source_root / "pyproject.toml").read_bytes(),
        "README.md": (source_root / "README.md").read_bytes(),
        "LICENSE": (source_root / "LICENSE").read_bytes(),
        "PKG-INFO": metadata.encode("utf-8"),
        **_synthetic_files(source_root),
    }
    if replacements:
        members.update(replacements)
    prefix = f"amussis-{SYNTHETIC_VERSION}/"
    with tarfile.open(sdist_path, "w:gz") as archive:
        for name, data in members.items():
            if name in omit:
                continue
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


@pytest.fixture()
def synthetic_dist(smoke, tmp_path: Path) -> SimpleNamespace:
    source_root = tmp_path / "source"
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    _create_synthetic_source(source_root)
    wheel = dist_dir / "amussis-9.9.9-py3-none-any.whl"
    sdist = dist_dir / "amussis-9.9.9.tar.gz"
    _write_wheel(wheel, source_root)
    _write_sdist(sdist, source_root)
    expectations = smoke.load_project_expectations(source_root)
    return SimpleNamespace(
        source_root=source_root,
        dist_dir=dist_dir,
        wheel=wheel,
        sdist=sdist,
        expectations=expectations,
    )


def test_script_imports_only_the_standard_library() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and node.level == 0
        ):
            modules.add(node.module.split(".")[0])
    third_party = sorted(modules - set(sys.stdlib_module_names))
    assert third_party == [], f"package_smoke.py imports non-stdlib modules: {third_party}"


def test_normalize_and_requirement_parsing(smoke) -> None:
    assert smoke.normalize_extra("CSharp_XML") == "csharp-xml"
    assert smoke.normalize_distribution_name("Tree_Sitter.Language-Pack") == (
        "tree-sitter-language-pack"
    )
    assert smoke.requirement_distribution_name("tree-sitter-language-pack>=1.29,<2.0") == (
        "tree-sitter-language-pack"
    )
    assert smoke.requirement_distribution_name("Pillow>=9.0.0") == "pillow"
    assert smoke.requirement_distribution_name("PyYAML>=6.0; python_version >= '3.11'") == (
        "pyyaml"
    )


def test_project_expectations_read_all_extras_and_package_data(smoke) -> None:
    expectations = smoke.load_project_expectations(REPO_ROOT)
    project = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    assert expectations.version == project["version"]
    assert set(expectations.extras) == set(project["optional-dependencies"])
    assert {"treesitter", "csharp-xml", "python-security", "scorecard", "plan-yaml", "full"} <= set(
        expectations.extras
    )
    assert "amussis.data.global" in expectations.package_data
    assert expectations.console_scripts == project["scripts"]


def test_extra_probe_plan_covers_every_declared_extra(smoke) -> None:
    expectations = smoke.load_project_expectations(REPO_ROOT)
    plan = smoke.extra_probe_plan(expectations.extras)
    requested_distributions: list[str] = []
    imported_modules: list[str] = []

    def fake_version(distribution: str) -> str:
        requested_distributions.append(distribution)
        return "1.0.0"

    def fake_import(module: str) -> object:
        imported_modules.append(module)
        return object()

    result = smoke.probe_installed_extras(
        expectations.extras,
        get_version=fake_version,
        import_module=fake_import,
    )
    declared_distributions = {
        smoke.requirement_distribution_name(spec)
        for specs in expectations.extras.values()
        for spec in specs
    }
    assert result is None
    assert set(plan) == set(expectations.extras)
    assert set(requested_distributions) == declared_distributions
    assert {
        "tree_sitter",
        "tree_sitter_language_pack",
        "defusedxml",
        "bandit",
        "PIL",
        "yaml",
    } <= set(imported_modules)


def test_extra_probe_plan_rejects_an_unknown_dependency(smoke) -> None:
    with pytest.raises(smoke.PackageSmokeError, match="unknown-package"):
        smoke.extra_probe_plan({"new-extra": ("unknown-package>=1",)})


def test_probe_installed_extras_reports_missing_dependency(smoke) -> None:
    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    with pytest.raises(smoke.PackageSmokeError, match="not installed"):
        smoke.probe_installed_extras(
            {"csharp-xml": ("defusedxml>=0.7.0",)},
            get_version=missing,
            import_module=lambda _name: object(),
        )


def test_probe_installed_extras_reports_import_failure(smoke) -> None:
    def broken_import(name: str) -> object:
        raise ImportError(f"cannot import {name}")

    with pytest.raises(smoke.PackageSmokeError, match="importable module"):
        smoke.probe_installed_extras(
            {"csharp-xml": ("defusedxml>=0.7.0",)},
            get_version=lambda _name: "0.7.0",
            import_module=broken_import,
        )


def test_validate_extras_metadata_normalizes_and_checks_exact_set(smoke) -> None:
    result = smoke.validate_extras_metadata(
        ["treesitter", "csharp-xml"], ["treesitter", "CSharp_XML"]
    )
    assert result is None
    with pytest.raises(smoke.PackageSmokeError, match="missing Provides-Extra"):
        smoke.validate_extras_metadata(["treesitter", "plan-yaml"], ["treesitter"])
    with pytest.raises(smoke.PackageSmokeError, match="unexpected Provides-Extra"):
        smoke.validate_extras_metadata(["treesitter"], ["treesitter", "extra"])


def test_validate_installed_origin_rejects_source_checkout_and_accepts_venv(
    smoke, tmp_path: Path
) -> None:
    source_root = tmp_path / "repo"
    venv_prefix = source_root / ".pkg-smoke"
    installed_module = (
        venv_prefix
        / "lib"
        / "python3.11"
        / "site-packages"
        / "amussis"
        / "__init__.py"
    )
    origin = smoke.validate_installed_origin(
        installed_module, venv_prefix=venv_prefix, source_root=source_root
    )
    assert origin == installed_module.resolve()

    shadowed = source_root / "amussis" / "__init__.py"
    with pytest.raises(smoke.PackageSmokeError, match="shadowed|source checkout"):
        smoke.validate_installed_origin(
            shadowed, venv_prefix=venv_prefix, source_root=source_root
        )


def test_validate_metadata_origin_rejects_source_checkout(smoke, tmp_path: Path) -> None:
    venv_prefix = tmp_path / "venv"
    metadata_root = venv_prefix / "lib" / "python3.11" / "site-packages"
    origin = smoke.validate_metadata_origin(metadata_root, venv_prefix=venv_prefix)
    assert origin == metadata_root.resolve()
    with pytest.raises(smoke.PackageSmokeError, match="outside the active environment"):
        smoke.validate_metadata_origin(tmp_path / "repo", venv_prefix=venv_prefix)


def test_validate_versions_rejects_wheel_sdist_and_installed_mismatches(smoke) -> None:
    result = smoke.validate_versions(
        "1.2.3",
        {"installed": "1.2.3", "wheel": "1.2.3", "sdist": "1.2.3"},
    )
    assert result is None
    for label in ("installed", "wheel", "sdist"):
        observed = {"installed": "1.2.3", "wheel": "1.2.3", "sdist": "1.2.3"}
        observed[label] = "9.9.9"
        with pytest.raises(smoke.PackageSmokeError, match=f"{label}='9.9.9'"):
            smoke.validate_versions("1.2.3", observed)


def test_enumerate_package_data_matches_patterns_and_rejects_empty_pattern(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    groups = smoke.enumerate_package_data(
        synthetic_dist.expectations, synthetic_dist.source_root
    )
    relative_by_pattern = {
        (group.package, group.pattern): [path.as_posix() for path in group.files]
        for group in groups
    }
    assert relative_by_pattern == {
        ("amussis.app.output", "_viz.html"): ["_viz.html"],
        ("amussis.data.global", "*.md"): ["guide.md"],
    }
    expectations = smoke.ProjectExpectations(
        distribution_name="amussis",
        version=SYNTHETIC_VERSION,
        extras={},
        package_data={"amussis.app.output": ["missing/*.json"]},
        console_scripts={},
    )
    with pytest.raises(smoke.PackageSmokeError, match="matches no source files"):
        smoke.enumerate_package_data(expectations, synthetic_dist.source_root)


def test_find_distribution_artifacts_requires_single_version_matched_pair(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    wheel, sdist = smoke.find_distribution_artifacts(
        synthetic_dist.dist_dir, synthetic_dist.expectations
    )
    assert wheel == synthetic_dist.wheel
    assert sdist == synthetic_dist.sdist
    extra_wheel = synthetic_dist.dist_dir / "amussis-9.9.9-py2.py3-none-any.whl"
    extra_wheel.write_bytes(b"not a real wheel")
    with pytest.raises(smoke.PackageSmokeError, match="exactly one wheel"):
        smoke.find_distribution_artifacts(
            synthetic_dist.dist_dir, synthetic_dist.expectations
        )


def test_artifact_validators_accept_matching_wheel_and_sdist(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    wheel_metadata = smoke.validate_wheel_artifact(
        synthetic_dist.wheel,
        source_root=synthetic_dist.source_root,
        expectations=synthetic_dist.expectations,
    )
    sdist_metadata = smoke.validate_sdist_artifact(
        synthetic_dist.sdist,
        source_root=synthetic_dist.source_root,
        expectations=synthetic_dist.expectations,
    )
    assert wheel_metadata.version == SYNTHETIC_VERSION
    assert sdist_metadata.version == SYNTHETIC_VERSION


def test_wheel_validator_rejects_missing_package_data_and_wrong_version(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    _write_wheel(
        synthetic_dist.wheel,
        synthetic_dist.source_root,
        omit=("amussis/app/output/_viz.html",),
    )
    with pytest.raises(smoke.PackageSmokeError, match="missing package data"):
        smoke.validate_wheel_artifact(
            synthetic_dist.wheel,
            source_root=synthetic_dist.source_root,
            expectations=synthetic_dist.expectations,
        )

    _write_wheel(
        synthetic_dist.wheel,
        synthetic_dist.source_root,
        metadata=SYNTHETIC_METADATA.replace(
            f"Version: {SYNTHETIC_VERSION}", "Version: 9.9.8"
        ),
    )
    with pytest.raises(smoke.PackageSmokeError, match="metadata Version"):
        smoke.validate_wheel_artifact(
            synthetic_dist.wheel,
            source_root=synthetic_dist.source_root,
            expectations=synthetic_dist.expectations,
        )


def test_wheel_validator_rejects_bundled_docs_drift(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    _write_wheel(synthetic_dist.wheel, synthetic_dist.source_root)
    _write(
        synthetic_dist.source_root / "docs" / "guide.md",
        "# Guide changed after build\n",
    )
    with pytest.raises(smoke.PackageSmokeError, match="bundled docs differ"):
        smoke.validate_wheel_artifact(
            synthetic_dist.wheel,
            source_root=synthetic_dist.source_root,
            expectations=synthetic_dist.expectations,
        )


def test_sdist_validator_rejects_wrong_version_and_missing_bundled_docs(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    _write_sdist(
        synthetic_dist.sdist,
        synthetic_dist.source_root,
        metadata=SYNTHETIC_METADATA.replace(
            f"Version: {SYNTHETIC_VERSION}", "Version: 9.9.8"
        ),
    )
    with pytest.raises(smoke.PackageSmokeError, match="metadata Version"):
        smoke.validate_sdist_artifact(
            synthetic_dist.sdist,
            source_root=synthetic_dist.source_root,
            expectations=synthetic_dist.expectations,
        )

    _write_sdist(
        synthetic_dist.sdist,
        synthetic_dist.source_root,
        omit=("amussis/data/global/guide.md",),
    )
    with pytest.raises(smoke.PackageSmokeError, match="missing package data"):
        smoke.validate_sdist_artifact(
            synthetic_dist.sdist,
            source_root=synthetic_dist.source_root,
            expectations=synthetic_dist.expectations,
        )


def _installed_roots(target_root: Path, source_root: Path) -> dict[str, Path]:
    shutil.rmtree(target_root, ignore_errors=True)
    roots = {
        "amussis.app.output": target_root / "amussis" / "app" / "output",
        "amussis.data.global": target_root / "amussis" / "data" / "global",
    }
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    _write(
        roots["amussis.app.output"] / "_viz.html",
        (source_root / "amussis" / "app" / "output" / "_viz.html").read_bytes(),
    )
    _write(
        roots["amussis.data.global"] / "guide.md",
        (source_root / "amussis" / "data" / "global" / "guide.md").read_bytes(),
    )
    return roots


def test_validate_package_data_tree_accepts_and_rejects_installed_data(
    smoke, synthetic_dist: SimpleNamespace, tmp_path: Path
) -> None:
    installed_root = tmp_path / "site-packages"
    roots = _installed_roots(installed_root, synthetic_dist.source_root)
    result = smoke.validate_package_data_tree(
        synthetic_dist.expectations, synthetic_dist.source_root, roots
    )
    assert result is None

    _write(roots["amussis.app.output"] / "_viz.html", "<html>drifted</html>\n")
    with pytest.raises(smoke.PackageSmokeError, match="package data differs"):
        smoke.validate_package_data_tree(
            synthetic_dist.expectations, synthetic_dist.source_root, roots
        )

    roots = _installed_roots(installed_root, synthetic_dist.source_root)
    _write(roots["amussis.data.global"] / "extra.md", "# Extra\n")
    with pytest.raises(smoke.PackageSmokeError, match="unexpected=.*extra.md"):
        smoke.validate_package_data_tree(
            synthetic_dist.expectations, synthetic_dist.source_root, roots
        )

    roots = _installed_roots(installed_root, synthetic_dist.source_root)
    _write(synthetic_dist.source_root / "docs" / "guide.md", "# Changed docs\n")
    with pytest.raises(smoke.PackageSmokeError, match="bundled docs differ from docs"):
        smoke.validate_package_data_tree(
            synthetic_dist.expectations, synthetic_dist.source_root, roots
        )


def test_validate_bundled_docs_requires_exact_set_and_byte_equality(
    smoke, synthetic_dist: SimpleNamespace
) -> None:
    docs = smoke.source_docs(synthetic_dist.source_root)
    good = {"guide.md": (synthetic_dist.source_root / "docs" / "guide.md").read_bytes()}
    assert smoke.validate_bundled_docs(docs, good, source="probe") is None
    with pytest.raises(smoke.PackageSmokeError, match="missing bundled docs"):
        smoke.validate_bundled_docs(docs, {}, source="probe")
    with pytest.raises(smoke.PackageSmokeError, match="unexpected bundled docs"):
        smoke.validate_bundled_docs(
            docs, {**good, "extra.md": b"extra"}, source="probe"
        )
    with pytest.raises(smoke.PackageSmokeError, match="bundled docs differ"):
        smoke.validate_bundled_docs(
            docs, {"guide.md": b"drifted"}, source="probe"
        )


def test_console_script_path_finds_venv_bin_and_rejects_missing(
    smoke, tmp_path: Path
) -> None:
    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    script = bin_dir / "amussis"
    script.write_text("#!/usr/bin/env python\n", encoding="utf-8")
    assert smoke.console_script_path(bin_dir / "python", "amussis") == script
    with pytest.raises(smoke.PackageSmokeError, match="not installed"):
        smoke.console_script_path(bin_dir / "python", "missing-script")


def test_run_console_checks_invokes_version_and_help_without_pythonpath(
    smoke, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "source"))
    script = tmp_path / "venv" / "bin" / "amussis"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env python\n", encoding="utf-8")
    calls: list[tuple[list[str], dict[str, object]]] = []

    def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        if argv[-1] == "--version":
            return subprocess.CompletedProcess(
                argv, 0, stdout=f"amussis {SYNTHETIC_VERSION}\nPython 3.11\n", stderr=""
            )
        return subprocess.CompletedProcess(
            argv, 0, stdout="usage: amussis [-h] ...\n", stderr=""
        )

    result = smoke.run_console_checks(
        script,
        expected_version=SYNTHETIC_VERSION,
        distribution_name="amussis",
        cwd=tmp_path / "venv",
        runner=runner,
    )
    assert result is None
    assert [argv for argv, _ in calls] == [
        [str(script), "--version"],
        [str(script), "--help"],
    ]
    for _argv, kwargs in calls:
        assert kwargs["cwd"] == str(tmp_path / "venv")
        assert isinstance(kwargs["env"], dict)
        assert "PYTHONPATH" not in kwargs["env"]
        assert kwargs["capture_output"] is True
        assert kwargs["text"] is True


def test_run_console_checks_rejects_version_mismatch(smoke, tmp_path: Path) -> None:
    script = tmp_path / "venv" / "bin" / "amussis"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env python\n", encoding="utf-8")

    def runner(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, stdout="amussis 0.0.0\n", stderr="")

    with pytest.raises(smoke.PackageSmokeError, match="expected 'amussis 9.9.9'"):
        smoke.run_console_checks(
            script,
            expected_version=SYNTHETIC_VERSION,
            distribution_name="amussis",
            cwd=tmp_path,
            runner=runner,
        )


def test_main_reports_failure_and_returns_nonzero(
    smoke, tmp_path: Path, monkeypatch, capsys
) -> None:
    def failing_run_checks(source_root: Path, dist_dir: Path) -> None:
        raise smoke.PackageSmokeError("simulated failure")

    monkeypatch.setattr(smoke, "run_checks", failing_run_checks)
    exit_code = smoke.main(
        ["--source-root", str(tmp_path), "--dist-dir", str(tmp_path / "dist")]
    )
    assert exit_code == 1
    assert "package_smoke: simulated failure" in capsys.readouterr().err
