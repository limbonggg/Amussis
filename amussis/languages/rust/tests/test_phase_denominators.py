"""Monotonic denominator invariants for Rust external-tool phases."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._scoring.detection import detector_pass_rate
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.rust import phases as rust_phases


def _write_rust_files(tmp_path):
    for name in ("a", "b"):
        filepath = tmp_path / "src" / f"{name}.rs"
        filepath.parent.mkdir(parents=True, exist_ok=True)
        filepath.write_text("pub fn value() {}\n", encoding="utf-8")


def _entries(count: int) -> list[dict]:
    return [
        {
            "file": "src/a.rs",
            "line": idx + 1,
            "message": f"lint {idx}",
            "detail": {"line": idx + 1},
        }
        for idx in range(count)
    ]


@pytest.mark.parametrize(
    ("phase_name", "detector", "runner_attr"),
    [
        ("tool_phase_clippy", "clippy_warning", "run_cargo_result"),
        ("tool_phase_check", "cargo_error", "_run_cargo_check_classified"),
        ("tool_phase_rustdoc", "rustdoc_warning", "run_rustdoc_result"),
    ],
)
def test_rust_tool_phase_monotonic_denominator_and_unavailable(
    tmp_path, monkeypatch, phase_name, detector, runner_attr
):
    _write_rust_files(tmp_path)
    state = {"entries": [], "status": "empty"}

    def fake_runner(*_args, **_kwargs):
        entries = state["entries"]
        return ToolRunResult(
            entries=list(entries),
            status=state["status"],
            returncode=0 if state["status"] != "error" else 101,
            error_kind="tool_failed" if state["status"] == "error" else None,
        )

    monkeypatch.setattr(rust_phases, runner_attr, fake_runner)
    phase = getattr(rust_phases, phase_name)()
    lang = SimpleNamespace(
        detector_coverage={},
        coverage_warnings=[],
        file_finder=lambda _path: ["src/a.rs", "src/b.rs"],
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        clean_issues, clean_potentials = phase.run(tmp_path, lang)
        assert clean_issues == []
        assert clean_potentials == {detector: 2}
        clean_rate = detector_pass_rate(detector, {}, clean_potentials[detector])[0]
        assert clean_rate == pytest.approx(1.0)

        rates: list[float] = []
        for count in range(1, 9):
            state.update(entries=_entries(count), status="ok")
            issues, potentials = phase.run(tmp_path, lang)
            assert potentials == {detector: 2}
            issue_map = {issue["id"]: issue for issue in issues}
            rates.append(detector_pass_rate(detector, issue_map, potentials[detector])[0])
        assert all(later <= earlier + 1e-12 for earlier, later in zip(rates, rates[1:]))

        state.update(entries=[], status="error")
        error_issues, error_potentials = phase.run(tmp_path, lang)
        assert error_issues == []
        assert error_potentials == {}
        assert lang.detector_coverage[detector]["status"] == "reduced"


def test_rust_clippy_pedantic_remains_zero_weight_with_measured_files(
    tmp_path, monkeypatch
):
    _write_rust_files(tmp_path)

    def fake_runner(*_args, **_kwargs):
        return ToolRunResult(entries=_entries(3), status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_runner)
    lang = SimpleNamespace(
        detector_coverage={},
        coverage_warnings=[],
        file_finder=lambda _path: ["src/a.rs", "src/b.rs"],
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = rust_phases.tool_phase_clippy_pedantic().run(
            tmp_path, lang
        )
    assert len(issues) == 3
    assert potentials == {}
