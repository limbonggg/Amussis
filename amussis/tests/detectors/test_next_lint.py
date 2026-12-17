"""Tests for the Next.js ESLint parser + tool-phase integration."""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.languages._framework.frameworks import phases as framework_phases
from amussis.languages._framework.frameworks.specs import nextjs as nextjs_spec
from amussis.languages._framework.frameworks.specs.nextjs import NEXTJS_SPEC
from amussis.languages._framework.generic_parts import tool_runner as tool_runner_mod
from amussis.languages._framework.generic_parts.parsers import (
    ToolParserError,
    parse_next_lint,
)
from amussis.languages._framework.generic_support.core import make_tool_phase


def test_nextjs_lint_tool_has_legacy_default_and_version_resolver():
    lint = next(tool for tool in NEXTJS_SPEC.tools if tool.id == "next_lint")

    assert lint.label == "Next.js lint"
    assert lint.cmd == "npx --no-install next lint --format json"
    assert lint.cmd_resolver is nextjs_spec._next_lint_command
    assert lint.accepted_exit_codes == (0, 1)


@pytest.mark.parametrize(
    ("version", "install_root", "expected_command"),
    [
        (
            "16.0.0",
            "node_modules/next",
            'npx --no-install eslint "**/*.{js,jsx,ts,tsx}" --format json',
        ),
        (
            "15.5.0",
            "packages/web/node_modules/next",
            "npx --no-install next lint --format json",
        ),
    ],
)
def test_next_lint_phase_resolves_installed_version_and_hoisted_dependency(
    monkeypatch, tmp_path, version, install_root, expected_command
):
    project_root = tmp_path / "packages" / "web"
    project_root.mkdir(parents=True)
    (project_root / "package.json").write_text('{"dependencies":{"next":"*"}}')
    (project_root / "app").mkdir()
    package_file = tmp_path / install_root / "package.json"
    package_file.parent.mkdir(parents=True)
    package_file.write_text(json.dumps({"version": version}))
    calls = []

    capabilities_seen = []
    accepted_seen = []

    def fake_make_tool_phase(
        label,
        command,
        _fmt,
        tool_id,
        _tier,
        *,
        confidence="medium",
        capabilities=None,
        accepted_exit_codes=None,
    ):
        capabilities_seen.append(capabilities)
        accepted_seen.append(accepted_exit_codes)
        return SimpleNamespace(
            label=label,
            slow=False,
            detector_ids=(tool_id,),
            tool_capabilities=(
                tuple(capabilities)
                if isinstance(capabilities, (list, tuple, set, frozenset))
                else None
            ),
            run=lambda root, lang: (calls.append((command, root)) or ([], {})),
        )

    monkeypatch.setattr(framework_phases, "make_tool_phase", fake_make_tool_phase)
    tool = next(tool for tool in NEXTJS_SPEC.tools if tool.id == "next_lint")
    phase = framework_phases._framework_tool_phase(NEXTJS_SPEC, tool)

    assert phase.detector_ids == ("next_lint",)
    assert phase.tool_capabilities == tool.capabilities
    assert capabilities_seen and all(
        seen == tool.capabilities for seen in capabilities_seen
    )
    assert accepted_seen and all(
        seen == tool.accepted_exit_codes for seen in accepted_seen
    )
    assert phase.run(project_root, SimpleNamespace()) == ([], {})
    assert calls == [(expected_command, project_root.resolve())]


def test_next_lint_command_unknown_version_uses_legacy_command(tmp_path):
    resolver = nextjs_spec._next_lint_command
    package_file = tmp_path / "node_modules" / "next" / "package.json"
    package_file.parent.mkdir(parents=True)
    package_file.write_text('{"version":"unknown"}')

    assert resolver(tmp_path) is None


