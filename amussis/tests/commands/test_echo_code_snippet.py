"""Code excerpts keep their layout but lose hostile bytes (wave 48).

``read_contained_code_snippet`` renders repository file content as gutter lines
(``    →    7 │ code``) joined by newlines, and both ``next`` and ``show``
print that block.  Newlines and indentation are structure, so the block is
cleaned with ``safe_block`` -- non-printable characters become one space each,
while ``\\n`` and ``\\t`` survive -- instead of the collapsing
``safe_display``.  A checked-in source line must never clear the screen or
forge a gutter line.
"""

from __future__ import annotations

import pytest

import amussis.app.commands.next.render as next_render_mod
import amussis.app.commands.show.render as show_render_mod
import amussis.base.output.terminal as terminal_mod

ESC = "\x1b"
BEL = "\x07"
BIDI = "\u202e"
C1_CSI = "\u009b"
DEL = "\x7f"
ZERO_WIDTH = "\u200b"

HOSTILE_BYTES = (ESC, BEL, BIDI, C1_CSI, DEL, ZERO_WIDTH, "\r")

HOSTILE_CODE = "code " + ESC + "[2J" + ESC + "[1;31m" + "FAKE" + BEL + BIDI + " tail"
HOSTILE_SNIPPET = "    →    7 │ " + HOSTILE_CODE + "\n         8 │     return nxt()"
EXPECTED_HOSTILE_LINE = "    →    7 │ code  [2J [1;31mFAKE   tail"
INDENTED_LINE = "         8 │     return nxt()"

CANONICAL_SNIPPET = "    →    7 │ def helper(x):\n         8 │     return x + 1"
CANONICAL_LINES = ("    →    7 │ def helper(x):", "         8 │     return x + 1")


def _assert_no_hostile_bytes(text: str) -> None:
    for bad in HOSTILE_BYTES:
        assert bad not in text


def _render_next(monkeypatch, capsys, snippet: str) -> str:
    monkeypatch.setattr(
        next_render_mod, "read_contained_code_snippet", lambda *a, **k: snippet
    )
    monkeypatch.setattr(next_render_mod, "colorize", lambda text, _style: text)
    item = {
        "id": "smells::blocks.py::deep_fn",
        "summary": "deep nesting",
        "file": "src/blocks.py",
        "detail": {"line": 7},
    }
    next_render_mod.render_terminal_items([item], {}, {}, group="item", explain=False)
    return capsys.readouterr().out


def _render_show(monkeypatch, capsys, snippet: str) -> str:
    monkeypatch.setattr(
        show_render_mod, "read_contained_code_snippet", lambda *a, **k: snippet
    )
    monkeypatch.setattr(show_render_mod, "colorize", lambda text, _style: text)
    issue = {
        "id": "smells::blocks.py::deep_fn",
        "summary": "deep nesting",
        "file": "src/blocks.py",
        "status": "open",
        "tier": 2,
        "confidence": "high",
        "detail": {"line": 7},
    }
    show_render_mod._print_single_issue(issue, show_code=True)
    return capsys.readouterr().out


# ---------------------------------------------------------------------------
# A1: safe_block keeps layout, replaces every non-printable except \n and \t
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("hostile", HOSTILE_BYTES)
def test_safe_block_turns_each_hostile_char_into_one_space(hostile: str) -> None:
    assert terminal_mod.safe_block(f"x{hostile}y") == "x y"


def test_safe_block_keeps_layout_and_printables_byte_identical() -> None:
    text = (
        "    →    7 │ def helper(x):\n"
        "\tif x < 1:\n"
        "        return {'a': 'b'}  # comment\n"
        "\n"
    )

    assert terminal_mod.safe_block(text) == text


def test_safe_block_keeps_all_printable_ascii_byte_identical() -> None:
    printable = "".join(chr(code) for code in range(0x20, 0x7F))

    assert terminal_mod.safe_block(printable) == printable
    assert terminal_mod.safe_block("│→éü") == "│→éü"


def test_safe_block_does_not_collapse_cap_or_trim() -> None:
    long_line = "x" * 500
    text = "  " + long_line + "  \n" + ESC + ESC + "  \n"

    # Each hostile char is its own space; the 500-char line is untouched.
    assert terminal_mod.safe_block(text) == "  " + long_line + "  \n    \n"


# ---------------------------------------------------------------------------
# A2: both snippet print sites scrub hostile bytes, keep gutter and newlines
# ---------------------------------------------------------------------------

def test_next_snippet_spaces_out_hostile_bytes(monkeypatch, capsys) -> None:
    out = _render_next(monkeypatch, capsys, HOSTILE_SNIPPET)

    _assert_no_hostile_bytes(out)
    assert HOSTILE_SNIPPET not in out
    lines = out.splitlines()
    assert "    →    7 │ " in out
    assert EXPECTED_HOSTILE_LINE in lines
    assert INDENTED_LINE in lines


def test_show_snippet_spaces_out_hostile_bytes(monkeypatch, capsys) -> None:
    out = _render_show(monkeypatch, capsys, HOSTILE_SNIPPET)

    _assert_no_hostile_bytes(out)
    assert HOSTILE_SNIPPET not in out
    lines = out.splitlines()
    assert "    →    7 │ " in out
    assert EXPECTED_HOSTILE_LINE in lines
    assert INDENTED_LINE in lines


# ---------------------------------------------------------------------------
# A3: a canonical excerpt is byte-identical at both sites
# ---------------------------------------------------------------------------

def test_next_canonical_snippet_byte_identical(monkeypatch, capsys) -> None:
    out = _render_next(monkeypatch, capsys, CANONICAL_SNIPPET)

    assert CANONICAL_SNIPPET in out
    lines = out.splitlines()
    for expected in CANONICAL_LINES:
        assert expected in lines


def test_show_canonical_snippet_byte_identical(monkeypatch, capsys) -> None:
    out = _render_show(monkeypatch, capsys, CANONICAL_SNIPPET)

    assert CANONICAL_SNIPPET in out
    lines = out.splitlines()
    for expected in CANONICAL_LINES:
        assert expected in lines
