"""Tests for TypeScript phase runners."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import amussis.languages.typescript.phases_coupling as phases_coupling_mod
import amussis.languages.typescript.phases_smells as phases_smells_mod
import amussis.languages.typescript.phases_structural as phases_structural_mod
from amussis.engine.contracts.zones import FileZoneMap
from amussis.engine.detectors.coupling import CouplingEdgeCounts
from amussis.languages.framework import get_lang, make_lang_run
from amussis.languages.typescript._zones import TS_ZONE_RULES
from amussis.languages.typescript.detectors.io import list_typescript_sources


def _write_source(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _typescript_zone_map(tmp_path: Path) -> FileZoneMap:
    return FileZoneMap(list_typescript_sources(tmp_path), TS_ZONE_RULES)


class _FakeLang:
    large_threshold = 777
    complexity_threshold = 33
    file_finder = staticmethod(lambda _path: [])
    complexity_map = {}
    props_threshold = 0
    zone_map = None


class _FakeCouplingLang:
    extensions = [".ts", ".tsx"]
    entry_patterns = ["main.ts", "/tests/"]
    barrel_names = {"index.ts", "index.tsx"}
    file_finder = staticmethod(lambda _path: [])
    zone_map = None
    get_area = staticmethod(lambda _f: "area")


def test_phase_structural_uses_lang_thresholds(monkeypatch, tmp_path: Path):
    """Structural phase should honor language-configured thresholds."""
    captured: dict[str, int] = {}

    def _fake_detect_large(path, *, file_finder, threshold=500):
        captured["large_threshold"] = threshold
        return [], 0

    def _fake_detect_complexity(path, *, signals, file_finder, threshold=15):
        captured["complexity_threshold"] = threshold
        return [], 0

    monkeypatch.setattr(
        "amussis.engine.detectors.large.detect_large_files", _fake_detect_large
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.complexity.detect_complexity", _fake_detect_complexity
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.gods.detect_gods", lambda *a, **k: ([], 0)
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.flat_dirs.detect_flat_dirs", lambda *a, **k: ([], 0)
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.extractors_components.extract_ts_components",
        lambda _p: [],
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.phases_structural.detect_passthrough_components_result",
        lambda _p, **_kwargs: ([], 0),
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.concerns.detect_mixed_concerns",
        lambda _p: ([], 0),
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.props.detect_prop_interface_bloat",
        lambda _p, threshold=14, **_kwargs: ([], 0),
    )

    lang = _FakeLang()
    issues, potentials = phases_structural_mod.phase_structural(tmp_path, lang)

    assert issues == []
    assert isinstance(issues, list)

    assert isinstance(potentials, dict)
    assert potentials["structural"] == 0
    assert potentials["props"] == 0
    assert potentials["flat_dirs"] == 0
    # "satd" joins the structural phase potentials (SATD detector).
    assert potentials["satd"] == 0
    assert set(potentials.keys()) == {"structural", "props", "flat_dirs", "satd"}
    assert all(isinstance(v, int) and v >= 0 for v in potentials.values())

    assert len(captured) == 2
    assert set(captured.keys()) == {"large_threshold", "complexity_threshold"}
    assert captured["large_threshold"] == 777
    assert captured["complexity_threshold"] == 33


class _PropsLang(_FakeLang):
    props_threshold = 14


def test_phase_structural_props_denominator_is_positive_and_findings_independent(
    tmp_path: Path,
):
    """A clean passthrough candidate measures positive; flagging it keeps it."""

    component = tmp_path / "Card.tsx"
    component.write_text(
        "export function Card({ title, body, footer, meta }) {\n"
        "  return <div />;\n"
        "}\n"
    )
    clean_issues, clean_potentials = phases_structural_mod.phase_structural(
        tmp_path, _PropsLang()
    )
    assert clean_potentials["props"] == 1
    assert [i for i in clean_issues if i["detector"] == "props"] == []

    component.write_text(
        "export function Card({ title, body, footer, meta }) {\n"
        "  return (\n"
        "    <Child title={title} body={body} footer={footer} meta={meta} />\n"
        "  );\n"
        "}\n"
    )
    finding_issues, finding_potentials = phases_structural_mod.phase_structural(
        tmp_path, _PropsLang()
    )
    assert [i for i in finding_issues if i["detector"] == "props"] != []
    assert finding_potentials["props"] == clean_potentials["props"] == 1


def test_phase_structural_props_denominator_counts_disjoint_candidate_units(
    tmp_path: Path,
):
    """Interface and component declarations each count once, not per finding."""

    component = tmp_path / "Card.tsx"
    component.write_text(
        "interface CardProps {\n"
        "  title: string;\n"
        "  body: string;\n"
        "  footer: string;\n"
        "  meta: string;\n"
        "}\n"
        "export function Card({ title, body, footer, meta }: CardProps) {\n"
        "  return <div />;\n"
        "}\n"
    )
    clean_issues, clean_potentials = phases_structural_mod.phase_structural(
        tmp_path, _PropsLang()
    )
    assert clean_potentials["props"] == 2
    assert [i for i in clean_issues if i["detector"] == "props"] == []

    component.write_text(
        "interface CardProps {\n"
        "  title: string;\n"
        "  body: string;\n"
        "  footer: string;\n"
        "  meta: string;\n"
        "}\n"
        "export function Card({ title, body, footer, meta }: CardProps) {\n"
        "  return (\n"
        "    <Child title={title} body={body} footer={footer} meta={meta} />\n"
        "  );\n"
        "}\n"
    )
    finding_issues, finding_potentials = phases_structural_mod.phase_structural(
        tmp_path, _PropsLang()
    )
    assert len([i for i in finding_issues if i["detector"] == "props"]) == 1
    assert finding_potentials["props"] == clean_potentials["props"] == 2


def test_phase_structural_props_denominator_is_zone_scoped(
    tmp_path: Path, set_project_root
):
    """Test-zone and declaration-file prop candidates do not enter scoring."""
    _write_source(
        tmp_path,
        "src/Card.tsx",
        "export function Card({ title, body, footer, meta }) {\n  return <div />;\n}\n",
    )
    _write_source(
        tmp_path,
        "tests/Card.test.tsx",
        "interface TestCardProps {\n"
        "  title: string;\n  body: string;\n  footer: string;\n  meta: string;\n"
        "}\n"
        "export function TestCard({ title, body, footer, meta }) {\n"
        "  return <Child title={title} body={body} footer={footer} meta={meta} />;\n"
        "}\n",
    )
    _write_source(
        tmp_path,
        "types.d.ts",
        "interface DeclaredProps {\n  title: string;\n  body: string;\n  footer: string;\n  meta: string;\n}\n",
    )
    lang = _PropsLang()
    lang.zone_map = _typescript_zone_map(tmp_path)

    issues, potentials = phases_structural_mod.phase_structural(tmp_path, lang)

    assert any(
        issue["detector"] == "props" and issue["file"] == "tests/Card.test.tsx"
        for issue in issues
    )
    assert potentials["props"] == 1


def test_phase_smells_react_denominator_sums_inspected_rule_populations(
    tmp_path: Path,
):
    """Clean TSX files measure every react rule; findings never change it."""

    lang = SimpleNamespace(zone_map=None)
    component = tmp_path / "Card.tsx"
    component.write_text(
        "import { useEffect, useState } from 'react';\n"
        "\n"
        "export function useCard() {\n"
        "  const label = 'x';\n"
        "  return { open: false, label };\n"
        "}\n"
        "\n"
        "export function Card({ title }: { title: string }) {\n"
        "  const [isOpen, setIsOpen] = useState(false);\n"
        "  const [isReady, setIsReady] = useState<boolean>(false);\n"
        "  useEffect(() => {\n"
        "    document.title = title;\n"
        "  }, [title]);\n"
        "  return <div>{isOpen}{isReady}</div>;\n"
        "}\n"
    )
    clean_issues, clean_potentials = phases_smells_mod.phase_smells(tmp_path, lang)
    assert clean_potentials["react"] == 4
    assert [i for i in clean_issues if i["detector"] == "react"] == []

    fields = ", ".join(f"f{i}" for i in range(15))
    component.write_text(
        "import { useEffect, useState } from 'react';\n"
        "\n"
        "export function useCard() {\n"
        f"  return {{ {fields} }};\n"
        "}\n"
        "\n"
        "export function Card({ title }: { title: string }) {\n"
        "  const [isOpen, setIsOpen] = useState(false);\n"
        "  const [hasError, setHasError] = useState(false);\n"
        "  const [canSubmit, setCanSubmit] = useState(false);\n"
        "  const [showModal, setShowModal] = useState(false);\n"
        "  useEffect(() => {\n"
        "    setIsOpen(true);\n"
        "  }, [title]);\n"
        "  return (\n"
        "    <AProvider>\n"
        "      <BProvider>\n"
        "        <CProvider>\n"
        "          <DProvider>\n"
        "            <EProvider>\n"
        "              <FProvider>\n"
        "                <div>{title}</div>\n"
        "              </FProvider>\n"
        "            </EProvider>\n"
        "          </DProvider>\n"
        "        </CProvider>\n"
        "      </BProvider>\n"
        "    </AProvider>\n"
        "  );\n"
        "}\n"
    )
    finding_issues, finding_potentials = phases_smells_mod.phase_smells(tmp_path, lang)
    react_issues = [i for i in finding_issues if i["detector"] == "react"]
    assert len(react_issues) == 4
    assert finding_potentials["react"] == clean_potentials["react"] == 4


def test_phase_smells_react_denominator_is_zone_scoped(
    tmp_path: Path, set_project_root
):
    """Only production TSX files contribute react candidate populations."""
    _write_source(
        tmp_path,
        "src/Card.tsx",
        "export function Card() {\n  return <div />;\n}\n",
    )
    _write_source(
        tmp_path,
        "tests/card.test.tsx",
        "import { useEffect, useState } from 'react';\n"
        "export function useTestHook() {\n  return { value: 1 };\n}\n"
        "export function TestCard() {\n"
        "  const [isOpen, setIsOpen] = useState(false);\n"
        "  useEffect(() => {\n    setIsOpen(true);\n  }, []);\n"
        "  return <div>{isOpen}</div>;\n"
        "}\n",
    )
    lang = SimpleNamespace(zone_map=_typescript_zone_map(tmp_path))

    issues, potentials = phases_smells_mod.phase_smells(tmp_path, lang)

    assert any(
        issue["detector"] == "react" and issue["file"] == "tests/card.test.tsx"
        for issue in issues
    )
    # The production file itself is the context-nesting measurement unit; the
    # test file's effect, hook, boolean-state and file units stay out.
    assert potentials["react"] == 1


def test_phase_coupling_patterns_population_is_zone_scoped(
    tmp_path: Path, set_project_root
):
    """Pattern census areas come from scored zones and eligible TS sources."""
    for area in ("editor", "viewer", "inspector", "shared", "toolbar"):
        _write_source(tmp_path, f"src/{area}/main.ts", "export const value = 1;\n")
    _write_source(
        tmp_path,
        "tests/editor/a.test.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )
    _write_source(tmp_path, "tests/viewer/b.test.ts", "export const value = 1;\n")
    _write_source(
        tmp_path,
        "src/editor/main.test.ts",
        "const a = useAutoSaveSettings<Config>();\n"
        "const b = usePersistentToolState<Config>();\n",
    )
    _write_source(tmp_path, "types/decl.d.ts", "export const value = 1;\n")
    lang = make_lang_run(get_lang("typescript"))
    lang.zone_map = _typescript_zone_map(tmp_path)

    issues, potentials = phases_coupling_mod.phase_coupling(tmp_path, lang)

    assert any(
        issue["detector"] == "patterns" and issue["file"] == "tests/editor"
        for issue in issues
    )
    assert not any(
        issue["detector"] == "patterns" and issue["file"] == "src/editor"
        for issue in issues
    )
    assert potentials["patterns"] == 5


def test_phase_coupling_passes_orphaned_options(monkeypatch, tmp_path: Path):
    captured: dict[str, object] = {}

    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.deps.build_dep_graph",
        lambda _path: {},
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.single_use.detect_single_use_abstractions",
        lambda _path, _graph, barrel_names: ([], 0),
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.coupling.detect_coupling_violations",
        lambda _path, _graph, shared_prefix, tools_prefix: (
            [],
            CouplingEdgeCounts(violating_edges=0, eligible_edges=0),
        ),
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.coupling.detect_cross_tool_imports",
        lambda _path, _graph, tools_prefix: (
            [],
            CouplingEdgeCounts(violating_edges=0, eligible_edges=0),
        ),
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.phases_coupling.make_boundary_issues",
        lambda single_entries, path, graph, lang, shared_prefix, tools_prefix: ([], 0),
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.graph.detect_cycles",
        lambda _graph: ([], 0),
    )

    def _fake_detect_orphaned_files(path, graph, extensions, options=None):
        captured["extensions"] = extensions
        captured["options"] = options
        return [], 0

    monkeypatch.setattr(
        "amussis.engine.detectors.orphaned.detect_orphaned_files",
        _fake_detect_orphaned_files,
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.facade.detect_reexport_facades",
        lambda _graph: ([], 0),
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.patterns.analysis.detect_pattern_anomalies_result",
        lambda _path, **_kwargs: SimpleNamespace(entries=[], population_size=0),
    )
    monkeypatch.setattr(
        "amussis.engine.detectors.naming.detect_naming_inconsistencies",
        lambda _path, file_finder, skip_names, skip_dirs, **_kwargs: ([], 0),
    )

    lang = _FakeCouplingLang()
    issues, potentials = phases_coupling_mod.phase_coupling(tmp_path, lang)

    assert issues == []
    assert isinstance(issues, list)

    assert isinstance(potentials, dict)
    expected_keys = {"single_use", "coupling", "cycles", "orphaned", "patterns", "naming", "facade"}
    assert set(potentials.keys()) == expected_keys
    assert "orphaned" in potentials
    assert all(isinstance(v, int) and v >= 0 for v in potentials.values())

    assert hasattr(lang, "dep_graph")
    assert lang.dep_graph == {}

    options = captured.get("options")
    assert options is not None
    assert isinstance(
        options,
        phases_coupling_mod.orphaned_detector_mod.OrphanedDetectionOptions,
    )
    assert options.extra_entry_patterns == _FakeCouplingLang.entry_patterns
    assert options.extra_barrel_names == _FakeCouplingLang.barrel_names
    assert (
        options.dynamic_import_finder
        is phases_coupling_mod.deps_detector_mod.build_dynamic_import_targets
    )
    assert (
        options.alias_resolver
        is phases_coupling_mod.deps_detector_mod.ts_alias_resolver
    )

    assert captured["extensions"] == [".ts", ".tsx"]
