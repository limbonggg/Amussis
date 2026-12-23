"""Fail-before probes for --untrusted-project tool-execution consent.

Every denied case injects a recording fake runner: the consent gate must
refuse *before* that runner is ever called, reduced coverage must be
recorded instead of a clean empty result, and a different capability
must never unlock a tool. Trusted mode (the default) is pinned unchanged.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    parse_allow_tool_execution_env,
    parse_untrusted_project_env,
    resolve_operator_tool_consent,
    tool_execution_refusal,
    validate_tool_capabilities,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    make_generic_fixer,
    make_tool_phase,
)
from amussis.languages._framework.generic_parts.tool_runner import run_tool_result

CMD = f"{shlex.quote(sys.executable)} -P -c {shlex.quote('print(1)')}"

BUILD_CAPS = ("reads_project_config", "executes_project_build")


def _recording_runner(calls: list):
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    return runner


def _untrusted(allowed=()):
    return RuntimeContext(
        untrusted_project=True, allowed_tool_capabilities=frozenset(allowed)
    )


# ---------------------------------------------------------------- policy ---


@pytest.mark.parametrize(
    "value",
    [None, "reads_project_config", ("nope",), ("reads_project_config", 3), 7],
)
def test_validate_tool_capabilities_rejects_absent_or_invalid(value):
    assert validate_tool_capabilities(value) is None


def test_validate_tool_capabilities_accepts_explicit_inert_and_known():
    assert validate_tool_capabilities(()) == ()
    assert validate_tool_capabilities(["cli", "cli"]) == ("cli",)
    assert validate_tool_capabilities({"network"}) == ("network",)


def test_policy_env_parsing_is_exact():
    assert parse_untrusted_project_env(None) is False
    assert parse_untrusted_project_env("1") is True
    assert parse_untrusted_project_env("true") is True
    assert parse_untrusted_project_env("0") is False
    with pytest.raises(ValueError, match="AMUSSIS_UNTRUSTED_PROJECT"):
        parse_untrusted_project_env("yes-please")
    assert parse_allow_tool_execution_env(
        "reads_project_config, executes_project_build"
    ) == frozenset({"reads_project_config", "executes_project_build"})
    with pytest.raises(ValueError, match="bogus"):
        parse_allow_tool_execution_env("reads_project_config,bogus")


def test_resolve_consent_unions_cli_and_env_operator_inputs_only():
    untrusted, allowed = resolve_operator_tool_consent(
        untrusted_flag=False,
        allowed_values=["cli"],
        env={
            "AMUSSIS_UNTRUSTED_PROJECT": "1",
            "AMUSSIS_ALLOW_TOOL_EXECUTION": "network",
        },
    )
    assert untrusted is True
    assert allowed == frozenset({"cli", "network"})
    # A repository-config-shaped mapping is never a source: only the two
    # operator env names above are read.
    untrusted, allowed = resolve_operator_tool_consent(
        env={"untrusted_project": "1", "allow_tool_execution": "cli"}
    )
    assert (untrusted, allowed) == (False, frozenset())


def test_refusal_names_exact_missing_flags():
    with runtime_scope(_untrusted({"reads_project_config"})):
        message = tool_execution_refusal(BUILD_CAPS)
    assert message is not None
    assert "--allow-tool-execution executes_project_build" in message
    assert "--allow-tool-execution reads_project_config" not in message


# ------------------------------------------------------------ runner gate ---


def test_run_tool_result_trusted_default_runs_fake_runner(tmp_path):
    calls: list = []
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        result = run_tool_result(
            CMD, tmp_path, lambda out, _p: json.loads(out),
            run_subprocess=_recording_runner(calls), capabilities=None,
        )
    assert calls and result.error_kind is None


def test_run_tool_result_untrusted_denied_never_calls_fake_runner(tmp_path):
    calls: list = []
    with runtime_scope(_untrusted({"reads_project_config"})):
        result = run_tool_result(
            CMD, tmp_path, lambda out, _p: json.loads(out),
            run_subprocess=_recording_runner(calls),
            capabilities=BUILD_CAPS,
        )
    assert calls == []
    assert result.status == "error"
    assert result.error_kind == TOOL_EXECUTION_REFUSED_KIND
    assert result.entries == []
    assert "--allow-tool-execution executes_project_build" in result.message


def test_run_tool_result_untrusted_allowed_runs_fake_runner(tmp_path):
    calls: list = []
    with runtime_scope(_untrusted(BUILD_CAPS)):
        result = run_tool_result(
            CMD, tmp_path, lambda out, _p: json.loads(out),
            run_subprocess=_recording_runner(calls),
            capabilities=BUILD_CAPS,
        )
    assert calls and result.error_kind is None
    assert result.status == "empty"


@pytest.mark.parametrize("capabilities", [None, ("bogus_capability",), "cli"])
def test_run_tool_result_untrusted_missing_or_invalid_declaration_refuses(
    tmp_path, capabilities
):
    calls: list = []
    with runtime_scope(_untrusted({"cli", "reads_project_config"})):
        result = run_tool_result(
            CMD, tmp_path, lambda out, _p: [],
            run_subprocess=_recording_runner(calls), capabilities=capabilities,
        )
    assert calls == []
    assert result.error_kind == TOOL_EXECUTION_REFUSED_KIND
    assert "no valid capability declaration" in result.message


def test_run_tool_result_untrusted_explicit_inert_declaration_runs(tmp_path):
    calls: list = []
    with runtime_scope(_untrusted()):
        result = run_tool_result(
            CMD, tmp_path, lambda out, _p: json.loads(out),
            run_subprocess=_recording_runner(calls), capabilities=(),
        )
    assert calls and result.error_kind is None


# ------------------------------------------------------------- phase level ---


def test_tool_phase_refusal_records_reduced_coverage_not_clean(tmp_path):
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    phase = make_tool_phase(
        "probe", CMD, "json", "probe_issue", 2,
        capabilities=("reads_project_config",),
    )
    assert phase.tool_capabilities == ("reads_project_config",)
    with runtime_scope(_untrusted()):
        issues, potentials = phase.run(tmp_path, lang)
    assert issues == [] and potentials == {}
    record = lang.detector_coverage["probe_issue"]
    assert record["status"] == "reduced"
    assert record["reason"] == TOOL_EXECUTION_REFUSED_KIND
    assert "--allow-tool-execution reads_project_config" in record["remediation"]


def test_tool_phase_allowed_runs_and_records_no_refusal(tmp_path):
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    code = f"import json; print({json.dumps([])!r})"
    cmd = f"{shlex.quote(sys.executable)} -P -c {shlex.quote(code)}"
    phase = make_tool_phase(
        "probe", cmd, "json", "probe_issue", 2, capabilities=(),
    )
    with runtime_scope(_untrusted()):
        issues, _potentials = phase.run(tmp_path, lang)
    assert issues == []
    assert "probe_issue" not in lang.detector_coverage


# ------------------------------------------------------------------ fixer ---


def _fixer_tool():
    return {
        "label": "probe",
        "cmd": CMD,
        "fmt": "json",
        "id": "probe_issue",
        "tier": 2,
        "fix_cmd": CMD,
        "capabilities": ["reads_project_config"],
    }


def test_generic_fixer_fix_spawn_is_gated_before_fake_runner(tmp_path):
    calls: list = []
    fixer = make_generic_fixer(
        _fixer_tool(), run_subprocess=_recording_runner(calls)
    )
    entries = [{"file": "a.py", "name": "probe_issue::x::1"}]
    with runtime_scope(_untrusted()):
        result = fixer.fix(entries, path=tmp_path)
    assert calls == []
    assert result.entries == []
    assert result.skip_reasons == {"tool_execution_refused": 1}


def test_generic_fixer_fix_spawn_runs_when_capability_allowed(tmp_path):
    calls: list = []
    fixer = make_generic_fixer(
        _fixer_tool(), run_subprocess=_recording_runner(calls)
    )
    entries = [{"file": "a.py", "name": "probe_issue::x::1"}]
    with runtime_scope(_untrusted({"reads_project_config"})):
        result = fixer.fix(entries, path=tmp_path)
    # fix invocation + recheck invocation, both through the fake runner.
    assert len(calls) == 2
    assert result.skip_reasons == {}


# ---------------------------------------------------------------- manifest ---


def test_every_generic_plugin_tool_phase_declares_valid_capabilities():
    from amussis.languages import available_langs, get_lang
    from amussis.languages._framework.generic_support.capabilities import (
        tool_phase_labels,
    )

    checked = 0
    for name in available_langs():
        cfg = get_lang(name)
        labels = tool_phase_labels(cfg)
        if labels is None:
            continue
        phases = {phase.label: phase for phase in cfg.phases}
        for label in labels:
            phase = phases[label]
            checked += 1
            assert phase.tool_capabilities is not None, (
                f"{name}:{label} tool phase has no capability declaration"
            )
            assert validate_tool_capabilities(phase.tool_capabilities) is not None, (
                f"{name}:{label} declaration {phase.tool_capabilities!r} is invalid"
            )
    # 20 after the five compiler-as-linter adapters became structural-only.
    assert checked >= 20, f"manifest check was vacuous ({checked} tool phases)"


def test_go_tool_phases_declare_valid_capabilities():
    from amussis.languages import get_lang

    cfg = get_lang("go")
    by_label = {phase.label: phase for phase in cfg.phases}
    for label in ("golangci-lint", "go vet"):
        capabilities = by_label[label].tool_capabilities
        assert validate_tool_capabilities(capabilities) == (
            "reads_project_config",
            "executes_project_build",
        ), label


# ------------------------------------------------------------------ parser ---


def test_parser_global_and_scan_consent_flags_share_dests():
    from amussis.cli import create_parser

    args = create_parser().parse_args(
        [
            "--untrusted-project",
            "--allow-tool-execution", "cli",
            "scan", "--path", ".",
        ]
    )
    assert args.untrusted_project is True
    assert args.allow_tool_execution == ["cli"]

    args = create_parser().parse_args(
        ["scan", "--path", ".", "--untrusted-project",
         "--allow-tool-execution", "network"]
    )
    assert args.untrusted_project is True
    assert args.allow_tool_execution == ["network"]

    args = create_parser().parse_args(["scan", "--path", "."])
    assert args.untrusted_project is False
    assert args.allow_tool_execution is None


def test_parser_rejects_unknown_capability():
    from amussis.cli import create_parser

    with pytest.raises(SystemExit):
        create_parser().parse_args(
            ["scan", "--allow-tool-execution", "everything", "--path", "."]
        )


# --------------------------------------------------------------------- cxx ---


def test_cxx_clang_tidy_refused_in_untrusted_mode(tmp_path):
    from amussis.languages.cxx.detectors.security_tools import (
        _run_clang_tidy_invocation,
    )

    source = tmp_path / "a.cpp"
    source.write_text("int main() { return 0; }\n")
    with runtime_scope(_untrusted()):
        result = _run_clang_tidy_invocation(tmp_path, [str(source)])
    assert result.state == "error"
    assert "--allow-tool-execution reads_project_config" in result.detail
    assert "--allow-tool-execution executes_project_build" in result.detail


def test_cxx_capability_declarations_are_explicit():
    from amussis.languages.cxx.detectors.security_tools import (
        CLANG_TIDY_CAPABILITIES,
        CPPCHECK_CAPABILITIES,
    )

    assert CLANG_TIDY_CAPABILITIES == ("reads_project_config", "executes_project_build")
    assert CPPCHECK_CAPABILITIES == ()


# ------------------------------------------------------------------- jscpd ---


def test_untrusted_local_jscpd_refused_before_spawn(tmp_path, monkeypatch):
    from amussis.engine.detectors import jscpd_adapter

    calls: list = []
    monkeypatch.setattr(
        jscpd_adapter, "_resolve_jscpd_command", lambda _path: ["/usr/bin/jscpd"]
    )
    monkeypatch.setattr(
        jscpd_adapter, "_run_jscpd_command", lambda *a, **k: calls.append(a)
    )
    with runtime_scope(_untrusted()):
        result = jscpd_adapter.detect_with_jscpd_result(tmp_path)
    assert result.entries is None
    assert result.refusal is not None
    assert "--allow-tool-execution reads_project_config" in result.refusal
    assert calls == []


def test_untrusted_local_jscpd_allowed_invokes_runner(tmp_path, monkeypatch):
    from amussis.engine.detectors import jscpd_adapter

    calls: list = []
    monkeypatch.setattr(
        jscpd_adapter, "_resolve_jscpd_command", lambda _path: ["/usr/bin/jscpd"]
    )
    monkeypatch.setattr(
        jscpd_adapter, "_run_jscpd_command", lambda *a, **k: calls.append(a)
    )
    with runtime_scope(_untrusted({"reads_project_config"})):
        result = jscpd_adapter.detect_with_jscpd_result(tmp_path)
    assert len(calls) == 1
    # Allowed to run, but the fake runner wrote no report: unmeasured,
    # and crucially not a refusal.
    assert result.entries is None
    assert result.refusal is None


def test_untrusted_npx_jscpd_needs_network_capability(tmp_path, monkeypatch):
    """The pinned npx fallback is a registry fetch: reads alone is not enough."""
    from amussis.engine.detectors import jscpd_adapter

    calls: list = []
    monkeypatch.setattr(
        jscpd_adapter,
        "_resolve_jscpd_command",
        lambda _path: ["/usr/bin/npx", "--yes", "jscpd@0.0.0"],
    )
    monkeypatch.setattr(
        jscpd_adapter, "_run_jscpd_command", lambda *a, **k: calls.append(a)
    )
    with runtime_scope(_untrusted({"reads_project_config", "executes_project_tool"})):
        result = jscpd_adapter.detect_with_jscpd_result(tmp_path)
    assert result.entries is None
    assert result.refusal is not None
    assert "--allow-tool-execution network" in result.refusal
    assert calls == []


# ------------------------------------------------------------------ kotlin ---


def test_untrusted_ktlint_format_passes_never_spawn(tmp_path, monkeypatch):
    import amussis.languages.kotlin.fixers as kotlin_fixers

    calls: list = []

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        kotlin_fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    with runtime_scope(_untrusted()):
        formatted = kotlin_fixers._format_source(
            tmp_path / "A.kt", "val x = 1\n", tmp_path, run_subprocess=fake_runner
        )
    assert formatted is None
    assert calls == []

    with runtime_scope(_untrusted({"reads_project_config"})):
        kotlin_fixers._format_source(
            tmp_path / "A.kt", "val x = 1\n", tmp_path, run_subprocess=fake_runner
        )
    assert len(calls) == 1


def test_untrusted_ktlint_fix_buckets_refusal_distinctly(tmp_path, monkeypatch):
    """fix() surfaces consent refusal as its own skip bucket naming the
    remedy, never as a misleading tool failure, and spawns nothing."""
    import amussis.languages.kotlin.fixers as kotlin_fixers

    calls: list = []

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        kotlin_fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    fixer = kotlin_fixers.make_ktlint_fixer(
        lambda _p: ["A.kt"], run_subprocess=fake_runner
    )
    with runtime_scope(_untrusted()):
        result = fixer.fix([{"file": "A.kt", "id": "ktlint_violation::1", "line": 1}])
    assert result.entries == []
    assert result.skip_reasons == {"tool_execution_refused": 1}
    assert calls == []


# ------------------------------------------------------- parser flag merge ---


def test_parser_merges_global_and_subcommand_allow_flags():
    from amussis.cli import create_parser

    ns = create_parser().parse_args(
        ["--allow-tool-execution", "cli", "scan",
         "--allow-tool-execution", "network", "--path", "."]
    )
    assert ns.allow_tool_execution == ["cli", "network"]
    assert not hasattr(ns, "allow_tool_execution_sub")

    ns = create_parser().parse_args(
        ["--allow-tool-execution", "cli", "detect",
         "--allow-tool-execution", "network", "unused_imports"]
    )
    assert ns.allow_tool_execution == ["cli", "network"]

    ns = create_parser().parse_args(
        ["scan", "--allow-tool-execution", "network", "--path", "."]
    )
    assert ns.allow_tool_execution == ["network"]

    ns = create_parser().parse_args(
        ["--allow-tool-execution", "cli", "scan", "--path", "."]
    )
    assert ns.allow_tool_execution == ["cli"]

    ns = create_parser().parse_args(["scan", "--path", "."])
    assert ns.allow_tool_execution is None

    ns = create_parser().parse_args(
        ["--allow-tool-execution", "cli", "review", "--path", ".",
         "--allow-tool-execution", "network"]
    )
    assert ns.allow_tool_execution == ["cli", "network"]


def test_parser_untrusted_project_survives_global_position():
    from amussis.cli import create_parser

    ns = create_parser().parse_args(["--untrusted-project", "scan", "--path", "."])
    assert ns.untrusted_project is True
    ns = create_parser().parse_args(["scan", "--untrusted-project", "--path", "."])
    assert ns.untrusted_project is True
    ns = create_parser().parse_args(["review", "--untrusted-project", "--path", "."])
    assert ns.untrusted_project is True


# ------------------------------------------------------------ jscpd probe ---


def test_jscpd_version_probe_gated_by_consent(tmp_path, monkeypatch):
    """_resolve_jscpd_command's version probe spawns the binary too, so
    it must sit under the same consent as the run (real resolver path,
    not a monkeypatched one)."""
    from amussis.engine.detectors import jscpd_adapter, jscpd_version

    probes: list = []
    monkeypatch.setattr(
        jscpd_adapter, "resolve_tool_path", lambda _name, _root=None: "/fake/jscpd"
    )
    monkeypatch.setattr(
        jscpd_version,
        "warn_if_jscpd_version_mismatch",
        lambda path: probes.append(path),
    )
    with runtime_scope(_untrusted()):
        assert jscpd_adapter._resolve_jscpd_command(tmp_path) == ["/fake/jscpd"]
    assert probes == []

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        jscpd_adapter._resolve_jscpd_command(tmp_path)
    assert probes == ["/fake/jscpd"]
