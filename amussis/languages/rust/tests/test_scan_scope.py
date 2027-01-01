"""Regression coverage for nested worktrees and member-scoped Rust scans."""

import json
import shlex
import subprocess
import time

import pytest

from amussis.languages.rust.support import find_workspace_root
from amussis.languages.rust.tests._runner_argv import argv_text
from amussis.languages.rust.tools import (
    CARGO_ERROR_CMD,
    CLIPPY_WARNING_CMD,
    RUSTDOC_CONSOLIDATED_CMD,
    run_rustdoc_result,
    scope_cargo_command,
)


def workspace_with_members(root):
    root.mkdir(parents=True)
    (root / "Cargo.toml").write_text('[workspace]\nmembers = ["a", "b"]\n')
    for name in ("a", "b"):
        package = root / name
        (package / "src").mkdir(parents=True)
        (package / "Cargo.toml").write_text(
            f'[package]\nname = "{name}"\nversion = "0.1.0"\n'
        )
        (package / "src" / "lib.rs").write_text("pub fn value() {}\n")
    return root


def test_workspace_discovery_stops_at_nested_worktree(tmp_path):
    outer = workspace_with_members(tmp_path / "outer")
    worktree = workspace_with_members(outer / ".worktrees" / "cleanup")
    (worktree / ".git").write_text("gitdir: ../../.git/worktrees/cleanup\n")

    assert find_workspace_root(worktree / "a" / "src") == worktree
    assert find_workspace_root(worktree) == worktree
    assert find_workspace_root(outer / "a" / "src") == outer


@pytest.mark.parametrize("command", [CARGO_ERROR_CMD, CLIPPY_WARNING_CMD])
def test_member_commands_preserve_checks_without_selecting_siblings(tmp_path, command):
    workspace = workspace_with_members(tmp_path / "workspace with spaces")
    scoped = scope_cargo_command(command, workspace / "a" / "src")
    args = shlex.split(scoped)

    assert "--workspace" not in args
    assert args[args.index("--manifest-path") + 1] == str(
        workspace / "a" / "Cargo.toml"
    )
    assert "--all-targets" in args
    assert "--all-features" in args
    assert "--message-format=json" in args
    assert scope_cargo_command(command, workspace) == command


def test_cargo_commands_carry_no_shell_redirection():
    from amussis.languages.rust.tools import (
        CARGO_ERROR_DEFAULT_FEATURES_CMD,
        CLIPPY_BACKLOG_CMD,
        RUSTDOC_WARNING_CMD,
        build_rustdoc_warning_cmd,
    )

    commands = (
        CARGO_ERROR_CMD,
        CARGO_ERROR_DEFAULT_FEATURES_CMD,
        CLIPPY_WARNING_CMD,
        CLIPPY_BACKLOG_CMD,
        RUSTDOC_WARNING_CMD,
        RUSTDOC_CONSOLIDATED_CMD,
        build_rustdoc_warning_cmd("demo-crate"),
    )
    assert all("2>&1" not in command for command in commands)


def test_run_cargo_result_spawns_direct_argv_without_redirection(tmp_path, monkeypatch):
    from amussis.languages._framework.generic_parts import tool_runner
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    workspace = workspace_with_members(tmp_path / "workspace")
    captured: list = []

    def runner(args, **kwargs):
        captured.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(
        tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/cargo"
    )
    result = run_cargo_result(
        CLIPPY_WARNING_CMD,
        workspace / "a",
        parse_clippy_messages,
        run_subprocess=runner,
    )

    assert result.status == "empty"
    args, kwargs = captured[0]
    assert args[0] == "/usr/bin/cargo"
    assert "2>&1" not in args
    assert "/bin/sh" not in args and "cmd.exe" not in args
    assert kwargs["shell"] is False


