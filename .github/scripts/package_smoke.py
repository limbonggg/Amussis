#!/usr/bin/env python3
"""Verify built distribution artifacts and the installed Amussis package.

``make package-smoke`` runs this script inside the throwaway smoke virtual
environment, after the freshly built wheel has been installed with ``[full]``.
The Makefile invokes it from the venv directory with ``python -P`` and clears
``PYTHONPATH`` so the source checkout cannot shadow the installed package. The
script also refuses to pass if ``amussis`` or its distribution metadata resolve
outside the active environment, and validates the wheel and sdist contents
directly with the standard library.

Beyond artifact and metadata checks, the script scans a throwaway fixture
project with the installed console script and evaluates ``amussis check``
against the scan it persisted, so a wheel that installs but cannot do its job
fails the gate.

Standard library only: the build toolchain is pinned separately, and this
script must run from a clean environment without third-party test helpers.
"""

from __future__ import annotations

import argparse
import configparser
import importlib
import importlib.metadata
import importlib.resources
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from email import message_from_bytes
from pathlib import Path

REQUIRED_CONSOLE_SCRIPT = "amussis"

# Optional-dependency distribution name (PEP 503 normalized) -> import probes.
# Every dependency declared in every extras group must appear here; adding a
# new optional dependency fails the smoke gate until its probe is added.
EXTRA_MODULE_PROBES: dict[str, tuple[str, ...]] = {
    "tree-sitter": ("tree_sitter",),
    "tree-sitter-language-pack": ("tree_sitter_language_pack",),
    "defusedxml": ("defusedxml",),
    "bandit": ("bandit",),
    "pillow": ("PIL",),
    "pyyaml": ("yaml",),
}


class PackageSmokeError(RuntimeError):
    """A packaging smoke check failed."""


@dataclass(frozen=True)
class ProjectExpectations:
    distribution_name: str
    version: str
    extras: dict[str, tuple[str, ...]]
    package_data: dict[str, tuple[str, ...]]
    console_scripts: dict[str, str]


@dataclass(frozen=True)
class PackageDataGroup:
    package: str
    pattern: str
    source_dir: Path
    files: tuple[Path, ...]


@dataclass(frozen=True)
class CoreMetadata:
    name: str
    version: str
    extras: tuple[str, ...]


