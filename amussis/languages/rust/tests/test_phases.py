"""Tests for Rust detector phases."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.discovery.paths import get_area
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.detectors.complexity import detect_complexity
from amussis.languages.rust.phases import RUST_COMPLEXITY_SIGNALS, phase_coupling


def _write(tmp_path: Path, relpath: str, content: str) -> None:
    path = tmp_path / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


@pytest.mark.parametrize(
    "source",
    [
        """fn compare(expected: u64, expected_count: u64) -> bool {
    let expected_next = expected + 1;
    let expectation = expected_count + 1;
    let unwrapped_value = expectation;
    expected_next == unwrapped_value
}""",
        """fn fallback(value: Option<u64>) {
    let _ = value.unwrap_or(0);
    let _ = value.unwrap_or_default();
    let _ = value.unwrap_or_else(|| 0);
    let _ = value.unwrap_or(1);
    let _ = value.unwrap_or_default();
}""",
    ],
)
def test_rust_complexity_ignores_identifier_prefixes_and_safe_fallbacks(tmp_path, source):
    _write(tmp_path, "src/lib.rs", source)
    signals = [s for s in RUST_COMPLEXITY_SIGNALS if s.name == "error branching"]
    entries, total = detect_complexity(
        tmp_path,
        signals=signals,
        file_finder=lambda root: [str(root / "src/lib.rs")],
        threshold=1,
        min_loc=0,
    )
    assert total == 1
    assert entries == []


@pytest.mark.parametrize(
    "call",
    [
        "value.unwrap();",
        "value.unwrap_err();",
        'value.expect ("message");',
        'value.expect_err\n("message");',
        'panic! { "message" };',
        'todo!["message"];',
        'unimplemented!("message");',
    ],
)
def test_rust_complexity_preserves_panicking_call_detection(tmp_path, call):
    _write(tmp_path, "src/lib.rs", "fn sample() {\n" + "\n".join([call] * 5) + "\n}")
    signals = [s for s in RUST_COMPLEXITY_SIGNALS if s.name == "error branching"]
    entries, _ = detect_complexity(
        tmp_path,
        signals=signals,
        file_finder=lambda root: [str(root / "src/lib.rs")],
        threshold=1,
        min_loc=0,
    )
    assert len(entries) == 1
    assert entries[0]["signals"] == ["5 error branching"]
    assert entries[0]["score"] == 2


def test_phase_coupling_does_not_emit_cycles_for_rust_sibling_uses(tmp_path):
    from amussis.engine._state.merge import MergeScanOptions, merge_scan
    from amussis.languages.rust import RustConfig
    from amussis.state_io import empty_state

    _write(tmp_path, "Cargo.toml", "[package]\nname = 'demo-app'\nversion = '0.1.0'\n")
    _write(tmp_path, "src/main.rs", "mod foo;\nmod bar;\nfn main() {}\n")
    _write(tmp_path, "src/foo.rs", "use crate::bar::Bar;\npub struct Foo;\n")
    _write(tmp_path, "src/bar.rs", "use crate::foo::Foo;\npub struct Bar;\n")

    lang = SimpleNamespace(
        barrel_names={"lib.rs"},
        dep_graph=None,
        entry_patterns=["src/main.rs"],
        extensions=[".rs"],
        get_area=get_area,
        zone_map=None,
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = phase_coupling(tmp_path, lang)

    assert [issue for issue in issues if issue["detector"] == "cycles"] == []
    assert "cycles" not in potentials
    assert set(potentials) == {"single_use", "orphaned"}

    coupling = next(
        phase for phase in RustConfig().phases if phase.label == "Coupling + orphaned"
    )
    assert "cycles" not in coupling.detector_ids
    state = empty_state()
    merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="rust",
            scan_path=".",
            potentials=potentials,
            declared_detectors=frozenset(coupling.detector_ids),
        ),
    )
    assert "cycles" not in state["potentials"]["rust"]

def test_clippy_phase_preserves_entry_detail(tmp_path, monkeypatch):
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    detail = {
        "line": 3,
        "column": 43,
        "code": "clippy::doc_markdown",
        "kind": "doc_markdown",
        "snippet": "//! are UUIDv7 (time-ordered).",
        "suggestion": "try: `UUIDv7`",
    }
    entry = {
        "file": "src/lib.rs",
        "line": 3,
        "message": "[clippy::doc_markdown] warning: missing backticks",
        "detail": detail,
    }

    def fake_run_cargo_result(command, path, parser):
        return ToolRunResult(entries=[entry], status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_run_cargo_result)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, counts = rust_phases.tool_phase_clippy().run(
            tmp_path, SimpleNamespace(file_finder=lambda _p: ["src/lib.rs"])
        )

    assert counts == {"clippy_warning": 1}
    assert issues[0]["detail"] == detail

def test_clippy_phase_same_line_entries_get_distinct_ids(tmp_path, monkeypatch):
    """§1: two same-line diagnostics must not collapse (factory name)."""
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    entries = [
        {"file": "src/lib.rs", "line": 10, "message": "a",
         "detail": {"line": 10, "column": 3, "code": "clippy::x", "kind": "x"}},
        {"file": "src/lib.rs", "line": 10, "message": "b",
         "detail": {"line": 10, "column": 20, "code": "clippy::y", "kind": "y"}},
    ]

    def fake_run(command, path, parser):
        return ToolRunResult(entries=entries, status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_run)
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, counts = rust_phases.tool_phase_clippy().run(
            tmp_path, SimpleNamespace(file_finder=lambda _p: ["src/lib.rs"])
        )
    assert counts == {"clippy_warning": 1}
    assert len({i["id"] for i in issues}) == 2


def test_cargo_error_tier_matches_registry_meta(tmp_path, monkeypatch):
    """§2: phase tier and catalog tier agree (2, not 3-vs-2)."""
    from amussis.base.registry import DETECTORS
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    monkeypatch.setattr(
        rust_phases, "_run_cargo_check_classified",
        lambda path: ToolRunResult(
            entries=[{"file": "src/lib.rs", "line": 1, "message": "err",
                      "detail": {"line": 1}, "id": "E0@1:1"}],
            status="ok", returncode=0),
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, _ = rust_phases.tool_phase_check().run(tmp_path, SimpleNamespace())
    assert issues[0]["tier"] == DETECTORS["cargo_error"].tier == 2


def test_feature_union_only_entries_file_at_lower_tier(tmp_path, monkeypatch):
    """§6: entries vanishing without --all-features flag + tier 4."""
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    primary = ToolRunResult(
        entries=[{"file": "src/lib.rs", "line": 5, "message": "err",
                  "detail": {"line": 5}, "id": "E0@5:1"}],
        status="ok", returncode=0)
    second = ToolRunResult(entries=[], status="empty", returncode=0)
    calls = iter([primary, second])
    monkeypatch.setattr(rust_phases, "run_cargo_result", lambda *a, **k: next(calls))
    result = rust_phases._run_cargo_check_classified(tmp_path)
    assert result.entries[0]["detail"]["feature_union_only"] is True


def test_pedantic_backlog_phase_publishes_no_potential(tmp_path, monkeypatch):
    """Backlog detector is zero-weight (no potential, tier 4)."""
    from amussis.base.registry import DETECTORS
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    def fake_run(command, path, parser):
        return ToolRunResult(
            entries=[{"file": "src/lib.rs", "line": 1, "message": "pedantic hit",
                      "detail": {"line": 1, "kind": "doc_markdown"}}],
            status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_run)
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, counts = rust_phases.tool_phase_clippy_pedantic().run(
            tmp_path, SimpleNamespace())
    assert counts == {}
    assert issues[0]["tier"] == 4 == DETECTORS["clippy_pedantic"].tier


def test_clippy_phase_keeps_workspace_facts_as_distinct_items(tmp_path, monkeypatch):
    """Reattributed workspace lints share file:line; the parser's per-fact
    entry id must keep them as separate work items (not one collapsed id)."""
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.rust import phases as rust_phases

    def workspace_entry(file: str, code: str, fact: str) -> dict:
        return {
            "file": file,
            "line": 1,
            "message": f"[{code}] warning: fact {fact}",
            "id": f"{code}::{fact}",
            "detail": {
                "line": 1,
                "column": 1,
                "code": code,
                "kind": code.removeprefix("clippy::"),
                "fact": fact,
            },
        }

    entries = [
        workspace_entry(
            "crates/config/Cargo.toml", "clippy::cargo_common_metadata", "categories"
        ),
        workspace_entry(
            "crates/config/Cargo.toml", "clippy::cargo_common_metadata", "description"
        ),
        workspace_entry("Cargo.toml", "clippy::multiple_crate_versions", "syn"),
        workspace_entry(
            "Cargo.toml", "clippy::multiple_crate_versions", "windows-sys"
        ),
    ]

    def fake_run_cargo_result(command, path, parser):
        return ToolRunResult(entries=entries, status="ok", returncode=0)

    monkeypatch.setattr(rust_phases, "run_cargo_result", fake_run_cargo_result)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, counts = rust_phases.tool_phase_clippy().run(
            tmp_path, SimpleNamespace(file_finder=lambda _p: ["src/lib.rs"])
        )

    assert counts == {"clippy_warning": 1}
    assert [issue["detail"]["fact"] for issue in issues] == [
        "categories",
        "description",
        "syn",
        "windows-sys",
    ]
    assert len({issue["id"] for issue in issues}) == 4