@pytest.mark.parametrize("member_scan", [False, True])
def test_rustdoc_scopes_members_and_accepts_metadata_stderr(tmp_path, member_scan):
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = {
        "workspace_members": ["a-id", "b-id"],
        "packages": [
            {
                "id": f"{name}-id",
                "name": name,
                "manifest_path": str(workspace / name / "Cargo.toml"),
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            }
            for name in ("a", "b")
        ],
    }
    commands = []

    def runner(args, **kwargs):
        assert kwargs["cwd"] == str(workspace)
        command = argv_text(args)
        commands.append(command)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(
                args, 0, json.dumps(metadata), "warning: optional workspace metadata\n"
            )
        return subprocess.CompletedProcess(args, 0, "", "")

    scan_path = workspace / "a" / "src" if member_scan else workspace
    result = run_rustdoc_result(scan_path, run_subprocess=runner)

    assert result.status == "empty"
    if member_scan:
        # Subset scope keeps the per-package loop for the selected member only.
        assert any("--package a " in command for command in commands)
        assert not any("--package b " in command for command in commands)
        assert not any(command.startswith("cargo doc") for command in commands)
    else:
        # Whole-workspace scope consolidates into one `cargo doc` invocation
        # (cargo rustdoc rejects --workspace / repeated --package); the
        # entry set is identical, fan-out cost is not.
        doc_commands = [c for c in commands if c.startswith("cargo doc")]
        assert len(doc_commands) == 1
        assert "--workspace" in doc_commands[0]
        assert "--no-deps" in doc_commands[0]
        assert "--keep-going" in doc_commands[0]
        assert not any("--package" in command for command in commands)


def _rustdoc_diagnostic(file, *, package_id, level="warning", line=1):
    return json.dumps({
        "reason": "compiler-message",
        "package_id": package_id,
        "message": {
            "level": level,
            "message": "unresolved link",
            "code": {"code": "rustdoc::broken_intra_doc_links"},
            "rendered": f"warning: unresolved link\n --> {file}:{line}\n",
            "spans": [{
                "file_name": file, "line_start": line, "column_start": 1,
                "is_primary": True,
            }],
        },
    })


def _two_member_metadata(workspace):
    return {
        "workspace_members": ["a-id", "b-id"],
        "packages": [
            {
                "id": f"{name}-id",
                "name": name,
                "manifest_path": str(workspace / name / "Cargo.toml"),
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            }
            for name in ("a", "b")
        ],
    }


def test_rustdoc_consolidated_failure_attribution_and_entries(tmp_path):
    """One cargo doc run: b's error prefixes the failure, a's finding survives."""
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = _two_member_metadata(workspace)
    output = "\n".join([
        _rustdoc_diagnostic("a/src/lib.rs", package_id="a-id"),
        _rustdoc_diagnostic("b/src/lib.rs", package_id="b-id", level="error"),
    ])
    commands = []

    def runner(args, **kwargs):
        command = argv_text(args)
        commands.append(command)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        assert command.startswith("cargo doc")
        return subprocess.CompletedProcess(args, 101, output, "")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    assert result.message.startswith("b: ")
    assert {entry["file"] for entry in result.entries} == {
        "a/src/lib.rs", "b/src/lib.rs",
    }
    assert sum(c.startswith("cargo doc") for c in commands) == 1
    assert not any("cargo rustdoc" in c for c in commands)


def test_rustdoc_consolidated_unparsed_failure_keeps_attribution(tmp_path):
    """Spanless error: no entries parse, but package_id attribution survives
    (parser meta flows through the unparsed-output branch)."""
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = _two_member_metadata(workspace)
    output = json.dumps({
        "reason": "compiler-message",
        "package_id": "b-id",
        "message": {
            "level": "error", "message": "boom",
            "code": {"code": "rustdoc::broken_intra_doc_links"},
            "spans": [],
        },
    })

    def runner(args, **kwargs):
        command = argv_text(args)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        return subprocess.CompletedProcess(args, 101, output, "")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    # §2: spanless rustdoc-namespace error drives tool_failed via
    # attribution; the spanless pseudo-entry targets the emitting
    # manifest (b), which the consolidated filter drops (no such span
    # on disk in fixture) — failure status + attribution are the
    # contract here. (A codeless spanless error would mint no doc item
    # but still attributes via package_id — see failures parser.)
    assert result.error_kind == "tool_failed"
    assert result.message.startswith("b: ")


