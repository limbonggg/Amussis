"""String-aware TypeScript character scanner."""

from __future__ import annotations

from collections.abc import Generator


def _scan_string_step(
    text: str, index: int, limit: int, in_str: str
) -> tuple[list[tuple[int, str, bool]], int, str | None]:
    """Advance one character inside a string literal."""
    ch = text[index]
    if ch == "\\" and index + 1 < limit:
        return [(index, ch, True), (index + 1, text[index + 1], True)], index + 2, in_str
    if ch == in_str:
        return [(index, ch, False)], index + 1, None
    return [(index, ch, True)], index + 1, in_str


def _comment_marker(text: str, index: int, limit: int) -> str | None:
    if text[index] != "/" or index + 1 >= limit:
        return None
    following = text[index + 1]
    if following in "/*":
        return following
    return None


def _comment_stop(text: str, index: int, limit: int) -> int:
    close = "\n" if text[index + 1] == "/" else "*/"
    found = text.find(close, index + 2, limit)
    if found == -1:
        return limit
    if close == "\n":
        return found
    return found + 2


def scan_code(
    text: str, start: int = 0, end: int | None = None
) -> Generator[tuple[int, str, bool], None, None]:
    """Yield ``(index, char, in_string)`` tuples while handling escapes.

    ``in_string`` is True for every character that is not code: string and
    template literal contents (with their quotes) and ``//`` / ``/* */``
    comments. Comments are masked so that a quote or backtick in prose
    (``// don't``) cannot open a phantom string that swallows the code after it.
    """
    i = start
    limit = end if end is not None else len(text)
    in_str = None
    while i < limit:
        if in_str:
            events, i, in_str = _scan_string_step(text, i, limit, in_str)
            yield from events
            continue
        comment = _comment_marker(text, i, limit)
        if comment is not None:
            stop = _comment_stop(text, i, limit)
            while i < stop:
                yield (i, text[i], True)
                i += 1
            continue
        ch = text[i]
        if ch in ("'", '"', "`"):
            in_str = ch
            yield (i, ch, True)
        else:
            yield (i, ch, False)
        i += 1