def test_parse_next_lint_aggregates_per_file_and_relativizes_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    scan_path = tmp_path / "apps" / "web"
    scan_path.mkdir(parents=True, exist_ok=True)

    payload = [
        {
            "filePath": str(tmp_path / "app" / "page.tsx"),
            "messages": [
                {
                    "line": 10,
                    "column": 2,
                    "ruleId": "rule-a",
                    "message": "Bad thing",
                    "severity": 2,
                },
                {
                    "line": 11,
                    "column": 1,
                    "ruleId": "rule-b",
                    "message": "Another thing",
                    "severity": 1,
                },
            ],
        },
        {
            "filePath": "relative.js",
            "messages": [{"line": 0, "message": "Line defaults to 1", "severity": 1}],
        },
        {"filePath": "empty.js", "messages": []},
    ]

    raw = "eslint noise\n" + json.dumps(payload) + "\nmore noise"
    entries, meta = parse_next_lint(raw, scan_path)
    assert meta == {"potential": 3}
    assert len(entries) == 2

    first = next(e for e in entries if e["file"] == "app/page.tsx")
    assert first["line"] == 10
    assert first["id"] == "lint"
    assert first["message"].startswith("Next.js ESLint: Bad thing")
    assert first["detail"]["count"] == 2
    assert len(first["detail"]["messages"]) == 2

    second = next(e for e in entries if e["file"] == "apps/web/relative.js")
    assert second["line"] == 1
    assert second["id"] == "lint"
    assert second["message"].startswith("Next.js ESLint: Line defaults to 1")
    assert second["detail"]["count"] == 1

def test_parse_next_lint_raises_on_missing_json_array(tmp_path):
    with pytest.raises(ToolParserError):
        parse_next_lint("not json output", tmp_path)


def test_next_lint_tool_phase_emits_issues_and_potential(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    scan_path = tmp_path / "apps" / "web"
    scan_path.mkdir(parents=True, exist_ok=True)

    payload = [
        {"filePath": "a.js", "messages": [{"line": 3, "message": "x", "severity": 1}]},
        {"filePath": "b.js", "messages": []},
    ]
    output = json.dumps(payload)

    def fake_run(argv, *, shell, cwd, capture_output, text, timeout, **_kwargs):
        assert shell is False
        assert capture_output is True
        assert text is True
        assert timeout == 120
        assert Path(cwd).resolve() == scan_path.resolve()
        return subprocess.CompletedProcess(argv, 0, stdout=output, stderr="")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)

    phase = make_tool_phase(
        "Next.js lint",
        "npx --no-install next lint --format json",
        "next_lint",
        "next_lint",
        2,
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    issues, signals = phase.run(scan_path, lang)
    assert signals == {"next_lint": 2}
    assert len(issues) == 1
    assert issues[0]["detector"] == "next_lint"
    assert issues[0]["file"] == "apps/web/a.js"
    assert issues[0]["tier"] == 2
    assert issues[0]["detail"]["count"] == 1


@pytest.mark.parametrize(
    ("returncode", "reduced"),
    [(1, False), (2, True)],
)
def test_next_lint_framework_phase_uses_accepted_exit_codes(
    monkeypatch, tmp_path, set_project_root, returncode, reduced
):
    (tmp_path / "package.json").write_text('{"dependencies":{"next":"15.5.0"}}')
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "export default function Page(){return null}\n"
    )
    payload = [
        {
            "filePath": str(tmp_path / "app" / "page.tsx"),
            "messages": [{"line": 3, "message": "x", "severity": 2}],
        }
    ]
    output = json.dumps(payload)

    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, returncode, stdout=output, stderr="")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/npx"
    )
    tool = next(tool for tool in NEXTJS_SPEC.tools if tool.id == "next_lint")
    phase = framework_phases._framework_tool_phase(NEXTJS_SPEC, tool)
    lang = SimpleNamespace(
        detector_coverage={}, coverage_warnings=[], runtime_cache={}
    )

    issues, signals = phase.run(tmp_path, lang)

    assert len(issues) == 1
    assert signals == {"next_lint": 1}
    if reduced:
        assert lang.detector_coverage["next_lint"]["status"] == "reduced"
        assert lang.detector_coverage["next_lint"]["reason"] == "tool_failed"
    else:
        assert lang.detector_coverage == {}
        assert lang.coverage_warnings == []