def test_rustdoc_consolidated_appends_to_user_rustdocflags(tmp_path, monkeypatch):
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = _two_member_metadata(workspace)
    monkeypatch.setenv("RUSTDOCFLAGS", "--cfg foo")
    seen_env = {}

    def runner(args, **kwargs):
        command = argv_text(args)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        seen_env.update(kwargs.get("env") or {})
        return subprocess.CompletedProcess(args, 0, "", "")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "empty"
    assert seen_env["RUSTDOCFLAGS"].startswith("--cfg foo ")
    assert "-W rustdoc::broken_intra_doc_links" in seen_env["RUSTDOCFLAGS"]


def test_rustdoc_invalid_phase_budget_is_tool_configuration(tmp_path, monkeypatch):
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = _two_member_metadata(workspace)
    monkeypatch.setenv("AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS", "nope")
    commands = []

    def runner(args, **kwargs):
        commands.append(argv_text(args))
        return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")

    result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    assert result.error_kind == "tool_configuration"
    assert "AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS" in result.message
    assert not any(c.startswith("cargo doc") for c in commands)


def test_rustdoc_subset_budget_exhaustion_keeps_entries(tmp_path, monkeypatch):
    """Fallback loop stops at the phase deadline with entries-so-far kept."""
    root = tmp_path / "ws"
    root.mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["pkgs/a", "pkgs/b", "c"]\n'
    )
    member_dirs = {"a": "pkgs/a", "b": "pkgs/b", "c": "c"}
    for name, rel in member_dirs.items():
        package = root / rel
        (package / "src").mkdir(parents=True)
        (package / "Cargo.toml").write_text(
            f'[package]\nname = "{name}"\nversion = "0.1.0"\n'
        )
        (package / "src" / "lib.rs").write_text("pub fn value() {}\n")
    metadata = {
        "workspace_members": [f"{name}-id" for name in member_dirs],
        "packages": [
            {
                "id": f"{name}-id",
                "name": name,
                "manifest_path": str(root / rel / "Cargo.toml"),
                "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
            }
            for name, rel in member_dirs.items()
        ],
    }
    commands = []

    def runner(args, **kwargs):
        command = argv_text(args)
        commands.append(command)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        time.sleep(0.1)
        package = args[args.index("--package") + 1]
        return subprocess.CompletedProcess(
            args, 0,
            _rustdoc_diagnostic(
                f"pkgs/{package}/src/lib.rs", package_id=f"{package}-id"
            ),
            "",
        )

    monkeypatch.setenv("AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS", "0.05")
    result = run_rustdoc_result(root / "pkgs", run_subprocess=runner)

    assert result.status == "error"
    assert result.error_kind == "tool_timeout"
    assert [entry["file"] for entry in result.entries] == ["a/src/lib.rs"]
    assert sum("cargo rustdoc" in c for c in commands) == 1


def test_consolidated_rustdoc_command_scopes_to_member(tmp_path):
    workspace = workspace_with_members(tmp_path / "workspace")
    scoped = scope_cargo_command(RUSTDOC_CONSOLIDATED_CMD, workspace / "a" / "src")
    args = shlex.split(scoped)

    assert "--workspace" not in args
    assert args[args.index("--manifest-path") + 1] == str(
        workspace / "a" / "Cargo.toml"
    )
    assert "--no-deps" in args
    assert "--keep-going" in args
    assert scope_cargo_command(RUSTDOC_CONSOLIDATED_CMD, workspace) == (
        RUSTDOC_CONSOLIDATED_CMD
    )


