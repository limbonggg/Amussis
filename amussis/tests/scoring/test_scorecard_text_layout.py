"""Measured text wrapping tests for the scorecard renderer."""

from __future__ import annotations

import math

import pytest

pytest.importorskip("PIL.Image")

from PIL import Image, ImageDraw

from amussis.app.output.scorecard_parts.text_layout import fit_lines
from amussis.app.output.scorecard_parts.theme import PAPER, load_font


def _measure_context():
    image = Image.new("RGB", (8, 8), PAPER)
    return ImageDraw.Draw(image), load_font(10)


def test_fit_lines_wraps_responsibility_as_a_whole_word_on_the_second_line() -> None:
    draw, font = _measure_context()
    first = "Operational ownership"
    second = "Responsibility"
    text = f"{first} {second} review"
    max_width = int(draw.textlength(f"{first} {second}", font=font)) - 1

    lines = fit_lines(draw, text, font, max_width, max_lines=2)

    assert lines[0] == first
    assert len(lines) == 2
    assert second in lines[1].split()
    assert all(draw.textlength(line, font=font) <= max_width for line in lines)


def test_fit_lines_uses_a_deliberate_ellipsis_only_when_truncating() -> None:
    draw, font = _measure_context()
    text = "alpha beta gamma delta epsilon zeta"
    max_width = int(draw.textlength("alpha beta", font=font))

    lines = fit_lines(draw, text, font, max_width, max_lines=2)

    assert len(lines) == 2
    assert not lines[0].endswith("…")
    assert lines[1].endswith("…")
    assert all(draw.textlength(line, font=font) <= max_width for line in lines)


def test_fit_lines_does_not_mark_complete_wrapped_text_as_truncated() -> None:
    draw, font = _measure_context()
    text = "alpha beta gamma"
    max_width = math.ceil(draw.textlength("alpha beta", font=font))

    lines = fit_lines(draw, text, font, max_width, max_lines=2)
    assert lines == ["alpha beta", "gamma"]
    assert all(not line.endswith("…") for line in lines)


def test_fit_lines_breaks_or_truncates_long_words_without_overflow() -> None:
    draw, font = _measure_context()
    word = "Supercalifragilisticexpialidocious"
    max_width = int(draw.textlength(word[:12], font=font))

    lines = fit_lines(draw, word, font, max_width, max_lines=2)

    assert lines
    assert len(lines) <= 2
    assert lines[-1].endswith("…")
    assert all(draw.textlength(line, font=font) <= max_width for line in lines)


def test_fit_lines_breaks_long_slash_or_hyphen_tokens_at_natural_separators() -> None:
    draw, font = _measure_context()
    text = "alpha-beta-gamma"
    max_width = math.ceil(draw.textlength("beta-gamma", font=font))

    lines = fit_lines(draw, text, font, max_width, max_lines=2)

    assert lines == ["alpha-beta-", "gamma"]
    assert all(draw.textlength(line, font=font) <= max_width for line in lines)


def test_fit_lines_truncation_preserves_long_token_characters_without_fake_spaces() -> None:
    draw, font = _measure_context()
    text = "alpha-beta-gamma-delta"
    max_width = math.ceil(draw.textlength("gamma-d…", font=font))

    lines = fit_lines(draw, text, font, max_width, max_lines=2)

    # The truncation contract, independent of per-platform font metrics:
    # the ellipsis glyph measures differently in the bitmap fallback than in
    # a TrueType load, so exact wrap columns legitimately vary.  What the
    # regression pinned is that truncating an unbreakable token preserves its
    # characters contiguously and never invents separator spaces.
    assert 1 <= len(lines) <= 2
    joined = "".join(lines)
    stripped = joined
    for marker in ("…", "...", "\ufffd"):
        stripped = stripped.replace(marker, "")
    assert text.startswith(stripped), (lines, stripped)
    assert all(" " not in line for line in lines)
    assert all(draw.textlength(line, font=font) <= max_width for line in lines)


def test_fit_lines_empty_input_has_no_lines() -> None:
    draw, font = _measure_context()

    assert fit_lines(draw, " \n\t ", font, 200) == []
