"""W8 CLI contract pins .

Each test names the finding it pins. Fixtures drive the real code paths
(subprocess for stream/exit contracts); nothing is monkeypatched inside a
child. These tests fail on the pre-fix tree for every finding below.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from amussis.base.exception_sets import (
    EXIT_FAILURE,
    EXIT_USAGE,
    CommandError,
    LockTimeoutError,
    PacketValidationError,
    ScanRequiredError,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

#: Real dead-channel device probes need POSIX; injection covers Windows.
needs_dev_full = pytest.mark.skipif(
    sys.platform.startswith("win") or not Path("/dev/full").exists(),
    reason="/dev/full is POSIX-only; portable injection covers Windows",
)

_NOTE = "Reviewed the synthetic finding against its fixture evidence"
_ATTEST = "I have actually reviewed this finding and I am not gaming the score."


def _fixture_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root


def _scanned_project(tmp_path: Path) -> Path:
    from amussis.engine._state.schema import empty_state

    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    state["scan_count"] = 1
    state["overall_score"] = 90.0
    state["strict_score"] = 84.0
    (state_dir / "state-python.json").write_text(
        json.dumps(state), encoding="utf-8"
    )
    return root


def _plan_project(tmp_path: Path) -> Path:
    from amussis.engine._plan.persistence import plan_path_for_state, save_plan
    from amussis.engine._plan.schema import empty_plan
    from amussis.engine._state.schema import empty_state
    from amussis.engine.contracts.issues import make_issue

    root = _scanned_project(tmp_path)
    state_dir = root / ".amussis"
    state_file = state_dir / "state-python.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    unused = make_issue(
        "unused",
        "src/sample.py",
        "unused-import",
        tier=2,
        confidence="high",
        summary="sample mechanical finding",
    )
    state["work_items"] = {unused["id"]: unused}
    state["stats"] = {"open": 1}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    plan = empty_plan()
    plan["queue_order"] = [unused["id"]]
    plan["clusters"] = {"c1": {"name": "c1", "issue_ids": [unused["id"]]}}
    save_plan(plan, plan_path_for_state(state_file))
    return root, unused["id"]


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
        "AMUSSIS_REVIEW_ANCHOR_KEY",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_cli(
    tmp_path: Path,
    root: Path,
    *args: str,
    timeout: float = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
        check=False,
    )


class _DeadStream(io.StringIO):
    """A text stream whose writes fail the way a closed pipe / full disk does."""

    def write(self, text: str) -> int:  # noqa: D102
        raise BrokenPipeError(32, "Broken pipe")


# --------------------------------------------------------------------------
# C4: machine `code` must derive from the final exit code.
# --------------------------------------------------------------------------


class TestC4CodeDerivation:
    def test_generic_usage_override_relabels(self):
        exc = CommandError("x", exit_code=EXIT_USAGE)
        assert exc.code == "usage"

    def test_default_keeps_failure(self):
        assert CommandError("x").code == "failure"

    def test_blocked_override_relabels(self):
        exc = CommandError("x", exit_code=3)
        assert exc.code == "blocked"

    def test_bespoke_code_keeps_class_category(self):
        exc = ScanRequiredError("x", exit_code=9)
        assert exc.exit_code == 9
        assert exc.code == "blocked"

    def test_packet_subclass_stays_usage(self):
        exc = PacketValidationError("x")
        assert exc.exit_code == EXIT_USAGE
        assert exc.code == "usage"

    def test_lock_timeout_stays_blocked(self):
        exc = LockTimeoutError("x")
        assert exc.exit_code == 3
        assert exc.code == "blocked"

    def test_lang_resolution_usage_relabels(self):
        from amussis.app.commands.helpers.lang import LangResolutionError

        assert LangResolutionError("Unknown language 'x'").code == "usage"
        assert (
            LangResolutionError("broken plugin", exit_code=EXIT_FAILURE).code
            == "failure"
        )

    def test_config_usage_error_helper_relabels(self):
        from amussis.app.commands.config import _usage_error

        exc = _usage_error(KeyError("Unknown config key: nope"))
        assert exc.exit_code == EXIT_USAGE
        assert exc.code == "usage"


# --------------------------------------------------------------------------
# C12: dead stderr must not mask the taxonomy exit.
# --------------------------------------------------------------------------


class TestC12DeadStderr:
    def test_emit_error_swallows_dead_stderr(self, monkeypatch):
        from amussis.base.output import emit

        monkeypatch.setattr(sys, "stderr", _DeadStream())
        # Contract: the dead stream is swallowed, the call returns None —
        # reaching the assertion proves nothing propagated.
        assert emit.emit_error("boom") is None

    def test_emit_warning_swallows_dead_stderr(self, monkeypatch):
        from amussis.base.output import emit

        monkeypatch.setattr(sys, "stderr", _DeadStream())
        assert emit.emit_warning("boom") is None

    def test_funnel_preserves_usage_exit_with_dead_stderr(
        self, tmp_path: Path
    ):
        """``--lang klingon ... 2>/dev/full`` keeps rc 2 (C12 probe).

        The fixture carries a completed scan so the unknown-language
        refusal (2) is the first gate reached, not scan-required (3).
        """
        root = _scanned_project(tmp_path)
        env = _cli_env(root, tmp_path)
        with open(os.devnull, "wb") as devnull:
            result = subprocess.run(
                [
                    sys.executable, "-B", "-m", "amussis",
                    "--lang", "klingon", "next", "--format", "json",
                ],
                cwd=root, env=env, text=True, encoding="utf-8",
                stdout=subprocess.PIPE, stderr=devnull, timeout=120,
                check=False,
            )
        assert result.returncode == EXIT_USAGE
        payload = json.loads(result.stdout)
        assert payload["error"]["exit_code"] == EXIT_USAGE


# --------------------------------------------------------------------------
# C1: broken pipe / ENOSPC on stdout -> one stderr line, exit 1, no traceback.
# --------------------------------------------------------------------------


class TestC1BrokenPipe:
    def test_emit_document_lets_oserror_escape_to_funnel(self, monkeypatch):
        from amussis.base.output import emit

        monkeypatch.setattr(sys, "stdout", _DeadStream())
        with pytest.raises(OSError):
            emit.emit_document({"a": 1})

    def test_funnel_broken_pipe_exits_1_no_traceback(
        self, tmp_path: Path
    ):
        """Dead stdout must be rc 1 with one stderr line, never a traceback.

        Portable form: the child replaces ``sys.stdout`` with an object
        whose writes fail before dispatch, so the funnel's OSError arm is
        exercised on every platform. The POSIX mirror below keeps the
        real-device integration evidence where ``/dev/full`` exists.
        """
        root = _scanned_project(tmp_path)
        code = (
            "import runpy, sys\n"
            "class _Dead:\n"
            "    encoding = 'utf-8'\n"
            "    errors = 'strict'\n"
            "    def write(self, text):\n"
            "        raise BrokenPipeError(32, 'Broken pipe')\n"
            "    def flush(self):\n"
            "        raise BrokenPipeError(32, 'Broken pipe')\n"
            "    def writable(self):\n"
            "        return True\n"
            "    def isatty(self):\n"
            "        return False\n"
            "    def fileno(self):\n"
            "        raise OSError('no fd')\n"
            "sys.argv = ['amussis', 'status', '--json']\n"
            "sys.stdout = _Dead()\n"
            "try:\n"
            "    runpy.run_module('amussis', run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    sys.exit(exc.code)\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=root, env=_cli_env(root, tmp_path), text=True,
            encoding="utf-8", stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=120, check=False,
        )
        assert result.returncode == 1, result.stderr
        assert "Traceback" not in result.stderr
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        assert len(lines) == 1


class TestC1Enospc:
    @needs_dev_full
    def test_status_json_to_dev_full(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        with open("/dev/full", "wb") as full:
            result = subprocess.run(
                [sys.executable, "-B", "-m", "amussis", "status", "--json"],
                cwd=root, env=_cli_env(root, tmp_path), text=True,
                encoding="utf-8", stdout=full, stderr=subprocess.PIPE,
                timeout=120, check=False,
            )
        assert result.returncode == 1
        assert "Traceback" not in result.stderr


# --------------------------------------------------------------------------
# C2: LockTimeoutError must not be rewrapped to exit 1.
# --------------------------------------------------------------------------


class TestC2LockTimeout:
    def test_mutate_state_or_exit_reraises_lock_timeout(self, monkeypatch):
        from amussis.app.commands.helpers import state_persistence

        def _locked(_fn, _path):
            raise LockTimeoutError("Could not acquire state lock within 30.0s")

        monkeypatch.setattr(state_persistence, "mutate_state", _locked)
        with pytest.raises(LockTimeoutError):
            state_persistence.mutate_state_or_exit(lambda s: s, Path("x.json"))

    def test_save_config_or_exit_reraises_lock_timeout(self, monkeypatch):
        from amussis.app.commands.helpers import state_persistence

        def _locked(_config):
            raise LockTimeoutError("Could not acquire config lock")

        monkeypatch.setattr(state_persistence.config_mod, "save_config", _locked)
        with pytest.raises(LockTimeoutError):
            state_persistence.save_config_or_exit({})

    def test_plan_state_transaction_reraises_lock_timeout(self, monkeypatch):
        from amussis.app.commands.plan.override import io as plan_io

        def _locked(_fn, _state, plan_path=None):
            raise LockTimeoutError("Could not acquire plan lock within 30.0s")

        monkeypatch.setattr(plan_io, "mutate_state_and_plan", _locked)
        with pytest.raises(LockTimeoutError):
            plan_io.plan_state_transaction(lambda s, p: None)

    def test_config_migrate_reraises_lock_timeout(self, monkeypatch, tmp_path):
        import amussis.app.commands.config as config_mod

        def _locked(**_kwargs):
            raise LockTimeoutError("Could not acquire operator config lock")

        monkeypatch.setattr(config_mod, "migrate_operator_scope", _locked)
        args = argparse.Namespace(operator_scope=True, yes=False)
        with pytest.raises(LockTimeoutError):
            config_mod.cmd_config(
                argparse.Namespace(
                    config_action="migrate", operator_scope=True, yes=False
                )
            )

    def test_config_lever_reraises_lock_timeout(self, monkeypatch, tmp_path):
        import amussis.app.commands.config as config_mod

        args = argparse.Namespace(
            config_key="target_strict_score",
            config_value="95",
            attest=_ATTEST,
            attest_from=None,
        )

        def _locked(_fn):
            raise LockTimeoutError("Could not acquire operator config lock")

        monkeypatch.setattr(config_mod, "mutate_operator_config", _locked)
        monkeypatch.setattr(
            config_mod, "record_attested_lever", lambda *a, **k: None
        )
        monkeypatch.setattr(config_mod, "save_config_or_exit", lambda c: None)
        monkeypatch.setattr(
            config_mod, "command_runtime",
            lambda _a: argparse.Namespace(
                state={"work_items": {}}, state_path=None, config={}
            ),
        )
        with pytest.raises(LockTimeoutError):
            config_mod._config_set_lever(
                args, config_mod._OPERATOR_LEVER_GATES["target_strict_score"],
                "95",
            )


# --------------------------------------------------------------------------
# C3: status --json handler-time refusals emit exactly one document.
# --------------------------------------------------------------------------


class TestC3StatusJsonRefusals:
    def test_unknown_lang_emits_document(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        result = _run_cli(tmp_path, root, "--lang", "klingon", "status", "--json")
        assert result.returncode == EXIT_USAGE
        payload = json.loads(result.stdout)
        assert payload["error"]["exit_code"] == EXIT_USAGE
        assert payload["error"]["code"] == "usage"

    def test_by_language_with_lang_emits_document(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        result = _run_cli(
            tmp_path, root, "--lang", "python", "status", "--json",
            "--by-language",
        )
        assert result.returncode == EXIT_USAGE
        payload = json.loads(result.stdout)
        assert payload["error"]["exit_code"] == EXIT_USAGE


# --------------------------------------------------------------------------
# C5: prepare no-files exits 2; malformed packet stays 1.
# --------------------------------------------------------------------------


class TestC5PrepareExitCodes:
    def test_no_files_exits_usage(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        result = _run_cli(
            tmp_path, root, "review", "--prepare", "--path", "missing-dir"
        )
        assert result.returncode == EXIT_USAGE, result.stdout + result.stderr

    def test_prepare_unit_splits(self, monkeypatch):
        from amussis.app.commands.review import prepare as prepare_mod

        def _raise(message):
            def _build(**_kwargs):
                raise ValueError(message)

            return _build

        state: dict = {}
        lang = argparse.Namespace(name="python")
        args = argparse.Namespace(path=".")

        monkeypatch.setattr(
            prepare_mod, "build_review_packet_payload",
            _raise("no files found at path '.'. Nothing to review."),
        )
        with pytest.raises(CommandError) as no_files:
            prepare_mod.do_prepare(args, state, lang, None, config={})
        assert no_files.value.exit_code == EXIT_USAGE

        monkeypatch.setattr(
            prepare_mod, "build_review_packet_payload",
            _raise("malformed packet context: dimensions are broken"),
        )
        with pytest.raises(CommandError) as malformed:
            prepare_mod.do_prepare(args, state, lang, None, config={})
        assert malformed.value.exit_code == EXIT_FAILURE


# --------------------------------------------------------------------------
# C7: bare invocation exits 2 with help on stderr.
# --------------------------------------------------------------------------


class TestC7BareInvocation:
    def test_bare_top_level_exits_2_help_on_stderr(self, tmp_path: Path):
        root = _fixture_project(tmp_path)
        result = _run_cli(tmp_path, root)
        assert result.returncode == EXIT_USAGE
        assert result.stdout == ""
        assert "usage:" in result.stderr

    def test_help_flag_still_exits_0_stdout(self, tmp_path: Path):
        root = _fixture_project(tmp_path)
        result = _run_cli(tmp_path, root, "--help")
        assert result.returncode == 0
        assert "usage:" in result.stdout


# --------------------------------------------------------------------------
# C8: colorize gates on the stderr stream at stderr print sites.
# --------------------------------------------------------------------------


class TestC8ColorizeStream:
    """Stderr call sites must gate colour on stderr, not the stdout default.

    Spied at the ``colorize`` seam each module looks the name up through:
    the pin is that ``stream=sys.stderr`` (or an equivalent truthy stderr
    handle) reaches the policy, so a piped stdout cannot strip colour from
    a TTY stderr (and vice versa).
    """

    def test_checkout_warning_gates_on_stderr(self, monkeypatch):
        import amussis.cli as cli_mod

        seen: dict = {}

        def _spy(text, color, *, stream=None):
            seen["stream"] = stream
            return text

        monkeypatch.setattr(cli_mod, "colorize", _spy)
        monkeypatch.setattr(
            cli_mod, "_running_installed_package_from_checkout", lambda **k: True
        )
        monkeypatch.setattr(cli_mod, "get_project_root", lambda: Path("/tmp"))
        cli_mod._warn_if_running_installed_package_from_checkout()
        assert seen["stream"] is sys.stderr

    def test_attestation_warning_gates_on_stderr(self, monkeypatch):
        from amussis.app.commands.helpers import attestation

        seen: dict = {}

        def _spy(text, color, *, stream=None):
            seen["stream"] = stream
            return text

        monkeypatch.setattr(attestation, "colorize", _spy)
        attestation._emit_warning("hello")
        assert seen["stream"] is sys.stderr

        seen.clear()
        attestation.show_attestation_requirement("Plan resolve", None, "ex")
        assert seen["stream"] is sys.stderr

    def test_query_warning_gates_on_stderr(self, monkeypatch):
        from amussis.app.commands.helpers import query as query_mod
        from amussis.base.output.contract import OutputResult

        seen: dict = {}

        def _spy(text, color, *, stream=None):
            seen["stream"] = stream
            return text

        monkeypatch.setattr(query_mod, "colorize", _spy)

        class _FailingCore(query_mod.QueryWriter):
            def write(self, data):  # noqa: D102
                return OutputResult(ok=False, status="error", message="disk")

        writer = _FailingCore(query_file=Path("q.json"))
        writer.write_best_effort({}, context="ctx")
        assert seen["stream"] is sys.stderr


# --------------------------------------------------------------------------
# C9 / UX-F6.2: review non-coverage modes refuse --format json (exit 2).
# --------------------------------------------------------------------------


class TestC9ReviewFormatRefusal:
    @pytest.mark.parametrize(
        "extra",
        [
            ["--merge"],
            ["--validate-import", "missing.json"],
            ["--prepare"],
            ["--import", "missing.json"],
        ],
    )
    def test_non_coverage_json_refused(self, tmp_path: Path, extra):
        root = _scanned_project(tmp_path)
        result = _run_cli(
            tmp_path, root, "review", *extra, "--format", "json"
        )
        assert result.returncode == EXIT_USAGE, (
            result.stdout + result.stderr
        )
        assert "--coverage" in result.stderr

    def test_coverage_json_still_accepted(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        result = _run_cli(
            tmp_path, root, "review", "--coverage", "--format", "json"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        json.loads(result.stdout)

    def test_terminal_modes_unaffected(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        refused = _run_cli(tmp_path, root, "review", "--merge")
        assert refused.returncode != EXIT_USAGE or "only available with" not in (
            refused.stderr
        )

    def test_refusal_emits_exactly_one_error_document(self, tmp_path: Path):
        """F6.2: a refused JSON caller gets the envelope, never empty stdout."""
        root = _scanned_project(tmp_path)
        result = _run_cli(
            tmp_path, root, "review", "--merge", "--format", "json"
        )
        assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
        error = json.loads(result.stdout)["error"]
        assert error["code"] == "usage"
        assert error["exit_code"] == EXIT_USAGE
        assert result.stdout.count('"error"') == 1


# --------------------------------------------------------------------------
# C10: guardrail advisories go to stderr when --output is set.
# --------------------------------------------------------------------------


class TestC10GuardrailStreams:
    def test_next_output_file_routes_guardrail_to_stderr(
        self, tmp_path: Path, monkeypatch
    ):
        import amussis.app.commands.next.cmd as next_cmd

        seen: dict = {}

        def _spy(*, plan=None, state=None, stream=None):
            seen["stream"] = stream
            return False

        monkeypatch.setattr(next_cmd, "print_triage_guardrail_info", _spy)
        monkeypatch.setattr(
            next_cmd, "command_runtime",
            lambda _a: argparse.Namespace(
                state={"work_items": {}}, settings=None, config={}
            ),
        )
        monkeypatch.setattr(next_cmd, "require_issue_inventory", lambda s: None)
        monkeypatch.setattr(next_cmd, "check_config_staleness", lambda c: None)
        monkeypatch.setattr(next_cmd, "load_plan", lambda: {})
        monkeypatch.setattr(next_cmd, "resolve_cluster_focus", lambda *a, **k: None)
        monkeypatch.setattr(
            next_cmd, "build_and_render_queue", lambda *a, **k: None
        )
        args = argparse.Namespace(format="terminal", output="out.json")
        next_cmd._render_next(args)
        assert seen["stream"] is sys.stderr

    def test_backlog_output_file_routes_guardrails_to_stderr(
        self, tmp_path: Path, monkeypatch
    ):
        import amussis.app.commands.backlog.cmd as backlog_cmd

        seen: dict = {}

        def _spy_info(*, plan=None, state=None, stream=None):
            seen["info_stream"] = stream
            return False

        def _spy_line(*, plan=None, state=None, stream=None):
            seen["line_stream"] = stream
            return False

        monkeypatch.setattr(backlog_cmd, "print_triage_guardrail_info", _spy_info)
        monkeypatch.setattr(backlog_cmd, "print_triage_state_line", _spy_line)
        monkeypatch.setattr(
            backlog_cmd, "command_runtime",
            lambda _a: argparse.Namespace(
                state={}, settings=None, config={}
            ),
        )
        monkeypatch.setattr(backlog_cmd, "require_issue_inventory", lambda s: None)
        monkeypatch.setattr(backlog_cmd, "check_config_staleness", lambda c: None)
        monkeypatch.setattr(backlog_cmd, "load_plan", lambda: {})
        monkeypatch.setattr(
            backlog_cmd, "build_and_render_queue", lambda *a, **k: None
        )
        args = argparse.Namespace(format="terminal", output="out.json")
        backlog_cmd.cmd_backlog(args)
        assert seen["info_stream"] is sys.stderr
        assert seen["line_stream"] is sys.stderr

    def test_terminal_flow_keeps_guardrail_on_stdout(
        self, tmp_path: Path, monkeypatch
    ):
        """Without ``--output`` the advisory stays in the terminal flow."""
        import amussis.app.commands.next.cmd as next_cmd

        seen: dict = {}

        def _spy(*, plan=None, state=None, stream=None):
            seen["stream"] = stream
            return False

        monkeypatch.setattr(next_cmd, "print_triage_guardrail_info", _spy)
        monkeypatch.setattr(
            next_cmd, "command_runtime",
            lambda _a: argparse.Namespace(
                state={"work_items": {}}, settings=None, config={}
            ),
        )
        monkeypatch.setattr(next_cmd, "require_issue_inventory", lambda s: None)
        monkeypatch.setattr(next_cmd, "check_config_staleness", lambda c: None)
        monkeypatch.setattr(next_cmd, "load_plan", lambda: {})
        monkeypatch.setattr(next_cmd, "resolve_cluster_focus", lambda *a, **k: None)
        monkeypatch.setattr(
            next_cmd, "build_and_render_queue", lambda *a, **k: None
        )
        args = argparse.Namespace(format="terminal", output=None)
        next_cmd._render_next(args)
        assert seen["stream"] is sys.stdout


# --------------------------------------------------------------------------
# C11: dev workflow joins the error-document funnel.
# --------------------------------------------------------------------------


class TestC11DevWorkflowFunnel:
    def test_wants_document_for_workflow_json(self):
        import amussis.cli as cli_mod

        args = argparse.Namespace(
            command="dev", dev_action="workflow", format="json", json=True
        )
        assert cli_mod._wants_error_document(args, handler_started=True) is True

    def test_wants_document_rejects_scaffold_json(self):
        import amussis.cli as cli_mod

        args = argparse.Namespace(
            command="dev", dev_action="scaffold-lang", format="json", json=True
        )
        assert cli_mod._wants_error_document(args, handler_started=True) is False


# --------------------------------------------------------------------------
# UX-F6.1: plan resolve --format json emits one result document.
# --------------------------------------------------------------------------


class TestResolveJsonDocument:
    def test_resolve_via_cli_emits_document(self, tmp_path: Path):
        root, issue_id = _plan_project(tmp_path)
        result = _run_cli(
            tmp_path, root,
            "plan", "resolve", issue_id,
            "--note", _NOTE,
            "--attest", _ATTEST,
            "--json",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert issue_id in payload["resolved"]
        assert "gate" in payload
        assert "next" in payload

    def test_resolve_json_dead_stderr_keeps_document(
        self, tmp_path: Path
    ):
        """C12 on the new surface: dead stderr must not fail a success.

        Portable form: the child replaces ``sys.stderr`` with an object
        whose writes and flush fail, and leaves a partial line buffered,
        before dispatch — the exact conditions under which a dead channel
        used to convert exit 0 into interpreter-shutdown rc 120. The
        POSIX mirror at ``TestC1Enospc`` keeps the real-device evidence.
        """
        root, issue_id = _plan_project(tmp_path)
        code = (
            "import runpy, sys\n"
            "class _Dead:\n"
            "    encoding = 'utf-8'\n"
            "    errors = 'strict'\n"
            "    def write(self, text):\n"
            "        raise BrokenPipeError(32, 'Broken pipe')\n"
            "    def flush(self):\n"
            "        raise BrokenPipeError(32, 'Broken pipe')\n"
            "    def writable(self):\n"
            "        return True\n"
            "    def isatty(self):\n"
            "        return False\n"
            "    def fileno(self):\n"
            "        raise OSError('no fd')\n"
            "sys.argv = ['amussis', 'plan', 'resolve', sys.argv[1], "
            "'--note', sys.argv[2], '--attest', sys.argv[3], '--json']\n"
            "sys.stderr = _Dead()\n"
            "try:\n"
            "    runpy.run_module('amussis', run_name='__main__')\n"
            "except SystemExit as exc:\n"
            "    sys.exit(exc.code)\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, issue_id, _NOTE, _ATTEST],
            cwd=root, env=_cli_env(root, tmp_path), text=True,
            encoding="utf-8", stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=120, check=False,
        )
        assert result.returncode == 0, result.stdout
        payload = json.loads(result.stdout)
        assert payload["resolved"] == [issue_id]

    def test_resolve_json_workflow_handled_emits_actual_ids(
        self, monkeypatch, capsys
    ):
        """Workflow-only resolve: the doc names this invocation's ids.

        The handled path writes no query entry, so building the document
        from a re-read entry would emit a stale payload; the outcome is
        threaded from the flow instead.
        """
        import amussis.app.commands.plan.override.resolve_cmd as resolve_cmd_mod
        import amussis.app.commands.plan.override.resolve_workflow as workflow_mod
        import amussis.engine._plan.operations.workflow_resolution as workflow_resolution_mod

        plan = {"queue_order": ["triage::observe"], "clusters": {}}
        monkeypatch.setattr(workflow_mod, "load_plan", lambda: plan)
        monkeypatch.setattr(
            workflow_mod, "blocked_triage_stages", lambda _plan: {}
        )
        monkeypatch.setattr(
            workflow_resolution_mod,
            "purge_ids",
            lambda _plan, ids: None,
        )
        monkeypatch.setattr(
            workflow_resolution_mod,
            "auto_complete_steps",
            lambda _plan: ["step complete"],
        )
        monkeypatch.setattr(
            workflow_mod, "append_log_entry", lambda *_a, **_k: None
        )
        monkeypatch.setattr(workflow_mod, "save_plan", lambda *_a, **_k: None)
        args = argparse.Namespace(
            patterns=["triage::observe"], attest=None, note=None,
            confirm=False, force_resolve=False, state=None, lang=None,
            path=".", exclude=None, json=True,
        )
        resolve_cmd_mod.cmd_plan_resolve(args)
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["resolved"] == ["triage::observe"]
        assert payload["next"] == "amussis next"
        assert "Resolved: triage::observe" in captured.err

    def test_resolve_json_stdout_is_only_the_document(
        self, tmp_path: Path
    ):
        root, issue_id = _plan_project(tmp_path)
        result = _run_cli(
            tmp_path, root,
            "plan", "resolve", issue_id,
            "--note", _NOTE,
            "--attest", _ATTEST,
            "--json",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["resolved"] == [issue_id]
        assert "Resolved:" not in result.stdout


# --------------------------------------------------------------------------
# UX-F6.3: status --json carries the strict_target block.
# --------------------------------------------------------------------------


class TestBareGroupDefaults:
    """cli.md bare claims, pinned to live truth (final-gate overclaim fix).

    Bare ``config``/``plugins`` print a default view and
    exit 0; bare ``plan``/``zone`` dispatch to scan-gated views and refuse
    exit 3 unscanned; bare ``dev`` is a usage error (exit 2).
    """

    @pytest.mark.parametrize(
        ("group", "expected"),
        [
            ("config", 0),
            ("plugins", 0),
            ("plan", 3),
            ("zone", 3),
            ("dev", 2),
        ],
    )
    def test_bare_group_exit(self, tmp_path: Path, group: str, expected: int):
        root = _fixture_project(tmp_path)
        result = _run_cli(tmp_path, root, group)
        assert result.returncode == expected, result.stdout + result.stderr


class TestStatusTargetField:
    def test_status_json_carries_strict_target(self, tmp_path: Path):
        root = _scanned_project(tmp_path)
        operator = tmp_path / "operator-config.json"
        operator.write_text(
            json.dumps({"target_strict_score": 95}), encoding="utf-8"
        )
        result = _run_cli(tmp_path, root, "status", "--json")
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["strict_target"]["target"] == 95.0

    def test_by_language_json_carries_strict_target(self, tmp_path: Path):
        """Both envelope forms carry the block (no ``null`` by-language)."""
        root = _scanned_project(tmp_path)
        operator = tmp_path / "operator-config.json"
        operator.write_text(
            json.dumps({"target_strict_score": 95}), encoding="utf-8"
        )
        result = _run_cli(tmp_path, root, "status", "--by-language", "--json")
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["strict_target"]["target"] == 95.0
        assert payload["strict_target"]["current"] is not None