def test_rustdoc_nested_member_scan_does_not_leak_ancestor_package(tmp_path):
    """§7.1: scan inside a nested member selects only that member."""
    from amussis.languages.rust.support_manifest import (
        _extract_workspace_rustdoc_packages,
    )

    root = tmp_path / "ws"
    inner = root / "outer" / "inner"
    other = root / "other"
    for pkg in (root / "outer", inner, other):
        (pkg / "src").mkdir(parents=True)
        (pkg / "Cargo.toml").write_text('[package]\nname = "x"\n')
    payload = {
        "workspace_members": ["outer-id", "inner-id", "other-id"],
        "packages": [
            {"id": "outer-id", "name": "outer", "manifest_path": str(root / "outer/Cargo.toml"),
             "targets": [{"kind": ["lib"], "crate_types": ["lib"]}]},
            {"id": "inner-id", "name": "inner", "manifest_path": str(inner / "Cargo.toml"),
             "targets": [{"kind": ["lib"], "crate_types": ["lib"]}]},
            {"id": "other-id", "name": "other", "manifest_path": str(other / "Cargo.toml"),
             "targets": [{"kind": ["lib"], "crate_types": ["lib"]}]},
        ],
    }
    assert _extract_workspace_rustdoc_packages(payload, inner / "src") == ["inner"]
    assert _extract_workspace_rustdoc_packages(payload, other / "src") == ["other"]


def test_rustdoc_multi_failure_names_all_packages(tmp_path):
    """§7.3: consolidated failure names every failing package."""
    workspace = workspace_with_members(tmp_path / "workspace")
    metadata = _two_member_metadata(workspace)
    output = "\n".join([
        _rustdoc_diagnostic("a/src/lib.rs", package_id="a-id", level="error"),
        _rustdoc_diagnostic("b/src/lib.rs", package_id="b-id", level="error"),
    ])

    def runner(args, **kwargs):
        command = argv_text(args)
        if command.startswith("cargo metadata"):
            return subprocess.CompletedProcess(args, 0, json.dumps(metadata), "")
        return subprocess.CompletedProcess(args, 101, output, "")

    result = run_rustdoc_result(workspace, run_subprocess=runner)
    assert result.status == "error"
    assert result.message.startswith("a, b: ")


def test_no_enclosing_manifest_is_reduced_coverage_not_clean(tmp_path):
    """§2-scope: no manifest → tool_failed, never a false clean zero."""
    from amussis.languages.rust.tools import CLIPPY_WARNING_CMD as CMD
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    plain = tmp_path / "plain" / "sub"
    plain.mkdir(parents=True)

    def runner(args, **kwargs):
        raise AssertionError("cargo must not run without a manifest")

    result = run_cargo_result(CMD, plain, parse_clippy_messages, run_subprocess=runner)
    assert result.status == "error"
    assert result.error_kind == "tool_failed"
    assert "no enclosing Cargo.toml" in result.message


def test_explicit_rust_tool_timeout_bounds_consolidated_rustdoc(tmp_path, monkeypatch):
    """§7.2/§12: explicit AMUSSIS_RUST_TOOL_TIMEOUT bounds the phase budget."""
    from amussis.languages.rust.tools import _rustdoc_phase_budget_seconds

    monkeypatch.setenv("AMUSSIS_RUST_TOOL_TIMEOUT", "30")
    monkeypatch.delenv("AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS", raising=False)
    budget, err = _rustdoc_phase_budget_seconds(30.0)
    assert err is None and budget == 30.0


def test_rustdoc_metadata_failure_is_not_hidden(tmp_path):
    workspace = workspace_with_members(tmp_path / "workspace")

    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "manifest could not be loaded")

    result = run_rustdoc_result(workspace, run_subprocess=runner)
    assert result.status == "error"
    assert "manifest could not be loaded" in result.message


def test_scan_deadline_caps_cargo_timeout_with_fake_runner(tmp_path, monkeypatch):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    workspace = workspace_with_members(tmp_path / "workspace")
    monkeypatch.setenv("AMUSSIS_RUST_TOOL_TIMEOUT", "120")
    monkeypatch.delenv("AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS", raising=False)
    captured: dict = {}

    def runner(args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args, 0, "", "")

    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() + 5,
    )
    with runtime_scope(runtime):
        result = run_cargo_result(
            CLIPPY_WARNING_CMD,
            workspace,
            parse_clippy_messages,
            run_subprocess=runner,
            timeout_seconds=120,
        )

    assert result.status == "empty"
    assert 0 < captured["timeout"] <= 5