def normalize_distribution_name(name: str) -> str:
    """Normalize a distribution name per PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_extra(name: str) -> str:
    """Normalize an extra name per PEP 685."""
    return normalize_distribution_name(name)


def requirement_distribution_name(spec: str) -> str:
    """Return the normalized distribution name from a requirement specifier."""
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    if match is None:
        raise PackageSmokeError(f"cannot parse requirement name from {spec!r}")
    return normalize_distribution_name(match.group(1))


def load_project_expectations(source_root: Path) -> ProjectExpectations:
    """Read version, extras, package data and scripts from ``pyproject.toml``."""
    pyproject_path = Path(source_root) / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PackageSmokeError(f"cannot read {pyproject_path}: {exc}") from exc

    project = data.get("project")
    if not isinstance(project, dict):
        raise PackageSmokeError(f"{pyproject_path}: missing [project] table")
    name = project.get("name")
    version = project.get("version")
    if not isinstance(name, str) or not name.strip():
        raise PackageSmokeError(f"{pyproject_path}: missing project.name")
    if not isinstance(version, str) or not version.strip():
        raise PackageSmokeError(f"{pyproject_path}: missing project.version")

    optional = project.get("optional-dependencies", {})
    if not isinstance(optional, dict):
        raise PackageSmokeError(
            f"{pyproject_path}: project.optional-dependencies must be a table"
        )
    extras: dict[str, tuple[str, ...]] = {}
    for extra, specs in optional.items():
        if (
            not isinstance(extra, str)
            or not isinstance(specs, list)
            or not all(isinstance(spec, str) for spec in specs)
        ):
            raise PackageSmokeError(
                f"{pyproject_path}: optional extra {extra!r} must be a list of strings"
            )
        extras[extra] = tuple(specs)

    scripts = project.get("scripts", {})
    if not isinstance(scripts, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in scripts.items()
    ):
        raise PackageSmokeError(f"{pyproject_path}: project.scripts must map names to targets")
    console_scripts = {str(key): str(value) for key, value in scripts.items()}

    package_data_raw = (
        data.get("tool", {}).get("setuptools", {}).get("package-data", {})
    )
    if not isinstance(package_data_raw, dict):
        raise PackageSmokeError(
            f"{pyproject_path}: tool.setuptools.package-data must be a table"
        )
    package_data: dict[str, tuple[str, ...]] = {}
    for package, patterns in package_data_raw.items():
        if (
            not isinstance(package, str)
            or not isinstance(patterns, list)
            or not all(isinstance(pattern, str) for pattern in patterns)
        ):
            raise PackageSmokeError(
                f"{pyproject_path}: package-data entry {package!r} must be a list of strings"
            )
        package_data[package] = tuple(patterns)

    return ProjectExpectations(
        distribution_name=name,
        version=version,
        extras=extras,
        package_data=package_data,
        console_scripts=console_scripts,
    )


def enumerate_package_data(
    expectations: ProjectExpectations, source_root: Path
) -> tuple[PackageDataGroup, ...]:
    """Resolve every declared package-data pattern to matching source files."""
    source_root = Path(source_root)
    groups: list[PackageDataGroup] = []
    for package, patterns in expectations.package_data.items():
        source_dir = source_root.joinpath(*package.split("."))
        if not source_dir.is_dir():
            raise PackageSmokeError(
                f"package-data package {package!r} has no source directory at {source_dir}"
            )
        for pattern in patterns:
            files = tuple(
                sorted(
                    path.relative_to(source_dir)
                    for path in source_dir.glob(pattern)
                    if path.is_file()
                )
            )
            if not files:
                raise PackageSmokeError(
                    f"package-data pattern {package}:{pattern!r} matches no source files"
                )
            groups.append(
                PackageDataGroup(
                    package=package,
                    pattern=pattern,
                    source_dir=source_dir,
                    files=files,
                )
            )
    return tuple(groups)


def source_docs(source_root: Path) -> dict[str, Path]:
    """Return ``docs/*.md`` keyed by filename; an empty docs tree is an error."""
    docs_dir = Path(source_root) / "docs"
    docs = {
        path.name: path
        for path in sorted(docs_dir.glob("*.md"))
        if path.is_file()
    }
    if not docs:
        raise PackageSmokeError(f"no docs/*.md files found under {docs_dir}")
    return docs


def bundled_docs_package(expectations: ProjectExpectations) -> str:
    """Identify the package-data entry that bundles ``docs/*.md``."""
    matches = sorted(
        package
        for package, patterns in expectations.package_data.items()
        if package.endswith("data.global") and "*.md" in patterns
    )
    if len(matches) != 1:
        raise PackageSmokeError(
            "pyproject.toml must declare exactly one '*.data.global' package-data "
            f"entry with '*.md'; found {matches}"
        )
    return matches[0]


def extra_probe_plan(
    extras: Mapping[str, Iterable[str]],
) -> dict[str, tuple[tuple[str, tuple[str, ...]], ...]]:
    """Map every extra to its required installed distributions and imports."""
    plan: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {}
    for extra, specs in extras.items():
        probes: list[tuple[str, tuple[str, ...]]] = []
        for spec in specs:
            dist_name = requirement_distribution_name(spec)
            modules = EXTRA_MODULE_PROBES.get(dist_name)
            if modules is None:
                raise PackageSmokeError(
                    f"extra {extra!r} depends on {dist_name!r}, which has no import "
                    "probe in EXTRA_MODULE_PROBES"
                )
            probes.append((dist_name, modules))
        plan[extra] = tuple(probes)
    return plan


def probe_installed_extras(
    extras: Mapping[str, Iterable[str]],
    *,
    get_version: Callable[[str], str] = importlib.metadata.version,
    import_module: Callable[[str], object] = importlib.import_module,
) -> None:
    """Verify every extra dependency is installed and importable."""
    for extra, probes in extra_probe_plan(extras).items():
        for dist_name, modules in probes:
            try:
                version = get_version(dist_name)
            except importlib.metadata.PackageNotFoundError as exc:
                raise PackageSmokeError(
                    f"extra {extra!r} dependency {dist_name!r} is not installed"
                ) from exc
            if not version:
                raise PackageSmokeError(
                    f"extra {extra!r} dependency {dist_name!r} has no installed version"
                )
            for module_name in modules:
                try:
                    import_module(module_name)
                except Exception as exc:
                    raise PackageSmokeError(
                        f"extra {extra!r} dependency {dist_name!r} did not provide "
                        f"importable module {module_name!r}: {exc}"
                    ) from exc


def validate_extras_metadata(
    declared_extras: Iterable[str], provides_extras: Iterable[str]
) -> None:
    """Require installed ``Provides-Extra`` metadata to match pyproject extras."""
    declared = {normalize_extra(name) for name in declared_extras}
    installed = {normalize_extra(name) for name in provides_extras}
    missing = sorted(declared - installed)
    unexpected = sorted(installed - declared)
    if missing or unexpected:
        parts: list[str] = []
        if missing:
            parts.append(f"missing Provides-Extra metadata: {missing}")
        if unexpected:
            parts.append(f"unexpected Provides-Extra metadata: {unexpected}")
        raise PackageSmokeError("; ".join(parts))


def validate_installed_origin(
    module_file: Path | str,
    *,
    venv_prefix: Path,
    source_root: Path,
    source_package: str = "amussis",
) -> Path:
    """Require the imported package file to live inside the active venv."""
    resolved = Path(module_file).resolve()
    prefix = Path(venv_prefix).resolve()
    source_package_dir = (Path(source_root) / source_package).resolve()
    if not resolved.is_relative_to(prefix):
        raise PackageSmokeError(
            f"imported {source_package} from {resolved}, which is outside the "
            f"active environment {prefix}; the source checkout shadowed the "
            "installed distribution"
        )
    if resolved.is_relative_to(source_package_dir):
        raise PackageSmokeError(
            f"imported {source_package} from the source checkout at {resolved} "
            f"instead of the active environment {prefix}"
        )
    return resolved


def validate_metadata_origin(metadata_root: Path | str, *, venv_prefix: Path) -> Path:
    """Require installed distribution metadata to live inside the active venv."""
    resolved = Path(metadata_root).resolve()
    prefix = Path(venv_prefix).resolve()
    if not resolved.is_relative_to(prefix):
        raise PackageSmokeError(
            f"installed package metadata resolves to {resolved}, outside the "
            f"active environment {prefix}"
        )
    return resolved


def validate_versions(expected: str, observed: Mapping[str, str]) -> None:
    """Require every observed version (installed/wheel/sdist) to match pyproject."""
    mismatches = [
        f"{label}={value!r}"
        for label, value in observed.items()
        if value != expected
    ]
    if mismatches:
        raise PackageSmokeError(
            f"version mismatch: pyproject.toml declares {expected!r}, but "
            + ", ".join(mismatches)
        )


def parse_core_metadata(raw: bytes, *, source: str) -> CoreMetadata:
    """Parse Name, Version and Provides-Extra from wheel/sdist metadata."""
    message = message_from_bytes(raw)
    name = str(message.get("Name") or "").strip()
    version = str(message.get("Version") or "").strip()
    extras = tuple(
        str(value).strip() for value in (message.get_all("Provides-Extra") or [])
    )
    if not name or not version:
        raise PackageSmokeError(f"{source}: metadata is missing Name or Version")
    return CoreMetadata(name=name, version=version, extras=extras)


def validate_artifact_metadata(
    metadata: CoreMetadata, expectations: ProjectExpectations, *, source: str
) -> None:
    """Check artifact metadata against the pyproject expectations."""
    if normalize_distribution_name(metadata.name) != normalize_distribution_name(
        expectations.distribution_name
    ):
        raise PackageSmokeError(
            f"{source}: metadata Name {metadata.name!r} does not match "
            f"pyproject {expectations.distribution_name!r}"
        )
    if metadata.version != expectations.version:
        raise PackageSmokeError(
            f"{source}: metadata Version {metadata.version!r} does not match "
            f"pyproject {expectations.version!r}"
        )
    validate_extras_metadata(expectations.extras, metadata.extras)


def parse_entry_points(raw: str, *, source: str) -> dict[str, dict[str, str]]:
    """Parse an ``entry_points.txt`` payload into section -> name -> target."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(raw)
    except configparser.Error as exc:
        raise PackageSmokeError(f"{source}: invalid entry_points.txt: {exc}") from exc
    return {
        section: dict(parser.items(section)) for section in parser.sections()
    }


def validate_console_script_metadata(
    entry_points: Mapping[str, Mapping[str, str]],
    expectations: ProjectExpectations,
    *,
    source: str,
) -> None:
    """Check the required console script matches the pyproject declaration."""
    if REQUIRED_CONSOLE_SCRIPT not in expectations.console_scripts:
        raise PackageSmokeError(
            f"pyproject.toml must declare the {REQUIRED_CONSOLE_SCRIPT!r} console script"
        )
    actual = entry_points.get("console_scripts", {})
    for name, target in expectations.console_scripts.items():
        if actual.get(name) != target:
            raise PackageSmokeError(
                f"{source}: console script {name!r} is {actual.get(name)!r}, "
                f"expected {target!r}"
            )


def find_distribution_artifacts(
    dist_dir: Path, expectations: ProjectExpectations
) -> tuple[Path, Path]:
    """Locate the single wheel and sdist built for the pyproject version."""
    dist_dir = Path(dist_dir)
    if not dist_dir.is_dir():
        raise PackageSmokeError(f"distribution directory does not exist: {dist_dir}")
    safe_name = re.sub(r"[-_.]+", "_", expectations.distribution_name)
    wheel_pattern = f"{safe_name}-{expectations.version}-*.whl"
    sdist_pattern = f"{safe_name}-{expectations.version}.tar.gz"
    wheels = sorted(dist_dir.glob(wheel_pattern))
    sdists = sorted(dist_dir.glob(sdist_pattern))
    if len(wheels) != 1:
        raise PackageSmokeError(
            f"expected exactly one wheel matching {wheel_pattern}, found "
            f"{[path.name for path in wheels]}"
        )
    if len(sdists) != 1:
        raise PackageSmokeError(
            f"expected exactly one sdist matching {sdist_pattern}, found "
            f"{[path.name for path in sdists]}"
        )
    return wheels[0], sdists[0]


def validate_bundled_docs(
    docs: Mapping[str, Path],
    installed_docs: Mapping[str, bytes],
    *,
    source: str,
) -> None:
    """Require installed bundled markdown to be the exact docs/ set, byte-equal."""
    expected = set(docs)
    actual = set(installed_docs)
    missing = sorted(expected - actual)
    extra = sorted(actual - expected)
    if missing or extra:
        details: list[str] = []
        if missing:
            details.append(f"missing bundled docs: {missing}")
        if extra:
            details.append(f"unexpected bundled docs: {extra}")
        raise PackageSmokeError(f"{source}: " + "; ".join(details))
    mismatched = sorted(
        name
        for name in expected
        if installed_docs[name] != docs[name].read_bytes()
    )
    if mismatched:
        raise PackageSmokeError(
            f"{source}: bundled docs differ from docs/: {mismatched}"
        )


def validate_wheel_artifact(
    wheel_path: Path,
    *,
    source_root: Path,
    expectations: ProjectExpectations,
) -> CoreMetadata:
    """Verify the wheel archive contains metadata, scripts and package data."""
    source = f"wheel {wheel_path.name}"
    groups = enumerate_package_data(expectations, source_root)
    docs = source_docs(source_root)
    docs_package = bundled_docs_package(expectations)
    root_package = expectations.distribution_name.replace("-", "_")
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            names = set(archive.namelist())
            metadata_names = sorted(
                name for name in names if name.endswith(".dist-info/METADATA")
            )
            if len(metadata_names) != 1:
                raise PackageSmokeError(
                    f"{source}: expected one *.dist-info/METADATA member, found "
                    f"{metadata_names}"
                )
            metadata_name = metadata_names[0]
            metadata = parse_core_metadata(
                archive.read(metadata_name), source=source
            )
            validate_artifact_metadata(metadata, expectations, source=source)

            if expectations.console_scripts:
                dist_info_dir = metadata_name.rsplit("/", 1)[0]
                entry_points_name = f"{dist_info_dir}/entry_points.txt"
                if entry_points_name not in names:
                    raise PackageSmokeError(
                        f"{source}: missing {entry_points_name}"
                    )
                entry_points = parse_entry_points(
                    archive.read(entry_points_name).decode("utf-8"), source=source
                )
                validate_console_script_metadata(
                    entry_points, expectations, source=source
                )

            init_member = f"{root_package}/__init__.py"
            if init_member not in names:
                raise PackageSmokeError(f"{source}: missing {init_member}")

            for group in groups:
                for relative in group.files:
                    member = (
                        f"{group.package.replace('.', '/')}/"
                        f"{relative.as_posix()}"
                    )
                    if member not in names:
                        raise PackageSmokeError(
                            f"{source}: missing package data {member}"
                        )
                    if archive.read(member) != (
                        group.source_dir / relative
                    ).read_bytes():
                        raise PackageSmokeError(
                            f"{source}: package data {member} does not match source"
                        )

            docs_prefix = f"{docs_package.replace('.', '/')}/"
            installed_docs = {
                name[len(docs_prefix) :]: archive.read(name)
                for name in names
                if name.startswith(docs_prefix)
                and name.endswith(".md")
                and "/" not in name[len(docs_prefix) :]
            }
            validate_bundled_docs(docs, installed_docs, source=source)
    except (OSError, zipfile.BadZipFile) as exc:
        raise PackageSmokeError(f"{source}: cannot read wheel archive: {exc}") from exc
    return metadata


def validate_sdist_artifact(
    sdist_path: Path,
    *,
    source_root: Path,
    expectations: ProjectExpectations,
) -> CoreMetadata:
    """Verify the sdist archive contains metadata, sources and package data."""
    source = f"sdist {sdist_path.name}"
    groups = enumerate_package_data(expectations, source_root)
    docs = source_docs(source_root)
    docs_package = bundled_docs_package(expectations)
    safe_name = re.sub(r"[-_.]+", "_", expectations.distribution_name)
    archive_root = f"{safe_name}-{expectations.version}/"
    root_package = expectations.distribution_name.replace("-", "_")
    try:
        with tarfile.open(sdist_path, "r:gz") as archive:
            members: dict[str, tarfile.TarInfo] = {}
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                name = member.name[2:] if member.name.startswith("./") else member.name
                members[name] = member

            def read_member(name: str) -> bytes:
                member = members.get(name)
                if member is None:
                    raise PackageSmokeError(f"{source}: missing archive member {name!r}")
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise PackageSmokeError(
                        f"{source}: unreadable archive member {name!r}"
                    )
                return extracted.read()

            for required in ("pyproject.toml", "README.md", "LICENSE", "PKG-INFO"):
                read_member(archive_root + required)

            metadata = parse_core_metadata(
                read_member(archive_root + "PKG-INFO"), source=source
            )
            validate_artifact_metadata(metadata, expectations, source=source)

            try:
                embedded_pyproject = tomllib.loads(
                    read_member(archive_root + "pyproject.toml").decode("utf-8")
                )
            except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
                raise PackageSmokeError(
                    f"{source}: embedded pyproject.toml is invalid: {exc}"
                ) from exc
            embedded_version = embedded_pyproject.get("project", {}).get("version")
            if embedded_version != expectations.version:
                raise PackageSmokeError(
                    f"{source}: embedded pyproject.toml version "
                    f"{embedded_version!r} does not match {expectations.version!r}"
                )

            read_member(f"{archive_root}{root_package}/__init__.py")

            for group in groups:
                for relative in group.files:
                    member_name = (
                        f"{archive_root}{group.package.replace('.', '/')}/"
                        f"{relative.as_posix()}"
                    )
                    if member_name not in members:
                        raise PackageSmokeError(
                            f"{source}: missing package data {member_name}"
                        )
                    if read_member(member_name) != (
                        group.source_dir / relative
                    ).read_bytes():
                        raise PackageSmokeError(
                            f"{source}: package data {member_name} does not match source"
                        )

            docs_prefix = f"{archive_root}{docs_package.replace('.', '/')}/"
            installed_docs = {
                name[len(docs_prefix) :]: read_member(name)
                for name in members
                if name.startswith(docs_prefix)
                and name.endswith(".md")
                and "/" not in name[len(docs_prefix) :]
            }
            validate_bundled_docs(docs, installed_docs, source=source)
    except (OSError, tarfile.TarError) as exc:
        raise PackageSmokeError(f"{source}: cannot read sdist archive: {exc}") from exc
    return metadata


def installed_package_roots(
    expectations: ProjectExpectations, *, venv_prefix: Path
) -> dict[str, Path]:
    """Resolve installed package-data roots and require them inside the venv."""
    packages = sorted(
        set(expectations.package_data) | {bundled_docs_package(expectations)}
    )
    prefix = Path(venv_prefix).resolve()
    roots: dict[str, Path] = {}
    for package in packages:
        try:
            root = Path(importlib.resources.files(package))
        except Exception as exc:
            raise PackageSmokeError(
                f"cannot locate installed package resources for {package!r}: {exc}"
            ) from exc
        resolved = root.resolve()
        if not resolved.is_relative_to(prefix):
            raise PackageSmokeError(
                f"package resources for {package!r} resolve outside the active "
                f"environment: {resolved}"
            )
        roots[package] = resolved
    return roots


def validate_package_data_tree(
    expectations: ProjectExpectations,
    source_root: Path,
    package_roots: Mapping[str, Path],
) -> None:
    """Verify installed package data files exist and byte-match the source tree."""
    source = "installed distribution"
    groups = enumerate_package_data(expectations, source_root)
    docs = source_docs(source_root)
    docs_package = bundled_docs_package(expectations)
    for group in groups:
        root = package_roots.get(group.package)
        if root is None:
            raise PackageSmokeError(
                f"{source}: no installed root for package {group.package!r}"
            )
        installed_files = sorted(
            path.relative_to(root)
            for path in Path(root).glob(group.pattern)
            if path.is_file()
        )
        expected_files = list(group.files)
        if installed_files != expected_files:
            missing = sorted(set(expected_files) - set(installed_files))
            extra = sorted(set(installed_files) - set(expected_files))
            raise PackageSmokeError(
                f"{source}: package data mismatch for "
                f"{group.package}:{group.pattern}: missing={missing}, "
                f"unexpected={extra}"
            )
        mismatched = [
            relative.as_posix()
            for relative in expected_files
            if (Path(root) / relative).read_bytes()
            != (group.source_dir / relative).read_bytes()
        ]
        if mismatched:
            raise PackageSmokeError(
                f"{source}: package data differs from source for "
                f"{group.package}:{group.pattern}: {mismatched}"
            )

    docs_root = package_roots.get(docs_package)
    if docs_root is None:
        raise PackageSmokeError(
            f"{source}: no installed root for bundled docs package {docs_package!r}"
        )
    installed_docs = {
        path.name: path.read_bytes()
        for path in Path(docs_root).iterdir()
        if path.is_file() and path.name.endswith(".md")
    }
    validate_bundled_docs(docs, installed_docs, source=source)


def console_script_path(executable: Path, script_name: str) -> Path:
    """Locate the console script beside the active Python interpreter."""
    scripts_dir = Path(executable).parent
    for candidate in (scripts_dir / script_name, scripts_dir / f"{script_name}.exe"):
        if candidate.is_file():
            return candidate
    raise PackageSmokeError(
        f"console script {script_name!r} was not installed in {scripts_dir}"
    )


def run_console_checks(
    script: Path,
    *,
    expected_version: str,
    distribution_name: str,
    cwd: Path,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Run the installed console script for version and help from a neutral cwd."""
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    def invoke(arg: str) -> subprocess.CompletedProcess[str]:
        return runner(
            [str(script), arg],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    version_result = invoke("--version")
    if version_result.returncode != 0:
        raise PackageSmokeError(
            f"console script {script.name} --version exited "
            f"{version_result.returncode}: {version_result.stderr.strip()}"
        )
    expected_label = f"{distribution_name} {expected_version}"
    if expected_label not in version_result.stdout:
        raise PackageSmokeError(
            f"console script {script.name} --version printed "
            f"{version_result.stdout.strip()!r}, expected {expected_label!r}"
        )

    help_result = invoke("--help")
    if help_result.returncode != 0:
        raise PackageSmokeError(
            f"console script {script.name} --help exited "
            f"{help_result.returncode}: {help_result.stderr.strip()}"
        )
    if not help_result.stdout.strip():
        raise PackageSmokeError(
            f"console script {script.name} --help produced no output"
        )


def run_workflow_checks(
    script: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    """Scan a throwaway fixture with the installed CLI and evaluate the gate.

    The artifact checks prove the wheel installs and starts; this proves the
    installed package does its job: it persists a scan into the fixture's own
    ``.amussis`` and answers ``amussis check`` from it. The fixture lives in a
    temporary directory with its own ``XDG_CONFIG_HOME`` and no ``AMUSSIS_*``
    environment, so neither the source checkout nor the operator's
    configuration can influence the result. A gate that is unmet (exit 3) is
    as valid an outcome as a pass; a document that disagrees with its exit
    code, or a missing one, is not.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key != "PYTHONPATH" and not key.startswith("AMUSSIS_")
    }
    with tempfile.TemporaryDirectory(prefix="amussis-pkg-smoke-") as tmp:
        workspace = Path(tmp)
        fixture = workspace / "fixture"
        fixture.mkdir()
        (fixture / "app.py").write_text(
            "def add(left, right):\n"
            "    return left + right\n"
            "\n"
            "\n"
            'if __name__ == "__main__":\n'
            "    print(add(1, 2))\n",
            encoding="utf-8",
        )
        env["XDG_CONFIG_HOME"] = str(workspace / "config")
        env["NO_COLOR"] = "1"

        def invoke(*argv: str) -> subprocess.CompletedProcess[str]:
            return runner(
                [str(script), *argv],
                cwd=str(fixture),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )

        scan = invoke("scan", "--lang", "python")
        state_file = fixture / ".amussis" / "state.json"
        if scan.returncode != 0 or not state_file.is_file():
            raise PackageSmokeError(
                f"installed scan did not persist state in the fixture "
                f"(exit {scan.returncode}): {scan.stderr.strip()}"
            )

        check = invoke("check", "--json", "--policy", "mechanical-only")
        if check.returncode not in (0, 3):
            raise PackageSmokeError(
                f"installed check exited {check.returncode}: "
                f"{check.stderr.strip()}"
            )
        try:
            document = json.loads(check.stdout)
        except ValueError as exc:
            raise PackageSmokeError(
                "installed check --json printed no JSON document: "
                f"{check.stdout.strip()!r}"
            ) from exc
        if not isinstance(document, dict) or document.get("command") != "check":
            raise PackageSmokeError(f"unexpected check document: {document!r}")
        if document.get("policy") != "mechanical-only":
            raise PackageSmokeError(f"check ignored its policy flag: {document!r}")
        if (
            "error" in document
            or document.get("exit_code") != check.returncode
            or document.get("ok") is not (check.returncode == 0)
        ):
            raise PackageSmokeError(
                f"check document disagrees with exit {check.returncode}: "
                f"{document!r}"
            )


def run_checks(source_root: Path, dist_dir: Path, *, venv_prefix: Path | None = None) -> None:
    """Run artifact, installed-origin, metadata, extras, data and script checks."""
    source_root = Path(source_root).resolve()
    dist_dir = Path(dist_dir).resolve()
    prefix = (
        Path(venv_prefix) if venv_prefix is not None else Path(sys.prefix)
    ).resolve()
    expectations = load_project_expectations(source_root)

    wheel_path, sdist_path = find_distribution_artifacts(dist_dir, expectations)
    wheel_metadata = validate_wheel_artifact(
        wheel_path, source_root=source_root, expectations=expectations
    )
    sdist_metadata = validate_sdist_artifact(
        sdist_path, source_root=source_root, expectations=expectations
    )

    try:
        installed_package = importlib.import_module(
            expectations.distribution_name.replace("-", "_")
        )
    except ImportError as exc:
        raise PackageSmokeError(
            f"cannot import installed package "
            f"{expectations.distribution_name!r}: {exc}"
        ) from exc
    module_file = getattr(installed_package, "__file__", None)
    if not module_file:
        raise PackageSmokeError(
            f"imported {expectations.distribution_name!r} has no __file__; "
            "cannot verify installed origin"
        )
    validate_installed_origin(
        Path(module_file),
        venv_prefix=prefix,
        source_root=source_root,
        source_package=expectations.distribution_name.replace("-", "_"),
    )

    try:
        distribution = importlib.metadata.distribution(
            expectations.distribution_name
        )
    except importlib.metadata.PackageNotFoundError as exc:
        raise PackageSmokeError(
            f"distribution metadata for {expectations.distribution_name!r} "
            "is not installed"
        ) from exc
    validate_metadata_origin(distribution.locate_file(""), venv_prefix=prefix)

    installed_metadata = CoreMetadata(
        name=str(distribution.metadata.get("Name") or "").strip(),
        version=str(distribution.version).strip(),
        extras=tuple(
            str(value).strip()
            for value in (distribution.metadata.get_all("Provides-Extra") or [])
        ),
    )
    validate_artifact_metadata(
        installed_metadata, expectations, source="installed distribution"
    )
    validate_versions(
        expectations.version,
        {
            "installed": installed_metadata.version,
            "wheel": wheel_metadata.version,
            "sdist": sdist_metadata.version,
        },
    )

    installed_entry_points = {
        "console_scripts": {
            entry_point.name: entry_point.value
            for entry_point in distribution.entry_points
            if entry_point.group == "console_scripts"
        }
    }
    validate_console_script_metadata(
        installed_entry_points, expectations, source="installed distribution"
    )
    probe_installed_extras(expectations.extras)

    package_roots = installed_package_roots(expectations, venv_prefix=prefix)
    validate_package_data_tree(expectations, source_root, package_roots)

    script_path = console_script_path(Path(sys.executable), REQUIRED_CONSOLE_SCRIPT)
    run_console_checks(
        script_path,
        expected_version=expectations.version,
        distribution_name=expectations.distribution_name,
        cwd=prefix,
    )
    run_workflow_checks(script_path)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default_source_root = Path(__file__).resolve().parents[2]
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path(os.environ.get("SOURCE_ROOT", default_source_root)),
        help="repository root containing pyproject.toml and docs/",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=None,
        help="directory containing the built wheel and sdist (default: <source-root>/dist)",
    )
    args = parser.parse_args(argv)
    if args.dist_dir is None:
        args.dist_dir = args.source_root / "dist"
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        run_checks(args.source_root, args.dist_dir)
    except PackageSmokeError as exc:
        print(f"package_smoke: {exc}", file=sys.stderr)
        return 1
    print(
        "package_smoke: verified wheel, sdist and installed package from "
        f"{args.source_root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
