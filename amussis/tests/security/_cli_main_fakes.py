"""Shared fakes for driving ``cli.main`` without the real CLI stack."""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import Callable

import pytest

import amussis.cli as cli_mod


class _FakeParser:
    def __init__(self, command: str) -> None:
        self._command = command

    def parse_args(self, argv=None):
        return argparse.Namespace(
            command=self._command,
            log_level=None,
            trust_plugins=False,
            state=None,
        )

    def print_help(self):  # pragma: no cover - not reached
        raise AssertionError("help should not be printed")


def install_cli_main_fakes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    command: str,
    handler: Callable[[argparse.Namespace], None],
) -> None:
    """Patch ``cli.main`` collaborators to call *handler* for *command*."""

    @contextlib.contextmanager
    def _fake_runtime_scope(*_args, **_kwargs):
        yield argparse.Namespace(project_root=None, plan_file=None)

    monkeypatch.setattr(cli_mod, "create_parser", lambda: _FakeParser(command))
    monkeypatch.setattr(cli_mod, "runtime_scope", _fake_runtime_scope)
    monkeypatch.setattr(cli_mod, "configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(
        cli_mod, "_refuse_untrusted_state_dir", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(cli_mod, "_load_shared_runtime", lambda _args: None)
    monkeypatch.setattr(cli_mod, "_resolve_default_path", lambda _args: None)
    monkeypatch.setattr(
        cli_mod, "_warn_if_running_installed_package_from_checkout", lambda: None
    )
    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _name: handler)