def test_scan_deadline_exhausted_refuses_cargo_before_spawn(tmp_path):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    workspace = workspace_with_members(tmp_path / "workspace")

    def runner(args, **kwargs):
        raise AssertionError("cargo must not run after the scan deadline")

    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() - 1,
    )
    with runtime_scope(runtime):
        result = run_cargo_result(
            CLIPPY_WARNING_CMD,
            workspace,
            parse_clippy_messages,
            run_subprocess=runner,
        )

    assert result.status == "error"
    assert result.error_kind == "tool_timeout"


def test_rustdoc_metadata_timeout_capped_by_scan_deadline(tmp_path, monkeypatch):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    workspace = workspace_with_members(tmp_path / "workspace")
    monkeypatch.delenv("AMUSSIS_RUST_TOOL_TIMEOUT", raising=False)
    monkeypatch.setenv("AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS", "600")
    captured: dict = {}

    def runner(args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args, 1, "", "manifest could not be loaded")

    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() + 7,
    )
    with runtime_scope(runtime):
        result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert result.status == "error"
    assert 0 < captured["timeout"] <= 7


def _untrusted_runtime(allowed=()):
    from amussis.base.runtime_state import RuntimeContext

    return RuntimeContext(
        untrusted_project=True, allowed_tool_capabilities=frozenset(allowed)
    )


@pytest.mark.parametrize(
    "allowed",
    [(), ("reads_project_config",), ("executes_project_build",)],
)
def test_untrusted_cargo_refused_before_fake_runner(tmp_path, allowed):
    """Denied or partially allowed capabilities never reach the runner."""
    from amussis.base.runtime_state import runtime_scope
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    workspace = workspace_with_members(tmp_path / "workspace")
    calls: list = []

    def runner(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    with runtime_scope(_untrusted_runtime(allowed)):
        result = run_cargo_result(
            CLIPPY_WARNING_CMD, workspace, parse_clippy_messages,
            run_subprocess=runner,
        )

    assert calls == []
    assert result.status == "error"
    assert result.error_kind == "tool_execution_refused"
    assert result.entries == []
    assert "--allow-tool-execution" in result.message


def test_untrusted_cargo_allowed_invokes_existing_runner(tmp_path):
    from amussis.base.runtime_state import runtime_scope
    from amussis.languages.rust.tools import run_cargo_result
    from amussis.languages.rust.tools_messages import parse_clippy_messages

    workspace = workspace_with_members(tmp_path / "workspace")
    calls: list = []

    def runner(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    with runtime_scope(
        _untrusted_runtime(("reads_project_config", "executes_project_build"))
    ):
        result = run_cargo_result(
            CLIPPY_WARNING_CMD, workspace, parse_clippy_messages,
            run_subprocess=runner,
        )

    assert calls and result.status == "empty"


def test_untrusted_rustdoc_metadata_refused_before_fake_runner(tmp_path):
    from amussis.base.runtime_state import runtime_scope

    workspace = workspace_with_members(tmp_path / "workspace")
    calls: list = []

    def runner(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    with runtime_scope(_untrusted_runtime()):
        result = run_rustdoc_result(workspace, run_subprocess=runner)

    assert calls == []
    assert result.status == "error"
    assert result.error_kind == "tool_execution_refused"
    assert "--allow-tool-execution reads_project_config" in result.message


def test_untrusted_clippy_phase_records_reduced_coverage(tmp_path):
    """A refused clippy run is reduced coverage, never a verified-clean zero."""
    from types import SimpleNamespace

    from amussis.base.runtime_state import runtime_scope
    from amussis.languages.rust.phases import tool_phase_clippy

    workspace = workspace_with_members(tmp_path / "workspace")
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    with runtime_scope(_untrusted_runtime()):
        issues, potentials = tool_phase_clippy().run(workspace, lang)

    assert issues == [] and potentials == {}
    record = lang.detector_coverage["clippy_warning"]
    assert record["status"] == "reduced"
    assert record["reason"] == "tool_execution_refused"
    assert "--allow-tool-execution executes_project_build" in record["remediation"]
