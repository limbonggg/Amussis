"""Tests for amussis.app.commands.plan.cmd — plan generation command."""

import pytest

import amussis.app.commands.plan.cmd as plan_cmd
import amussis.engine.planning as plan_mod
from amussis.app.commands.plan.cmd import cmd_plan_output
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_FAILURE,
    EXIT_USAGE,
    CommandError,
    ScanRequiredError,
    UsageError,
)

# ---------------------------------------------------------------------------
# Module-level sanity
# ---------------------------------------------------------------------------





# ---------------------------------------------------------------------------
# cmd_plan_output behaviour
# ---------------------------------------------------------------------------


class TestCmdPlanOutput:
    """Test plan command with mocked state."""

    def test_no_scan_prints_warning(self, monkeypatch, capsys):
        """When no scan has been performed, should print a warning."""
        monkeypatch.setattr(
            plan_cmd,
            "command_runtime",
            lambda args: type("Ctx", (), {"state": {
                "issues": {},
                "last_scan": None,
            }})(),
        )

        class FakeArgs:
            lang = None
            path = "."
            output = None

        # No scan is a workflow gate (reference/cli.md#exit-codes), so exit 3
        # with the remedy on stderr -- never prose on stdout with exit 0.
        with pytest.raises(ScanRequiredError) as excinfo:
            cmd_plan_output(FakeArgs())
        assert excinfo.value.exit_code == EXIT_BLOCKED
        assert "No scans yet" in excinfo.value.message
        assert "Run: amussis scan" in excinfo.value.message
        assert capsys.readouterr().out == ""

    def test_writes_to_output_file(self, monkeypatch, tmp_path):
        """When --output is specified, plan should be written to file."""
        monkeypatch.setattr(
            plan_cmd,
            "command_runtime",
            lambda args: type("Ctx", (), {"state": {
                "issues": {},
                "last_scan": "2025-01-01",
            }, "config": {}})(),
        )
        monkeypatch.setattr(
            plan_mod, "generate_plan_md", lambda state: "# Plan\n\nNothing to do."
        )

        output_path = tmp_path / "plan.md"

        class FakeArgs:
            lang = None
            path = "."
            output = str(output_path)

        cmd_plan_output(FakeArgs())
        assert output_path.exists()
        content = output_path.read_text()
        assert "# Plan" in content
        assert "Nothing to do." in content
        assert output_path.name == "plan.md"

    def test_refuses_to_overwrite_existing_output(self, monkeypatch, tmp_path, capsys):
        """An existing --output file is a usage refusal (exit 2), not a printed
        note followed by exit 0."""
        monkeypatch.setattr(
            plan_cmd,
            "command_runtime",
            lambda args: type("Ctx", (), {"state": {
                "issues": {},
                "last_scan": "2025-01-01",
            }, "config": {}})(),
        )
        monkeypatch.setattr(
            plan_mod, "generate_plan_md", lambda state: "# Plan\n\nNothing to do."
        )

        output_path = tmp_path / "plan.md"
        output_path.write_text("keep me")

        class FakeArgs:
            lang = None
            path = "."
            output = str(output_path)

        with pytest.raises(UsageError, match="already exists") as excinfo:
            cmd_plan_output(FakeArgs())
        assert excinfo.value.exit_code == EXIT_USAGE
        assert capsys.readouterr().out == ""
        assert output_path.read_text() == "keep me"

    def test_prints_plan_when_no_output(self, monkeypatch, capsys):
        """When no --output, plan should be printed to stdout."""
        monkeypatch.setattr(
            plan_cmd,
            "command_runtime",
            lambda args: type("Ctx", (), {"state": {
                "issues": {},
                "last_scan": "2025-01-01",
            }, "config": {}})(),
        )
        monkeypatch.setattr(
            plan_mod, "generate_plan_md", lambda state: "# Plan\n\n## Tier 1"
        )

        class FakeArgs:
            lang = None
            path = "."
            output = None

        cmd_plan_output(FakeArgs())
        captured = capsys.readouterr()
        out = captured.out
        assert "# Plan" in out
        assert "## Tier 1" in out
        assert out.startswith("# Plan")
        assert captured.err == ""

    def test_write_failure_is_a_command_error(self, monkeypatch, tmp_path, capsys):
        """A requested plan file that was not written must fail the command.

        The write sat in a ``try`` whose ``except OSError`` only warned, so
        ``plan --output F`` exited 0 without creating F -- a wrapper then read a
        plan that did not exist. ``next --output`` and ``show --output`` raise
        CommandError here; plan now matches.
        """
        monkeypatch.setattr(
            plan_cmd,
            "command_runtime",
            lambda args: type("Ctx", (), {"state": {
                "issues": {},
                "last_scan": "2025-01-01",
            }, "config": {}})(),
        )
        monkeypatch.setattr(
            plan_mod, "generate_plan_md", lambda state: "# Plan\n\nNothing to do."
        )

        def broken_write(path, content):
            del path, content
            raise OSError("No space left on device")

        monkeypatch.setattr(plan_cmd, "safe_write_text", broken_write)

        class FakeArgs:
            lang = None
            path = "."
            output = str(tmp_path / "plan.md")

        with pytest.raises(CommandError) as excinfo:
            cmd_plan_output(FakeArgs())

        assert excinfo.value.exit_code == EXIT_FAILURE
        assert "Could not write plan to" in excinfo.value.message
        assert "No space left on device" in excinfo.value.message
        assert capsys.readouterr().out == ""
        assert not (tmp_path / "plan.md").exists()

class TestCmdPlanDispatch:
    """``cmd_plan`` must not answer an unknown action with prose and exit 0."""

    def test_unknown_action_is_a_usage_refusal(self, capsys):
        args = type("Args", (), {"plan_action": "not-an-action"})()

        with pytest.raises(UsageError) as excinfo:
            plan_cmd.cmd_plan(args)

        assert excinfo.value.exit_code == EXIT_USAGE
        assert "Unknown plan action: not-an-action" in excinfo.value.message
        assert "amussis plan --help" in excinfo.value.message
        assert capsys.readouterr().out == ""

    def test_no_action_generates_the_markdown_plan(self, monkeypatch, capsys):
        called: list[object] = []
        monkeypatch.setattr(plan_cmd, "_cmd_plan_generate", called.append)

        args = type("Args", (), {"plan_action": None})()
        plan_cmd.cmd_plan(args)

        assert called == [args]
        capsys.readouterr()
