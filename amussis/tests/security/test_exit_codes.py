"""S4: the exit-code taxonomy.

Callers script against these numbers, so they are a contract, not an
implementation detail. Before this work every exception exited ``1`` unless a
raise site passed ``exit_code=`` explicitly, which made "blocked" and "bad
usage" indistinguishable from "the check found problems".
"""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock

import pytest

from amussis.base import exception_sets
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_FAILURE,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_USAGE,
    CommandError,
    PacketValidationError,
    PlanGateBlockedError,
    RunnerTimeoutError,
    ScanQueueBlockedError,
    ScanRequiredError,
    TriageValidationError,
    UsageError,
)


class TestConstants:
    def test_values_are_stable(self):
        assert (EXIT_OK, EXIT_FAILURE, EXIT_USAGE, EXIT_BLOCKED) == (0, 1, 2, 3)

    def test_interrupted_is_128_plus_sigint(self):
        assert EXIT_INTERRUPTED == 130

    def test_every_error_class_is_exported(self):
        """``__all__`` is the module's public surface; keep it honest.

        Two classes were missing from it while every caller used direct
        imports, so nothing failed. A new error class that nobody exports is
        the kind of drift that only shows up when a wildcard import or a
        documentation generator walks the list.
        """
        defined = {
            name
            for name, obj in inspect.getmembers(exception_sets, inspect.isclass)
            if issubclass(obj, CommandError) and obj is not CommandError
        }
        missing = defined - set(exception_sets.__all__)
        assert not missing, f"error classes missing from __all__: {sorted(missing)}"

    def test_constants_are_exported(self):
        for name in (
            "EXIT_OK",
            "EXIT_FAILURE",
            "EXIT_USAGE",
            "EXIT_BLOCKED",
            "EXIT_INTERRUPTED",
        ):
            assert name in exception_sets.__all__


class TestClassDefaults:
    @pytest.mark.parametrize(
        ("exc_type", "exit_code", "code"),
        [
            (CommandError, EXIT_FAILURE, "failure"),
            (PacketValidationError, EXIT_USAGE, "usage"),
            (ScanQueueBlockedError, EXIT_BLOCKED, "blocked"),
            (PlanGateBlockedError, EXIT_BLOCKED, "blocked"),
            (ScanRequiredError, EXIT_BLOCKED, "blocked"),
            (TriageValidationError, EXIT_USAGE, "usage"),
            (UsageError, EXIT_USAGE, "usage"),
            (RunnerTimeoutError, EXIT_FAILURE, "failure"),
        ],
    )
    def test_default_exit_code(self, exc_type, exit_code, code):
        exc = exc_type("boom")
        assert exc.exit_code == exit_code
        assert exc.code == code

    def test_subclass_defaults_are_class_level(self):
        assert PacketValidationError.default_exit_code == EXIT_USAGE
        assert ScanQueueBlockedError.default_exit_code == EXIT_BLOCKED


class TestExplicitOverride:
    def test_override_wins(self):
        assert CommandError("x", exit_code=7).exit_code == 7

    def test_override_does_not_change_the_class(self):
        CommandError("x", exit_code=7)
        assert CommandError("y").exit_code == EXIT_FAILURE

    def test_override_leaves_the_category_alone(self):
        """A bespoke number must not silently relabel what went wrong."""
        exc = ScanQueueBlockedError("x", exit_code=9)
        assert exc.exit_code == 9
        assert exc.code == "blocked"


class TestDetails:
    """Structured extras must survive without polluting the message."""

    def test_details_default_to_empty(self):
        assert CommandError("x").details == {}

    def test_details_are_copied_not_aliased(self):
        payload = {"child_exit_code": 5}
        exc = CommandError("x", details=payload)
        payload["child_exit_code"] = 99
        assert exc.details == {"child_exit_code": 5}


