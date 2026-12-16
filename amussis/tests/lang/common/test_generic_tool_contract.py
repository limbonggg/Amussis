"""Contract and invariant tests for generic external-tool plumbing."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.base.registry import DetectorMeta, register_detector, unregister_detector
from amussis.engine._scoring.detection import detector_pass_rate
from amussis.languages._framework.generic_parts import (
    tool_argv as shared_tool_argv,
)
from amussis.languages._framework.generic_parts import (
    tool_runner as tool_runner_mod,
)
from amussis.languages._framework.generic_parts.parsers import parse_gnu
from amussis.languages._framework.generic_parts.tool_factories import (
    make_detect_fn,
    make_generic_fixer,
    make_tool_phase,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    ToolRunResult,
    run_tool_result,
)

_PROP_DETECTOR = "test_generic_contract_prop"


@pytest.fixture
def prop_detector():
    register_detector(
        DetectorMeta(
            name=_PROP_DETECTOR,
            display="Contract probe",
            dimension="Code quality",
            action_type="manual_fix",
            guidance="probe",
            tier=2,
            file_based=True,
        )
    )
    try:
        yield _PROP_DETECTOR
    finally:
        unregister_detector(_PROP_DETECTOR)


def _phase_finding_run(
    monkeypatch,
    tmp_path: Path,
    detector: str,
    *,
    output: str,
    file_finder=None,
    accepted_exit_codes=(),
    target_files: bool = False,
    cmd: str = "/bin/true lint",
    returncode: int = 0,
    executable: str = "/usr/bin/true",
):
    captured: list = []

    def fake_run(argv, **_kwargs):
        captured.append(argv)
        return subprocess.CompletedProcess(argv, returncode, stdout=output, stderr="")

    monkeypatch.setattr(tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: executable)
    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    phase = make_tool_phase(
        "probe lint",
        cmd,
        "gnu",
        detector,
        2,
        capabilities=(),
        file_finder=file_finder,
        target_files=target_files,
        accepted_exit_codes=accepted_exit_codes,
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)
    return issues, potentials, lang, captured


def test_clean_tool_votes_one_hundred_percent_with_positive_denominator(
    tmp_path, monkeypatch, prop_detector
):
    files = ["src/a.x", "src/b.x", "src/c.x"]
    issues, potentials, _lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output="",
        file_finder=lambda _path: files,
    )
    assert issues == []
    assert potentials == {prop_detector: len(files)}
    pass_rate, failing, weighted = detector_pass_rate(
        prop_detector, {}, potentials[prop_detector]
    )
    assert pass_rate == pytest.approx(1.0)
    assert failing == 0 and weighted == 0.0


def test_adding_findings_never_increases_pass_rate(
    tmp_path, monkeypatch, prop_detector
):
    files = [f"src/f{idx}.x" for idx in range(5)]
    rates: list[float] = []
    potentials: list[int] = []
    for count in range(0, 13):
        # Concentrate findings on one file, then spill to another and outside
        # the measured set; adding diagnostics can only lower the pass rate.
        lines = []
        for idx in range(count):
            target = files[0] if idx < 6 else files[1] if idx < 10 else "vendor/out.x"
            lines.append(f"{target}:{idx + 1}: finding {idx}")
        issues, phase_potentials, _lang, _calls = _phase_finding_run(
            monkeypatch,
            tmp_path,
            prop_detector,
            output="\n".join(lines),
            file_finder=lambda _path: files,
        )
        assert phase_potentials == {prop_detector: len(files)}
        potentials.append(phase_potentials[prop_detector])
        issue_map = {issue["id"]: issue for issue in issues}
        rate, _failing, weighted = detector_pass_rate(
            prop_detector, issue_map, phase_potentials[prop_detector]
        )
        assert 0.0 <= rate <= 1.0
        assert weighted >= 0.0
        rates.append(rate)
    assert rates[0] == pytest.approx(1.0)
    for earlier, later in zip(rates, rates[1:]):
        assert later <= earlier + 1e-12
    assert rates[1] < rates[0]
    assert rates[-1] >= 0.0
    assert all(potential == len(files) for potential in potentials)


def test_measured_denominator_excludes_non_scored_zones(
    tmp_path, monkeypatch, prop_detector
):
    from amussis.engine.contracts.zones import FileZoneMap
    from amussis.languages._framework.generic_support.capabilities import (
        generic_zone_rules,
    )

    files = ["pkg/src/a.py", "tests/test_a.py", "vendor/lib.py"]
    zone_map = FileZoneMap(
        files, generic_zone_rules([".py"]), rel_fn=lambda path: path
    )
    issues, potentials, _lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output="",
        file_finder=lambda _path: files,
    )
    # Re-run with the zone map attached to the language runtime.
    monkeypatch.setattr(tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/true")
    phase = make_tool_phase(
        "probe lint",
        "/bin/true lint",
        "gnu",
        prop_detector,
        2,
        capabilities=(),
        file_finder=lambda _path: files,
    )
    lang = SimpleNamespace(
        detector_coverage={}, coverage_warnings=[], zone_map=zone_map
    )
    monkeypatch.setattr(
        tool_runner_mod,
        "run_bounded",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    clean_issues, clean_potentials = phase.run(tmp_path, lang)
    assert clean_issues == [] and issues == []
    assert clean_potentials == {prop_detector: 1}
    assert potentials == {prop_detector: len(files)}


def test_unavailable_tool_publishes_reduced_coverage_not_clean(
    tmp_path, monkeypatch, prop_detector
):
    monkeypatch.setattr(tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: None)
    phase = make_tool_phase(
        "probe lint",
        "nonexistent_tool_xyz_123",
        "gnu",
        prop_detector,
        2,
        capabilities=(),
        file_finder=lambda _path: ["src/a.x"],
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)
    assert issues == []
    assert potentials == {}
    assert lang.detector_coverage[prop_detector]["status"] == "reduced"
    assert lang.detector_coverage[prop_detector]["reason"] == "tool_not_found"


def test_target_files_uses_literal_absolute_argv_without_shell(tmp_path, monkeypatch):
    hostile = tmp_path / "x&calc.sh"
    plain = tmp_path / "ok.sh"
    hostile.write_text("echo hi\n", encoding="utf-8")
    plain.write_text("echo ok\n", encoding="utf-8")
    captured: list = []

    def fake_run(argv, **_kwargs):
        captured.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, stdout='{"comments": []}', stderr=""
        )

    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/shellcheck"
    )
    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    phase = make_tool_phase(
        "shellcheck",
        "shellcheck --format=json1",
        "shellcheck",
        "test_shellcheck_contract",
        2,
        capabilities=(),
        target_files=True,
        accepted_exit_codes=(0, 1),
        file_finder=lambda _root: [hostile.name, plain.name],
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)

    assert issues == []
    assert potentials == {"test_shellcheck_contract": 2}
    assert captured
    argv = captured[0]
    assert isinstance(argv, list)
    assert argv[:2] == ["/usr/bin/shellcheck", "--format=json1"]
    assert argv[2:] == sorted(
        [str(hostile.resolve()), str(plain.resolve())], key=str
    )
    assert hostile.name in [Path(arg).name for arg in argv[2:]]


def test_target_files_with_shell_syntax_is_refused_without_spawn(
    tmp_path, monkeypatch
):
    def boom(*_args, **_kwargs):
        raise AssertionError("unsafe target_files command must not spawn")

    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/shellcheck"
    )
    monkeypatch.setattr(tool_runner_mod, "run_bounded", boom)
    phase = make_tool_phase(
        "shellcheck",
        "shellcheck --format=json1 . | cat",
        "shellcheck",
        "test_shellcheck_unsafe",
        2,
        capabilities=(),
        target_files=True,
        file_finder=lambda _root: ["scripts/a.sh"],
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)
    assert issues == [] and potentials == {}
    record = lang.detector_coverage["test_shellcheck_unsafe"]
    assert record["status"] == "reduced"
    assert record["reason"] == "unsafe_tool_invocation"


def test_outside_measured_file_findings_are_capped_and_never_improve_score(
    tmp_path, monkeypatch, prop_detector
):
    files = ["src/a.x"]
    outside = "\n".join(
        f"vendor/out.x:{idx + 1}: outside finding {idx}" for idx in range(20)
    )
    issues, potentials, _lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output=outside,
        file_finder=lambda _path: files,
    )
    assert len(issues) == 20
    assert potentials == {prop_detector: 1}
    issue_map = {issue["id"]: issue for issue in issues}
    rate, failing, weighted = detector_pass_rate(
        prop_detector, issue_map, potentials[prop_detector]
    )
    assert failing == 20
    # One outside file is bounded by the file cap (2.0) even with 20 findings,
    # and the pass-rate floor never goes negative or rewards new findings.
    assert weighted == pytest.approx(2.0)
    assert rate == pytest.approx(0.0)

    more_outside = outside + "\n" + "\n".join(
        f"vendor/other.x:{idx + 1}: more outside {idx}" for idx in range(20)
    )
    issues2, potentials2, _lang2, _calls2 = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output=more_outside,
        file_finder=lambda _path: files,
    )
    assert potentials2 == potentials
    rate2 = detector_pass_rate(
        prop_detector,
        {issue["id"]: issue for issue in issues2},
        potentials2[prop_detector],
    )[0]
    assert 0.0 <= rate2 <= 1.0
    assert rate2 == pytest.approx(0.0)


def test_target_files_detect_uses_literal_argv_and_empty_skips_spawn(
    tmp_path, monkeypatch
):
    script = tmp_path / "x&calc.sh"
    script.write_text("echo hi\n", encoding="utf-8")
    payload = (
        '{"comments": [{"file": "x&calc.sh", "line": 1, '
        '"message": "quote this"}]}'
    )
    captured: list = []

    def fake_run(argv, **_kwargs):
        captured.append(argv)
        return subprocess.CompletedProcess(argv, 1, stdout=payload, stderr="")

    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/shellcheck"
    )
    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    from amussis.languages._framework.generic_parts.parsers import PARSERS

    detect = make_detect_fn(
        "shellcheck --format=json1",
        PARSERS["shellcheck"],
        capabilities=(),
        file_finder=lambda _root: [str(script)],
        target_files=True,
        accepted_exit_codes=(0, 1),
    )
    entries = detect(tmp_path)
    assert len(entries) == 1
    assert isinstance(captured[0], list)
    assert captured[0][-1] == str(script.resolve())

    def boom(*_args, **_kwargs):
        raise AssertionError("no target files must not resolve or spawn")

    monkeypatch.setattr(tool_runner_mod, "resolve_tool_path", boom)
    monkeypatch.setattr(tool_runner_mod, "run_bounded", boom)
    empty_detect = make_detect_fn(
        "shellcheck --format=json1",
        PARSERS["shellcheck"],
        capabilities=(),
        file_finder=lambda _root: [],
        target_files=True,
        accepted_exit_codes=(0, 1),
    )
    assert empty_detect(tmp_path) == []


def test_target_files_accepted_and_rejected_exit_codes(tmp_path, monkeypatch):
    script = tmp_path / "a.sh"
    script.write_text("echo hi\n", encoding="utf-8")
    payload = (
        '{"comments": [{"file": "a.sh", "line": 1, "message": "quote this"}]}'
    )
    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/shellcheck"
    )
    monkeypatch.setattr(
        tool_runner_mod,
        "run_bounded",
        lambda argv, **_kwargs: subprocess.CompletedProcess(
            argv, 1, stdout=payload, stderr=""
        ),
    )
    phase = make_tool_phase(
        "shellcheck",
        "shellcheck --format=json1",
        "shellcheck",
        "test_shellcheck_accepted",
        2,
        capabilities=(),
        target_files=True,
        accepted_exit_codes=(0, 1),
        file_finder=lambda _root: [str(script)],
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)
    assert len(issues) == 1 and potentials == {"test_shellcheck_accepted": 1}
    assert lang.detector_coverage == {}

    monkeypatch.setattr(
        tool_runner_mod,
        "run_bounded",
        lambda argv, **_kwargs: subprocess.CompletedProcess(
            argv, 2, stdout=payload, stderr=""
        ),
    )
    lang2 = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues2, potentials2 = phase.run(tmp_path, lang2)
    assert len(issues2) == 1 and potentials2 == {"test_shellcheck_accepted": 1}
    assert lang2.detector_coverage["test_shellcheck_accepted"]["status"] == "reduced"
    assert (
        lang2.detector_coverage["test_shellcheck_accepted"]["reason"] == "tool_failed"
    )


def test_target_files_zero_files_spawns_nothing(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("zero target files must not resolve or spawn")

    monkeypatch.setattr(tool_runner_mod, "resolve_tool_path", boom)
    monkeypatch.setattr(tool_runner_mod, "run_bounded", boom)
    phase = make_tool_phase(
        "shellcheck",
        "shellcheck --format=json1",
        "shellcheck",
        "test_shellcheck_empty",
        2,
        capabilities=(),
        target_files=True,
        file_finder=lambda _root: [],
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, potentials = phase.run(tmp_path, lang)
    assert issues == []
    assert potentials == {"test_shellcheck_empty": 0}
    assert lang.detector_coverage == {}


@pytest.mark.parametrize("code", [1, 2, 3])
def test_declared_accepted_exit_codes_parse_as_completed_findings(
    tmp_path, monkeypatch, prop_detector, code
):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        parse_gnu,
        run_subprocess=lambda *_a, **_k: subprocess.CompletedProcess(
            "fake", code, stdout="a.x:1: finding\n", stderr=""
        ),
        accepted_exit_codes=(1, 2, 3),
    )
    assert result.status == "ok"
    assert result.error_kind is None
    assert [entry["file"] for entry in result.entries] == ["a.x"]

    issues, potentials, lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output="a.x:1: finding\n",
        file_finder=lambda _path: ["a.x"],
        accepted_exit_codes=(1, 2, 3),
        returncode=code,
    )
    assert len(issues) == 1
    assert potentials == {prop_detector: 1}
    assert lang.detector_coverage == {}


def test_rejected_exit_code_is_error_and_reduced_coverage(
    tmp_path, monkeypatch, prop_detector
):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        parse_gnu,
        run_subprocess=lambda *_a, **_k: subprocess.CompletedProcess(
            "fake", 4, stdout="a.x:1: finding\n", stderr=""
        ),
        accepted_exit_codes=(1, 2, 3),
    )
    assert result.status == "error"
    assert result.error_kind == "tool_failed"

    issues, potentials, lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output="a.x:1: finding\n",
        file_finder=lambda _path: ["a.x"],
        accepted_exit_codes=(1, 2, 3),
        returncode=4,
    )
    assert len(issues) == 1
    assert potentials == {prop_detector: 1}
    record = lang.detector_coverage[prop_detector]
    assert record["status"] == "reduced"
    assert record["reason"] == "tool_failed"


def test_rejected_exit_code_without_output_publishes_no_clean_zero(
    tmp_path, monkeypatch, prop_detector
):
    issues, potentials, lang, _calls = _phase_finding_run(
        monkeypatch,
        tmp_path,
        prop_detector,
        output="",
        file_finder=lambda _path: ["a.x"],
        accepted_exit_codes=(1,),
        returncode=2,
    )
    assert issues == [] and potentials == {}
    assert lang.detector_coverage[prop_detector]["status"] == "reduced"


def test_fixer_dry_run_never_claims_fixed_entries_and_never_spawns(tmp_path):
    calls: list = []

    def recording(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")

    safe_tool = {
        "id": "probe_issue",
        "label": "probe",
        "cmd": "/bin/true",
        "fix_cmd": "/bin/true --fix",
        "fmt": "gnu",
        "fix_target_files": True,
    }
    fixer = make_generic_fixer(safe_tool, run_subprocess=recording)
    entries = [{"file": "a.x", "line": 1}, {"file": "b.x", "line": 2}]
    result = fixer.fix(entries, dry_run=True, path=tmp_path)
    assert result.entries == []
    assert result.skip_reasons == {"dry_run_unverified": 2}
    assert calls == []

    legacy_fixer = make_generic_fixer(
        {
            "id": "probe_issue",
            "label": "probe",
            "cmd": "/bin/true",
            "fix_cmd": "/bin/true --fix .",
            "fmt": "gnu",
        },
        run_subprocess=recording,
    )
    legacy_result = legacy_fixer.fix(entries, dry_run=True)
    assert legacy_result.entries == []
    assert legacy_result.skip_reasons == {"dry_run_unverified": 2}
    assert calls == []


def test_fixer_without_safe_scope_contract_refuses_whole_tree_fix_cmd(tmp_path):
    calls: list = []

    def must_not_spawn(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")

    unsafe_tool = {
        "id": "probe_issue",
        "label": "probe",
        "cmd": "/bin/true",
        "fix_cmd": "/bin/true --fix .",
        "fmt": "gnu",
    }
    (tmp_path / "a.x").write_text("x\n", encoding="utf-8")
    fixer = make_generic_fixer(unsafe_tool, run_subprocess=must_not_spawn)
    result = fixer.fix(
        [{"file": "a.x", "line": 1}], dry_run=False, path=tmp_path
    )
    assert result.entries == []
    assert result.skip_reasons == {"fix_scope_undeclared": 1}
    assert calls == []


def test_fixer_scoped_run_passes_only_selected_absolute_files(tmp_path):
    calls: list = []

    def recording(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    (tmp_path / "a.x").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.x").write_text("b\n", encoding="utf-8")
    tool = {
        "id": "probe_issue",
        "label": "probe",
        "cmd": "/bin/true",
        "fix_cmd": "/bin/true --fix",
        "fmt": "gnu",
        "fix_target_files": True,
    }
    fixer = make_generic_fixer(tool, run_subprocess=recording)
    entries = [
        {"file": "a.x", "line": 1},
        {"file": "b.x", "line": 2},
        {"file": "../outside.x", "line": 3},
    ]
    result = fixer.fix(entries, dry_run=False, path=tmp_path)

    assert len(calls) == 2
    fix_argv = calls[0]
    assert isinstance(fix_argv, list)
    assert fix_argv[:2] == ["/bin/true", "--fix"]
    assert fix_argv[2:] == [
        str((tmp_path / "a.x").resolve()),
        str((tmp_path / "b.x").resolve()),
    ]
    assert all("outside" not in str(arg) for arg in fix_argv)
    assert result.skip_reasons == {"out_of_scope": 1}
    assert [entry["file"] for entry in result.entries] == ["a.x", "b.x"]


def test_fixer_honors_rejected_exit_code_without_recheck(tmp_path):
    calls: list = []

    def failing_fix(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 2, "", "fix failed")

    (tmp_path / "a.x").write_text("a\n", encoding="utf-8")
    tool = {
        "id": "probe_issue",
        "label": "probe",
        "cmd": "/bin/true",
        "fix_cmd": "/bin/true --fix",
        "fmt": "gnu",
        "fix_target_files": True,
        "accepted_exit_codes": (0, 1),
    }
    fixer = make_generic_fixer(tool, run_subprocess=failing_fix)
    result = fixer.fix(
        [{"file": "a.x", "line": 1}], dry_run=False, path=tmp_path
    )
    assert len(calls) == 1
    assert result.entries == []
    assert result.skip_reasons == {"fix_failed": 1}


def test_fixer_refuses_shell_syntax_in_scoped_fix_cmd(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("shell-syntax fix_cmd must not spawn")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", boom)
    tool = {
        "id": "probe_issue",
        "label": "probe",
        "cmd": "/bin/true",
        "fix_cmd": "/bin/true --fix && echo done",
        "fmt": "gnu",
        "fix_target_files": True,
    }
    fixer = make_generic_fixer(tool)
    result = fixer.fix(
        [{"file": "a.x", "line": 1}], dry_run=False, path=tmp_path
    )
    assert result.entries == []
    assert result.skip_reasons == {"fix_scope_unsupported": 1}


def test_cxx_tool_argv_delegates_to_shared_literal_argv(tmp_path, monkeypatch):
    from amussis.languages.cxx import tool_argv as cxx_tool_argv

    captured: list = []

    def fake_run(argv, **kwargs):
        captured.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/cppcheck"
    )
    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    parse = lambda _out, _path: []
    result = shared_tool_argv.run_tool_argv(
        "cppcheck", ["--quiet"], tmp_path, parse, capabilities=()
    )
    assert result.status == "empty"
    assert captured and captured[0][0] == ["/usr/bin/cppcheck", "--quiet"]
    # The cxx facade is the same shared implementation.
    assert cxx_tool_argv.run_tool_argv is shared_tool_argv.run_tool_argv

    captured.clear()
    direct = shared_tool_argv.run_tool_command_argv(
        "/usr/bin/cppcheck --quiet",
        ["src/a.sh"],
        tmp_path,
        parse,
        capabilities=(),
    )
    assert direct.status == "empty"
    assert captured[0][0][-1] == str((tmp_path / "src" / "a.sh").resolve())
