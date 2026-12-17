"""Declared coverage for framework phases in TypeScript/JavaScript scans.

A framework that detection proves absent must not leave its declared detector
unaccounted for: the phase publishes a measured zero. A framework that is
present but whose tool/scanner cannot run must keep degrading coverage instead
of fabricating a clean denominator. Detection-only specs (astro/svelte/vue)
contribute no detector phases at all, while still advertising their source
extensions.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.scan.coverage import (
    declared_detector_ids,
    persist_scan_coverage,
    reduced_detector_ids,
)
from amussis.engine._scoring.certification_evidence import (
    coverage_incomplete_details,
    declared_detectors,
)
from amussis.engine._scoring.potential_records import build_score_evidence
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine.scan import PlanScanOptions, generate_issues
from amussis.engine.state_api import evaluate_certification
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.frameworks.detection import (
    detect_ecosystem_frameworks,
)
from amussis.languages._framework.frameworks.phases import (
    _framework_smells_phase,
    framework_phases,
)
from amussis.languages._framework.frameworks.specs.nextjs import NEXTJS_SPEC
from amussis.languages._framework.frameworks.types import ScannerRule
from amussis.languages._framework.generic_parts import tool_runner as tool_runner_mod
from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.state_io import empty_state

_COVERAGE_CODES = {
    "coverage_incomplete",
    "coverage_reduced",
    "incomplete_detector_evidence",
}


def _typescript_scan_config() -> tuple[TypeScriptConfig, set[str]]:
    """Keep real framework phases; stub every other phase with its measured ids."""
    cfg = TypeScriptConfig()
    fw_phases = framework_phases("typescript")
    framework_labels = {phase.label for phase in fw_phases}
    framework_ids = {phase.detector_ids[0] for phase in fw_phases}
    phases: list[DetectorPhase] = []
    for phase in cfg.phases:
        if phase.label in framework_labels:
            phases.append(phase)
            continue

        def _stub(
            _path: Path,
            _lang: object,
            ids: tuple[str, ...] = tuple(phase.detector_ids),
        ) -> tuple[list[dict], dict[str, int]]:
            return [], {detector: 1 for detector in ids}

        phases.append(
            DetectorPhase(
                phase.label,
                _stub,
                slow=phase.slow,
                detector_ids=phase.detector_ids,
            )
        )
    cfg.phases = phases
    return cfg, framework_ids


def _write_non_next(root: Path) -> None:
    (root / "package.json").write_text(
        json.dumps({"dependencies": {"react": "18.3.0"}}), encoding="utf-8"
    )
    (root / "src").mkdir()
    (root / "src" / "index.ts").write_text("export const x = 1;\n", encoding="utf-8")


def _write_next(root: Path) -> None:
    (root / "package.json").write_text(
        json.dumps({"dependencies": {"next": "15.5.0"}}), encoding="utf-8"
    )
    (root / "app").mkdir()
    (root / "app" / "page.tsx").write_text(
        "export default function Page() { return null; }\n", encoding="utf-8"
    )


def _run_typescript_scan(root: Path):
    cfg, framework_ids = _typescript_scan_config()
    lang = make_lang_run(cfg)
    issues, potentials = generate_issues(
        root,
        lang=lang,
        options=PlanScanOptions(include_slow=True, profile="full"),
    )
    declared = declared_detector_ids(lang, include_slow=True, profile="full")
    reduced = reduced_detector_ids(lang)
    state = empty_state()
    persist_scan_coverage(state, lang)
    merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="typescript",
            scan_path=".",
            potentials=potentials,
            declared_detectors=declared,
            unconfirmed_detectors=reduced,
            include_slow=True,
        ),
    )
    evidence = build_score_evidence(state["potentials"], declared_detectors(state))
    return framework_ids, lang, potentials, declared, state, evidence


def test_non_next_typescript_scan_reports_complete_declared_coverage(
    tmp_path: Path, set_project_root
) -> None:
    _write_non_next(tmp_path)

    framework_ids, _lang, potentials, declared, state, evidence = (
        _run_typescript_scan(tmp_path)
    )

    assert framework_ids == {"nextjs", "next_lint"}
    assert not ({"astro", "svelte", "vue"} & declared)
    assert {"nextjs", "next_lint"} <= declared
    assert potentials["nextjs"] == 0
    assert potentials["next_lint"] == 0
    assert evidence["coverage"] == 1.0
    assert coverage_incomplete_details(evidence)["missing_detectors"] == []
    assert state["scan_coverage"]["typescript"]["status"] == "full"
    assert state["scan_coverage"]["typescript"]["detectors"] == {}
    codes = {
        blocker["code"]
        for blocker in evaluate_certification(
            state, policy="mechanical-only"
        ).certification["blockers"]
    }
    assert not (codes & _COVERAGE_CODES)


def test_present_next_failing_tool_degrades_declared_coverage(
    tmp_path: Path, set_project_root, monkeypatch
) -> None:
    _write_next(tmp_path)

    def failing_run(_argv, **_kwargs):
        raise FileNotFoundError("npx not installed")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", failing_run)
    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/npx"
    )

    framework_ids, lang, potentials, declared, state, evidence = (
        _run_typescript_scan(tmp_path)
    )

    assert framework_ids == {"nextjs", "next_lint"}
    assert not ({"astro", "svelte", "vue"} & declared)
    assert declared >= {"nextjs", "next_lint"}
    assert potentials["nextjs"] > 0
    assert "next_lint" not in potentials
    assert reduced_detector_ids(lang) == frozenset({"next_lint"})
    assert lang.detector_coverage["next_lint"]["status"] == "reduced"
    assert evidence["coverage"] < 1.0
    assert coverage_incomplete_details(evidence)["missing_detectors"] == [
        "next_lint"
    ]
    assert state["scan_coverage"]["typescript"]["status"] == "reduced"
    assert "next_lint" in state["scan_coverage"]["typescript"]["detectors"]
    codes = {
        blocker["code"]
        for blocker in evaluate_certification(
            state, policy="mechanical-only"
        ).certification["blockers"]
    }
    assert {"coverage_incomplete", "coverage_reduced"} <= codes


@pytest.mark.parametrize(
    "manifest",
    [
        "{not-json",
        "[]",
        '{"dependencies": ["next"]}',
    ],
)
def test_unreadable_manifest_keeps_framework_coverage_reduced(
    tmp_path: Path, set_project_root, manifest: str
) -> None:
    _write_non_next(tmp_path)
    (tmp_path / "package.json").write_text(manifest, encoding="utf-8")

    framework_ids, lang, potentials, declared, state, evidence = (
        _run_typescript_scan(tmp_path)
    )

    assert framework_ids == {"nextjs", "next_lint"}
    assert not ({"astro", "svelte", "vue"} & declared)
    assert {"nextjs", "next_lint"} <= declared
    assert "nextjs" not in potentials
    assert "next_lint" not in potentials
    assert reduced_detector_ids(lang) == frozenset({"nextjs", "next_lint"})
    assert lang.detector_coverage["nextjs"]["reason"] == "manifest_unreadable"
    assert lang.detector_coverage["next_lint"]["reason"] == "manifest_unreadable"
    assert evidence["coverage"] < 1.0
    assert set(coverage_incomplete_details(evidence)["missing_detectors"]) == {
        "nextjs",
        "next_lint",
    }
    assert state["scan_coverage"]["typescript"]["status"] == "reduced"
    assert {"nextjs", "next_lint"} <= set(
        state["scan_coverage"]["typescript"]["detectors"]
    )
    codes = {
        blocker["code"]
        for blocker in evaluate_certification(
            state, policy="mechanical-only"
        ).certification["blockers"]
    }
    assert codes & _COVERAGE_CODES


def test_detection_only_framework_specs_still_detect_without_phases(
    tmp_path: Path, set_project_root
) -> None:
    (tmp_path / "package.json").write_text(
        '{"dependencies": {"svelte": "5.0.0"}}', encoding="utf-8"
    )

    detection = detect_ecosystem_frameworks(
        tmp_path, SimpleNamespace(runtime_cache={}), "node"
    )

    assert "svelte" in detection.present
    assert all(
        phase.detector_ids[0] not in {"astro", "svelte", "vue"}
        for phase in framework_phases("typescript")
    )


def test_present_framework_missing_scanner_capability_stays_reduced(
    tmp_path: Path, set_project_root
) -> None:
    _write_next(tmp_path)
    spec = replace(
        NEXTJS_SPEC,
        scanners=(
            ScannerRule(
                id="needs_file_finder",
                requires=("file_finder",),
                scan=lambda _root, _lang: ([], 7),
                issue_factory=lambda entry: entry,
            ),
        ),
    )
    phase = _framework_smells_phase(spec)
    lang = SimpleNamespace(
        runtime_cache={},
        detector_coverage={},
        coverage_warnings=[],
        zone_map=None,
        dep_graph=None,
        file_finder=None,
    )

    issues, potentials = phase.run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    assert lang.detector_coverage["nextjs"]["status"] == "reduced"
    assert lang.detector_coverage["nextjs"]["reason"] == "missing_capability"