class TestRealRaiseSites:
    """Pin the exit-code behaviour at the raise sites, not in the source text.

    These used to read ``external.py`` and ``cli.py`` as text and assert on
    substrings, so a comment edit failed them and a behaviour change that kept
    the strings passed them. They now drive the real code paths.
    """

    def test_external_review_does_not_reuse_the_child_exit_code(
        self, tmp_path, monkeypatch
    ):
        """A child's status can be any value, including one with another meaning.

        The follow-up scan exits 7; the CLI must report its own ``EXIT_FAILURE``
        and carry the child's number in ``details`` instead of adopting it.
        """
        import hashlib
        import json
        from datetime import UTC, datetime, timedelta
        from pathlib import Path

        import amussis.app.commands.review.external as external_mod
        import amussis.intelligence.review.runtime.paths as runtime_paths_mod
        from amussis.state import empty_state as build_empty_state

        session_dir = tmp_path / "sessions" / "ext_x"
        session_dir.mkdir(parents=True, exist_ok=True)
        blind = tmp_path / "blind.json"
        blind.write_text(json.dumps({"command": "review"}))
        now = datetime.now(UTC)
        session_path = session_dir / "session.json"
        session_path.write_text(
            json.dumps(
                {
                    "session_id": "ext_x",
                    "status": "open",
                    "runner": "claude",
                    "created_at": now.isoformat(),
                    "expires_at": (now + timedelta(hours=2)).isoformat(),
                    "token": "secret-token",
                    "attest": external_mod.EXTERNAL_ATTEST_TEXT,
                    "blind_packet_path": str(blind),
                    "packet_sha256": hashlib.sha256(blind.read_bytes()).hexdigest(),
                }
            )
        )
        issues = tmp_path / "issues.json"
        issues.write_text(
            json.dumps(
                {
                    "session": {"id": "ext_x", "token": "secret-token"},
                    "provenance": {"kind": "fake"},
                    "assessments": {"naming_quality": 100},
                    "issues": [],
                }
            )
        )

        monkeypatch.setattr(runtime_paths_mod, "EXTERNAL_SESSION_ROOT", tmp_path / "sessions")
        monkeypatch.setattr(external_mod, "do_import", lambda *_a, **_k: None)
        monkeypatch.setattr(external_mod, "run_followup_scan", lambda **_k: 7)

        lang = MagicMock()
        lang.name = "python"

        with pytest.raises(CommandError) as exc_info:
            external_mod.do_external_submit(
                import_file=str(issues),
                session_id="ext_x",
                state=build_empty_state(),
                lang=lang,
                state_file=tmp_path / "state.json",
                config={},
                scan_after_import=True,
            )

        assert exc_info.value.exit_code == EXIT_FAILURE
        assert exc_info.value.details == {"child_exit_code": 7}

    def test_interrupted_handler_does_not_print_to_stdout(self, capsys):
        """A Ctrl-C during a machine payload must not corrupt stdout.

        The contract is the channel split: stdout stays clean and the notice
        lands on stderr. The exact notice wording is diagnostic prose, not a
        contract, so it is deliberately not pinned.
        """
        from amussis.base.output.emit import emit_interrupted

        emit_interrupted()

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.strip()

    def test_cli_uses_the_interrupted_exit_code(self, monkeypatch, capsys):
        """Scripts distinguish a Ctrl-C (130) from an ordinary failure (1)."""
        import argparse
        import contextlib

        import amussis.cli as cli_mod

        class _FakeParser:
            def parse_args(self, argv=None):
                return argparse.Namespace(
                    command="scan",
                    log_level=None,
                    trust_plugins=False,
                    state=None,
                )

            def print_help(self):  # pragma: no cover - not reached
                raise AssertionError("help should not be printed")

        @contextlib.contextmanager
        def _fake_runtime_scope(*_args, **_kwargs):
            yield argparse.Namespace(project_root=None, plan_file=None)

        def _interrupting_handler(_args):
            raise KeyboardInterrupt

        monkeypatch.setattr(cli_mod, "create_parser", lambda: _FakeParser())
        monkeypatch.setattr(cli_mod, "runtime_scope", _fake_runtime_scope)
        monkeypatch.setattr(cli_mod, "configure_logging", lambda **_kwargs: None)
        # The state-directory guard reads the checkout, whose layout is not
        # what this test is about; stub it like the runtime loader.
        monkeypatch.setattr(
            cli_mod, "_refuse_untrusted_state_dir", lambda *_args, **_kwargs: None
        )
        monkeypatch.setattr(cli_mod, "_load_shared_runtime", lambda _args: None)
        monkeypatch.setattr(cli_mod, "_resolve_default_path", lambda _args: None)
        monkeypatch.setattr(
            cli_mod, "_warn_if_running_installed_package_from_checkout", lambda: None
        )
        monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _name: _interrupting_handler)

        with pytest.raises(SystemExit) as exc_info:
            cli_mod.main()

        assert exc_info.value.code == EXIT_INTERRUPTED
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.strip()