def test_next_lint_tool_phase_reports_potential_when_clean(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    scan_path = tmp_path / "apps" / "web"
    scan_path.mkdir(parents=True, exist_ok=True)

    payload = [{"filePath": "a.js", "messages": []}]
    output = json.dumps(payload)

    def fake_run(argv, *, shell, cwd, capture_output, text, timeout, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=output, stderr="")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)

    phase = make_tool_phase(
        "Next.js lint",
        "npx --no-install next lint --format json",
        "next_lint",
        "next_lint",
        2,
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    issues, signals = phase.run(scan_path, lang)
    assert issues == []
    assert signals == {"next_lint": 1}


def test_next_lint_tool_phase_records_coverage_warning_on_tool_missing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def fake_run(*_args, **_kwargs):
        raise FileNotFoundError("missing tool")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)

    phase = make_tool_phase(
        "Next.js lint",
        "npx --no-install next lint --format json",
        "next_lint",
        "next_lint",
        2,
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    issues, signals = phase.run(tmp_path, lang)
    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["next_lint"]["reason"] == "tool_not_found"
    assert lang.coverage_warnings and lang.coverage_warnings[0]["detector"] == "next_lint"


def test_present_nextjs_tool_phase_keeps_reduced_coverage_on_tool_failure(
    monkeypatch, tmp_path, set_project_root
):
    (tmp_path / "package.json").write_text('{"dependencies":{"next":"15.5.0"}}')
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "page.tsx").write_text(
        "export default function Page(){return null}\n"
    )

    def fake_run(*_args, **_kwargs):
        raise FileNotFoundError("missing tool")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/npx"
    )
    tool = next(tool for tool in NEXTJS_SPEC.tools if tool.id == "next_lint")
    phase = framework_phases._framework_tool_phase(NEXTJS_SPEC, tool)
    lang = SimpleNamespace(
        detector_coverage={}, coverage_warnings=[], runtime_cache={}
    )

    issues, signals = phase.run(tmp_path, lang)

    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["next_lint"]["status"] == "reduced"
    assert lang.detector_coverage["next_lint"]["reason"] == "tool_not_found"


def test_next_lint_tool_phase_records_coverage_warning_on_parser_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def fake_run(argv, *, shell, cwd, capture_output, text, timeout, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout="not json", stderr="")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)

    phase = make_tool_phase(
        "Next.js lint",
        "npx --no-install next lint --format json",
        "next_lint",
        "next_lint",
        2,
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    issues, signals = phase.run(tmp_path, lang)
    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["next_lint"]["reason"] == "parser_error"
    assert lang.coverage_warnings and lang.coverage_warnings[0]["detector"] == "next_lint"


def test_tool_phase_drops_findings_in_excluded_paths(monkeypatch, tmp_path):
    """External tools walk the tree themselves; excluded paths must not leak in."""
    import amussis.languages._framework.generic_parts.tool_exclusions as exclusions_mod
    import amussis.languages._framework.generic_parts.tool_factories as factories_mod
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult

    monkeypatch.chdir(tmp_path)
    entries = [
        {"file": "src/a.kt", "line": 1, "message": "kept"},
        {"file": str(tmp_path / ".claude" / "worktrees" / "x" / "src" / "a.kt"), "line": 1, "message": "worktree"},
        {"file": "app/build/generated/b.kt", "line": 2, "message": "build output"},
        {"file": "vendor/c.kt", "line": 3, "message": "language exclusion"},
    ]
    seen_capabilities = []

    def _fake_run(cmd, path, parser, *, capabilities=None):
        seen_capabilities.append(capabilities)
        return ToolRunResult(entries=list(entries), status="ok")

    monkeypatch.setattr(factories_mod, "run_tool_result", _fake_run)
    monkeypatch.setattr(
        exclusions_mod, "get_exclusions", lambda: (".claude/worktrees",)
    )

    phase = make_tool_phase(
        "lint", "lint", "gnu", "lint_id", 2,
        file_finder=lambda _root: ["src/a.kt"],
    )
    lang = SimpleNamespace(
        detector_coverage={},
        coverage_warnings=[],
        exclusions=["vendor"],
        file_finder=lambda _root: ["src/a.kt"],
    )
    issues, signals = phase.run(tmp_path, lang)

    assert seen_capabilities == [None]
    assert [issue["summary"] for issue in issues] == ["kept"]
    assert signals == {"lint_id": 1}
