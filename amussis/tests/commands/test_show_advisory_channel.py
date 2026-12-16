"""The triage-staleness banner must not pollute a machine-readable stdout.

``show --output FILE`` writes the payload to a file and leaves stdout for the
caller, and ``show --format json`` writes the payload to stdout itself. A
diagnostic banner printed on stdout would land in that data stream
(``| jq`` breaks), so the command routes the advisory to stderr in those
modes and keeps it on stdout for the terminal surface.
"""

import io
import json
import sys
from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.guardrails as guardrails_mod
import amussis.app.commands.show.cmd as show_cmd_mod
import amussis.state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.show.cmd import cmd_show

BANNER = "STALE TRIAGE BANNER"


def _patch_common(monkeypatch, state):
    monkeypatch.setattr(
        show_cmd_mod,
        "command_runtime",
        lambda _args: CommandRuntime(
            config={},
            state=state,
            state_path="/tmp/fake-state.json",
        ),
    )
    monkeypatch.setattr(
        state_mod, "resolve_issue_noise_settings", lambda _cfg: (10, 0, None)
    )
    monkeypatch.setattr(
        state_mod, "apply_issue_noise_budget", lambda matches, **_k: (matches, {})
    )
    monkeypatch.setattr(show_cmd_mod, "compute_narrative", lambda *a, **k: {})
    monkeypatch.setattr(show_cmd_mod, "resolve_lang", lambda _args: None)
    monkeypatch.setattr(show_cmd_mod, "check_config_staleness", lambda _config: None)
    monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)
    monkeypatch.setattr(
        guardrails_mod, "triage_guardrail_messages", lambda **_kw: [BANNER]
    )


def _show_args(**overrides):
    args = SimpleNamespace(
        pattern="src/a.py",
        status="open",
        chronic=False,
        no_budget=True,
        output=None,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


class _Tty(io.StringIO):
    """A StringIO that reports as a terminal — the ``2>log`` redirect case."""

    def isatty(self) -> bool:
        return True


class TestGuardrailBannerChannel:
    def test_banner_follows_the_requested_stream(self, monkeypatch, capsys):
        monkeypatch.setattr(
            guardrails_mod, "triage_guardrail_messages", lambda **_kw: [BANNER]
        )

        guardrails_mod.print_triage_guardrail_info(stream=sys.stderr)

        captured = capsys.readouterr()
        assert captured.out == ""
        assert BANNER in captured.err

    def test_banner_defaults_to_stdout(self, monkeypatch, capsys):
        monkeypatch.setattr(
            guardrails_mod, "triage_guardrail_messages", lambda **_kw: [BANNER]
        )

        guardrails_mod.print_triage_guardrail_info()

        assert BANNER in capsys.readouterr().out

    def test_banner_routed_to_redirected_stream_drops_ansi(self, monkeypatch):
        """``cmd 2>log`` on a terminal stdout must not paint the log with escapes.

        ``colorize`` gates ANSI on the stream it is *told* about, defaulting to
        stdout. Under capsys both captured streams are non-TTY, so a TTY stdout
        must be simulated or the pre-fix code emits no escapes and the test is
        vacuous — routing the banner to a redirected non-TTY stream while stdout
        is the terminal is exactly the ``2>log`` case.
        """
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(
            guardrails_mod, "triage_guardrail_messages", lambda **_kw: [BANNER]
        )
        monkeypatch.setattr(sys, "stdout", _Tty())
        log = io.StringIO()

        guardrails_mod.print_triage_guardrail_info(stream=log)

        emitted = log.getvalue()
        assert BANNER in emitted
        assert "\x1b[" not in emitted


class TestShowAdvisoryChannel:
    def test_output_mode_keeps_the_banner_off_stdout(self, monkeypatch, capsys, tmp_path):
        _patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "src"},
        )

        cmd_show(_show_args(output=str(tmp_path / "out.json")))

        captured = capsys.readouterr()
        assert BANNER not in captured.out
        assert BANNER in captured.err

    def test_terminal_mode_keeps_the_banner_on_stdout(self, monkeypatch, capsys):
        _patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "src"},
        )

        cmd_show(_show_args())

        captured = capsys.readouterr()
        assert BANNER in captured.out

    @pytest.mark.parametrize(
        "overrides",
        [{"format": "json"}, {"json": True}],
        ids=["format-json", "json-flag"],
    )
    def test_json_mode_keeps_the_banner_off_stdout(
        self, monkeypatch, capsys, overrides
    ):
        """In JSON mode the banner is stderr prose; stdout is only the document.

        Both spellings are exercised because direct ``cmd_show`` callers
        may carry either field alone; either must reroute the advisory.
        ``json.loads`` of the whole stdout proves the banner left it.
        """
        _patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "src"},
        )

        cmd_show(_show_args(**overrides))

        captured = capsys.readouterr()
        assert BANNER not in captured.out
        assert BANNER in captured.err
        document = json.loads(captured.out)
        assert document["command"] == "show"
        assert document["total"] == 0
