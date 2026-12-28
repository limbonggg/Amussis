"""Guard: a shared detector must not run twice from a language phase list.

The shared phase factories in phase_builders.py wrap certain detectors
(signature, security, test_coverage, etc.) so they run exactly once per scan.
A language normally registers the shared factory for those detectors. If the
same language also imports the detector from a language-specific phase file,
the scan runs the detector twice and the two result sets can drift (one copy
resolved, the other left open).

A language may instead replace a shared phase with a custom phase that reuses
the detector (Rust's signature phase adds an idiomatic-name allowlist and does
not register the shared signature factory). That is not duplication, so the
guard only flags a language that registers the shared factory *and* imports
the detector from a language-specific phase file.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

from amussis.languages._framework.base.phase_builders import (
    EXCLUSIVE_DETECTOR_MODULES,
    SHARED_PHASE_FACTORIES,
)

_LANGUAGES_DIR = Path(__file__).resolve().parents[3] / "languages"

_FACTORY_CALL_NAME_BY_DETECTOR = {
    factory.exclusive_detector: f"detector_phase_{name}"
    for name, factory in SHARED_PHASE_FACTORIES.items()
    if factory.exclusive_detector is not None
}


def _detector_imports_in(source: str) -> list[str]:
    """Extract full module paths of engine.detectors imports from source."""
    modules: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return modules
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        if "engine.detectors" not in node.module:
            continue
        if node.module.count(".") > 2:
            modules.append(node.module)
        else:
            for alias in node.names:
                modules.append(f"{node.module}.{alias.name}")
    return modules


def _matching_exclusive_detectors(imp: str) -> list[str]:
    return [
        detector
        for detector in EXCLUSIVE_DETECTOR_MODULES
        if imp == detector or imp.startswith(f"{detector}.")
    ]


def _language_init_source(
    phase_file: Path, languages_dir: Path, init_sources: dict[str, str | None]
) -> str | None:
    """Read and cache the phase file's language ``__init__.py`` source."""
    language = phase_file.relative_to(languages_dir).parts[0]
    if language not in init_sources:
        init_file = languages_dir / language / "__init__.py"
        init_sources[language] = (
            init_file.read_text() if init_file.is_file() else None
        )
    return init_sources[language]


def _violations_for_phase_file(
    phase_file: Path,
    languages_dir: Path,
    init_sources: dict[str, str | None],
) -> list[str]:
    violations: list[str] = []
    rel = phase_file.relative_to(languages_dir.parent).as_posix()
    imports = _detector_imports_in(phase_file.read_text())
    matched = [(imp, _matching_exclusive_detectors(imp)) for imp in imports]
    if not any(detectors for _, detectors in matched):
        return violations
    init_source = _language_init_source(phase_file, languages_dir, init_sources)
    for imp, detectors in matched:
        for detector in detectors:
            factory_name = _FACTORY_CALL_NAME_BY_DETECTOR[detector]
            if init_source is not None and f"{factory_name}(" in init_source:
                violations.append(f"{rel} imports '{imp}'")
    return violations


def _violations_in(languages_dir: Path) -> tuple[list[Path], list[str]]:
    """Return the phase files inspected and the duplicate-phase violations."""
    phase_files = sorted(
        p for p in languages_dir.rglob("phases*.py") if "_framework" not in p.parts
    )
    violations: list[str] = []
    init_sources: dict[str, str | None] = {}
    for phase_file in phase_files:
        violations.extend(
            _violations_for_phase_file(phase_file, languages_dir, init_sources)
        )
    return phase_files, violations


def test_no_language_phase_imports_shared_detector():
    """A language must not run a shared detector from two phase sources.

    If this test fails, a language registers a shared phase factory and also
    imports the same detector from a language-specific phase file. Remove the
    direct detector call from the language phase; custom replacement phases
    that do not register the shared factory are allowed.

    The authoritative list lives in phase_builders.EXCLUSIVE_DETECTOR_MODULES.
    """
    phase_files, violations = _violations_in(_LANGUAGES_DIR)
    assert phase_files, (
        f"Guard inspected no language phase files under {_LANGUAGES_DIR}; "
        "the anchor is wrong again, so this check would pass vacuously."
    )
    assert violations == [], (
        "Shared detector imported from a language that also registers its "
        "shared phase factory:\n"
        + "\n".join(f"  - {v}" for v in violations)
    )


def test_guard_flags_a_language_that_registers_the_shared_phase(tmp_path):
    """A real duplicate (shared factory plus direct import) is detected."""
    languages = tmp_path / "languages"
    fake = languages / "fake"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text(
        textwrap.dedent(
            """\
            from amussis.languages._framework.base.phase_builders import (
                detector_phase_signature,
            )

            PHASES = [detector_phase_signature()]
            """
        ),
        encoding="utf-8",
    )
    (fake / "phases.py").write_text(
        "from amussis.engine.detectors.signature import detect_signature_variance\n",
        encoding="utf-8",
    )

    phase_files, violations = _violations_in(languages)

    assert phase_files == [fake / "phases.py"]
    assert len(violations) == 1
    assert violations[0].endswith(
        "fake/phases.py imports 'amussis.engine.detectors.signature'"
    )


def test_guard_allows_a_replacement_phase(tmp_path):
    """A custom phase that does not register the shared factory is not duplication."""
    languages = tmp_path / "languages"
    fake = languages / "fake"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text(
        "PHASES = [custom_phase_signature()]\n", encoding="utf-8"
    )
    (fake / "phases.py").write_text(
        "from amussis.engine.detectors.signature import detect_signature_variance\n",
        encoding="utf-8",
    )

    _phase_files, violations = _violations_in(languages)

    assert violations == []
