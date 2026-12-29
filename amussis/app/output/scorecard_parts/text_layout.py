"""Measured text fitting helpers for the scorecard renderer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from amussis.app.output.scorecard_parts.theme import scale

ELLIPSIS = "…"


def text_height(font) -> int:
    """Font ascent + descent in pixels."""
    ascent, descent = font.getmetrics()
    return ascent + descent


def line_step(font, pad: int | None = None) -> int:
    """Multi-line advance for ``font``: its height plus a small leading pad.

    Every wrapped block must advance by font-derived leading, never by a
    fixed scale() constant — fixed constants overlap lines when the type
    scale grows. ``pad`` defaults to the standard leading.
    """
    return text_height(font) + (scale(2) if pad is None else pad)


def _width(draw, text: str, font) -> float:
    return float(draw.textlength(text, font=font))


def text_bbox(draw, xy, text: str, font):
    """Measure a text bounding box across Pillow's FreeType/bitmap split.

    Pillow 9's ``ImageDraw.textbbox`` rejects every non-FreeType font before
    looking at the font's capabilities. For that legacy bitmap protocol the
    supported extent is the public ``getsize``/textsize rectangle, whose top is
    zero. Modern and FreeType fonts still use Pillow's own textbbox unchanged.
    The fallback only runs for hosts that manually install a Pillow older than
    the ``scorecard`` extra's Pillow>=13 floor.
    """
    try:
        return draw.textbbox(xy, text, font=font)
    except ValueError as exc:
        if str(exc) != "Only supported for TrueType fonts":
            raise

    getbbox = getattr(font, "getbbox", None)
    if getbbox is not None:
        left, top, right, bottom = getbbox(text)
    else:
        width, height = font.getsize(text)
        left, top, right, bottom = 0, 0, width, height
    x, y = xy
    return left + x, top + y, right + x, bottom + y


_BREAK_AFTER = frozenset("-/_.:–—")


def _split_chars(draw, text: str, font, max_width: int) -> list[str]:
    """Split text at measured character boundaries when no better break exists."""
    chunks: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if current and _width(draw, candidate, font) > max_width:
            chunks.append(current)
            current = char
        elif _width(draw, candidate, font) <= max_width:
            current = candidate
        elif not current:
            # Even one glyph is too wide for the requested measure. The only
            # truthful rendering is no fragment at all; the caller's ellipsis
            # path will indicate that content was omitted when it fits.
            continue
    if current:
        chunks.append(current)
    return chunks


def _word_atoms(word: str) -> list[str]:
    """Split a long token just after path/word separators it is safe to break on."""
    atoms: list[str] = []
    current = ""
    for char in word:
        current += char
        if char in _BREAK_AFTER:
            atoms.append(current)
            current = ""
    if current:
        atoms.append(current)
    return atoms


def _split_long_word(draw, word: str, font, max_width: int) -> list[str]:
    """Split one over-wide token at natural separators, then characters."""
    chunks: list[str] = []
    current = ""
    for atom in _word_atoms(word):
        if _width(draw, atom, font) > max_width:
            if current:
                chunks.append(current)
                current = ""
            pieces = _split_chars(draw, atom, font, max_width)
            if pieces:
                chunks.extend(pieces[:-1])
                current = pieces[-1]
            continue
        candidate = current + atom
        if current and _width(draw, candidate, font) > max_width:
            chunks.append(current)
            current = atom
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


@dataclass
class _WrapContext:
    draw: Any
    font: Any
    max_width: int
    lines: list[str] = field(default_factory=list)

    def width(self, text: str) -> float:
        return _width(self.draw, text, self.font)


def _append_long_word(ctx: _WrapContext, word: str, current: str) -> str:
    if current:
        ctx.lines.append(current)
    chunks = _split_long_word(ctx.draw, word, ctx.font, ctx.max_width)
    if not chunks:
        return ""
    ctx.lines.extend(chunks[:-1])
    return chunks[-1]


def _place_short_word(ctx: _WrapContext, word: str, current: str) -> str:
    candidate = word if not current else f"{current} {word}"
    if ctx.width(candidate) <= ctx.max_width:
        return candidate
    if current:
        ctx.lines.append(current)
    return word


def _wrap_measured(draw, text: str, font, max_width: int) -> list[str]:
    ctx = _WrapContext(draw=draw, font=font, max_width=max_width)
    current = ""
    for word in text.split():
        if ctx.width(word) > ctx.max_width:
            current = _append_long_word(ctx, word, current)
            continue
        current = _place_short_word(ctx, word, current)
    if current:
        ctx.lines.append(current)
    return ctx.lines

def _remainder_after_lines(text: str, lines: list[str]) -> str:
    """Return the exact normalized text following already-kept wrapped lines."""
    position = 0
    for line in lines:
        if not text.startswith(line, position):
            return ""
        position += len(line)
        if position < len(text) and text[position] == " ":
            position += 1
    return text[position:]


def _ellipsis_word_prefix(draw, text: str, font, max_width: int) -> str:
    kept_words: list[str] = []
    for word in text.split():
        candidate = " ".join([*kept_words, word])
        if _width(draw, candidate + ELLIPSIS, font) <= max_width:
            kept_words.append(word)
        else:
            break
    return " ".join(kept_words)


def _ellipsis_char_prefix(draw, text: str, font, max_width: int) -> str:
    fragment = ""
    for char in text:
        if _width(draw, fragment + char + ELLIPSIS, font) <= max_width:
            fragment += char
        else:
            break
    return fragment.rstrip()


def _ellipsis_tail(draw, text: str, font, max_width: int) -> str:
    """Fit as much of ``text`` as possible beside one deliberate ellipsis."""
    if _width(draw, text + ELLIPSIS, font) <= max_width:
        return text + ELLIPSIS

    word_prefix = _ellipsis_word_prefix(draw, text, font, max_width)
    if word_prefix:
        return word_prefix + ELLIPSIS

    fragment = _ellipsis_char_prefix(draw, text, font, max_width)
    if fragment:
        return fragment + ELLIPSIS
    if _width(draw, ELLIPSIS, font) <= max_width:
        return ELLIPSIS
    return ""


def fit_lines(draw, text: str, font, max_width: int, max_lines: int = 2) -> list[str]:
    """Wrap ``text`` to measured lines, truncating only with an ellipsis.

    Wrapping prefers whole words. An over-wide word is broken at measured
    character boundaries because clipping it silently would misrepresent the
    label. Whitespace is normalized to single spaces; empty input yields no
    lines. When the requested measure cannot hold even an ellipsis, the result
    is empty rather than a line known to overflow.
    """
    normalized = " ".join(text.split())
    if not normalized or max_lines <= 0 or max_width <= 0:
        return []
    if _width(draw, normalized, font) <= max_width:
        return [normalized]

    wrapped = _wrap_measured(draw, normalized, font, max_width)
    if len(wrapped) <= max_lines:
        return wrapped

    kept = wrapped[:max_lines]
    remainder = _remainder_after_lines(normalized, kept[: max_lines - 1])
    tail = _ellipsis_tail(draw, remainder, font, max_width)
    if tail:
        kept[max_lines - 1] = tail
    else:
        kept = kept[: max_lines - 1]
    return [line for line in kept if _width(draw, line, font) <= max_width]


__all__ = ["fit_lines", "text_bbox"]
