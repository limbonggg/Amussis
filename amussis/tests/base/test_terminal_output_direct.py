from __future__ import annotations

import pytest

from amussis.base.output import terminal


@pytest.fixture(autouse=True)
def _color_capable_terminal(monkeypatch):
    """Colour assertions must not inherit the developer's terminal settings."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def test_no_color_flag_reads_environment_live(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert bool(terminal.NO_COLOR) is False
    monkeypatch.setenv("NO_COLOR", "1")
    assert bool(terminal.NO_COLOR) is True


class _FakeStream:
    def __init__(self, tty: bool) -> None:
        self._tty = tty
        self.buf: list[str] = []

    def isatty(self) -> bool:
        return self._tty

    def write(self, text: str) -> int:
        self.buf.append(text)
        return len(text)

    def flush(self) -> None:
        pass


def test_colorize_gates_on_the_stream_being_written(monkeypatch) -> None:
    """The TTY probe must follow the destination stream, not stdout.

    ``emit_error`` and ``log`` print to stderr: gating on stdout meant
    ``cmd 2>log`` wrote ANSI escapes into a file while ``cmd >out``
    dropped colour a TTY user should have seen.
    """
    monkeypatch.delenv("NO_COLOR", raising=False)

    assert terminal.colorize("x", "red", stream=_FakeStream(True)) == "\x1b[31mx\x1b[0m"
    assert terminal.colorize("x", "red", stream=_FakeStream(False)) == "x"

    monkeypatch.setattr(terminal.sys, "stdout", _FakeStream(True))
    assert terminal.colorize("x", "red") == "\x1b[31mx\x1b[0m"


def test_colorize_honors_term_dumb_on_a_tty(monkeypatch) -> None:
    """A TTY is not enough: ``TERM=dumb`` asks for no escape sequences."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")

    assert terminal.colorize("x", "red", stream=_FakeStream(True)) == "x"

    monkeypatch.setenv("TERM", "xterm-256color")
    assert terminal.colorize("x", "red", stream=_FakeStream(True)) == "\x1b[31mx\x1b[0m"


def test_colorize_honors_clicolor_zero_on_a_tty(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.setenv("CLICOLOR", "0")

    assert terminal.colorize("x", "red", stream=_FakeStream(True)) == "x"


def test_log_and_emit_error_pass_stderr_to_the_tty_gate(monkeypatch) -> None:
    """stderr-facing emitters gate colour on stderr's TTY-ness, not stdout's."""
    from amussis.base.output import emit

    monkeypatch.delenv("NO_COLOR", raising=False)
    fake_out = _FakeStream(False)
    fake_err = _FakeStream(True)
    monkeypatch.setattr(terminal.sys, "stdout", fake_out)
    monkeypatch.setattr(terminal.sys, "stderr", fake_err)

    terminal.log("status")
    emit.emit_error("boom")

    err = "".join(fake_err.buf)
    assert "\x1b[2m" in err
    assert "\x1b[31m" in err
    assert "status" in err and "boom" in err
    assert fake_out.buf == []


def test_fallback_error_and_warning_helpers_gate_on_stderr(monkeypatch) -> None:
    """The fallback emitters print to stderr, so their colour gate must use it."""
    from amussis.base.output import fallbacks

    monkeypatch.delenv("NO_COLOR", raising=False)
    fake_out = _FakeStream(False)
    fake_err = _FakeStream(True)
    monkeypatch.setattr(terminal.sys, "stdout", fake_out)
    monkeypatch.setattr(terminal.sys, "stderr", fake_err)

    fallbacks.print_error("boom")
    fallbacks.warn_best_effort("careful")

    err = "".join(fake_err.buf)
    assert "\x1b[31m" in err
    assert "\x1b[33m" in err
    assert "boom" in err and "careful" in err
    assert fake_out.buf == []


def test_safe_display_neutralises_control_characters() -> None:
    """A repo- or agent-supplied name cannot move the cursor or forge a line."""
    hostile = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nnext line"
    rendered = terminal.safe_display(hostile)

    assert "\x1b" not in rendered
    assert "\x07" not in rendered
    assert "\u202e" not in rendered
    assert "\n" not in rendered
    assert "FAKE" in rendered
    assert "next line" in rendered


def test_safe_display_caps_length_and_leaves_canonical_names_alone() -> None:
    assert terminal.safe_display("naming_quality") == "naming_quality"
    long_name = "a" * 200
    rendered = terminal.safe_display(long_name, limit=20)
    assert len(rendered) == 20
    assert rendered.endswith("\u2026")


def test_strip_terminal_controls_removes_the_whole_escape_class() -> None:
    """The parsing twin of ``safe_block`` deletes; it does not neutralise.

    One line carrying every class a CSI-only strip left behind: CSI, OSC (BEL-
    and ST-terminated), charset selection ``ESC ( B``, Fe ``ESC M``, Fs
    ``ESC 7``/``ESC 8``, a lone ESC, DEL, C1 ``\\x85``, a bidi override and a
    bare CR. A neutraliser would turn each into a space and leave the printable
    parameters (``[31m``) inside the token being parsed.
    """
    hostile = (
        "Layer\x1b[2J\x1b[1;31mFAKE"
        "\x1b]0;owned\x07"
        "\x1b]8;;https://evil\x1b\\"
        "\x1b(B\x1bM\x1b7\x1b8\x1b\x7f\x85\u202e\r"
        " kept"
    )
    cleaned = terminal.strip_terminal_controls(hostile)
    assert cleaned == "LayerFAKE kept"
    assert terminal.safe_block(cleaned) == cleaned
    assert terminal.strip_terminal_controls("a\n\tb") == "a\n\tb"
    assert (
        terminal.strip_terminal_controls("pkg.engine.core -> pkg.ui (l.1)")
        == "pkg.engine.core -> pkg.ui (l.1)"
    )
    assert terminal.strip_terminal_controls("a\x1b]0;title\nb") == "a0;title\nb"
    assert terminal.strip_terminal_controls("a\x9d0;t\nb") == "a0;t\nb"


def test_format_name_list_caps_entries_and_per_item_length() -> None:
    names = [f"dim_{index}" for index in range(8)]
    assert terminal.format_name_list(names) == (
        "dim_0, dim_1, dim_2, dim_3, dim_4, +3 more"
    )
    assert terminal.format_name_list(["naming_quality"]) == "naming_quality"
    assert terminal.format_name_list([]) == ""

    hostile = "\x1b[31m" + "x" * 100
    rendered = terminal.format_name_list([hostile], item_limit=10)
    assert "\x1b" not in rendered
    assert len(rendered) == 10

    many = [f"dim_{index}" for index in range(8)]
    assert terminal.format_name_list(many, limit=0) == ", ".join(many)
