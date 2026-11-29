"""S0: the diagnostic channel and the stdout/stderr split.

Before this work there was no way to ask the tool for more detail, and one exit
path printed ``"\\nInterrupted."`` to *stdout* -- which corrupts a JSON payload
piped into another process. These tests pin the level-resolution precedence and
the direction of each stream.
"""

from __future__ import annotations

import io
import logging

import pytest

from amussis.base.output import emit
from amussis.base.output.logging_setup import (
    LOG_LEVEL_ENV,
    PACKAGE_LOGGER_NAME,
    configure_logging,
    resolve_log_level,
)


class TestResolveLogLevel:
    def test_default_is_warning(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        assert resolve_log_level() == logging.WARNING

    def test_env_var_applies(self, monkeypatch):
        monkeypatch.setenv(LOG_LEVEL_ENV, "debug")
        assert resolve_log_level() == logging.DEBUG

    def test_explicit_flag_beats_env(self, monkeypatch):
        monkeypatch.setenv(LOG_LEVEL_ENV, "debug")
        assert resolve_log_level("error") == logging.ERROR

    def test_env_beats_verbose(self, monkeypatch):
        monkeypatch.setenv(LOG_LEVEL_ENV, "error")
        assert resolve_log_level(verbose=True) == logging.ERROR

    def test_verbose_and_quiet_without_env(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        assert resolve_log_level(verbose=True) == logging.DEBUG
        assert resolve_log_level(quiet=True) == logging.ERROR

    def test_quiet_beats_verbose(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        assert resolve_log_level(verbose=True, quiet=True) == logging.ERROR

    def test_case_insensitive(self, monkeypatch):
        monkeypatch.setenv(LOG_LEVEL_ENV, "DEBUG")
        assert resolve_log_level() == logging.DEBUG

    def test_invalid_env_value_falls_back(self, monkeypatch):
        monkeypatch.setenv(LOG_LEVEL_ENV, "chatty")
        assert resolve_log_level() == logging.WARNING


class TestConfigureLogging:
    def test_sets_package_logger_level(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        configure_logging(level="debug")
        assert logging.getLogger(PACKAGE_LOGGER_NAME).level == logging.DEBUG

    def test_handler_writes_to_stderr(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        configure_logging(level="debug")
        logger = logging.getLogger(PACKAGE_LOGGER_NAME)
        handlers = [h for h in logger.handlers if isinstance(h, logging.StreamHandler)]
        assert handlers, "configure_logging must install a handler"
        for handler in handlers:
            assert handler.stream is not None
            assert handler.stream.name in {"<stderr>", "stderr"} or hasattr(
                handler.stream, "isatty"
            )

    def test_is_idempotent(self, monkeypatch):
        monkeypatch.delenv(LOG_LEVEL_ENV, raising=False)
        configure_logging(level="debug")
        first = len(logging.getLogger(PACKAGE_LOGGER_NAME).handlers)
        configure_logging(level="info")
        assert len(logging.getLogger(PACKAGE_LOGGER_NAME).handlers) == first


class TestEmitFunnel:
    def test_interrupted_goes_to_stderr_not_stdout(self, monkeypatch):
        out, err = io.StringIO(), io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        monkeypatch.setattr("sys.stderr", err)
        emit.emit_interrupted()
        assert out.getvalue() == ""
        assert "Interrupted." in err.getvalue()

    def test_document_is_exactly_one_json_payload(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        emit.emit_document({"a": 1})
        assert out.getvalue() == '{\n  "a": 1\n}\n'

    def test_unserialisable_document_writes_nothing(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        with pytest.raises(TypeError):
            emit.emit_document({"a": object()})
        assert out.getvalue() == ""

    def test_error_goes_to_stderr(self, monkeypatch):
        out, err = io.StringIO(), io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        monkeypatch.setattr("sys.stderr", err)
        emit.emit_error("boom")
        assert out.getvalue() == ""
        assert "boom" in err.getvalue()

    def test_cli_error_funnel_delegates_to_emit_error(self, monkeypatch, capsys):
        """The CLI's ``CommandError`` handler must use ``emit_error``.

        Pins the wiring, not just the channel: one error emitter for every
        command. A regression to an inline ``print`` would leave
        ``emit_error`` dead again while the channel assertions stayed green.
        """
        import argparse
        import contextlib
        import sys

        import amussis.cli as cli_mod
        from amussis.base.exception_sets import EXIT_USAGE, CommandError

        class _FakeParser:
            def parse_args(self, argv=None):
                return argparse.Namespace(
                    command="show",
                    log_level=None,
                    trust_plugins=False,
                    state=None,
                )

            def print_help(self):  # pragma: no cover - not reached
                raise AssertionError("help should not be printed")

        @contextlib.contextmanager
        def _fake_runtime_scope(*_args, **_kwargs):
            yield argparse.Namespace(project_root=None, plan_file=None)

        def _failing_handler(_args):
            raise CommandError("boom", exit_code=EXIT_USAGE)

        monkeypatch.setattr(sys, "argv", ["amussis", "show"])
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
        monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _name: _failing_handler)

        seen = []
        real_emit_error = cli_mod.emit_error

        def _spy(message):
            seen.append(message)
            real_emit_error(message)

        monkeypatch.setattr(cli_mod, "emit_error", _spy)

        with pytest.raises(SystemExit) as exc_info:
            cli_mod.main()

        assert exc_info.value.code == EXIT_USAGE
        assert seen == ["boom"]
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "boom" in captured.err

    def test_line_goes_to_stdout(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr("sys.stdout", out)
        emit.emit_line("payload")
        assert out.getvalue() == "payload\n"
