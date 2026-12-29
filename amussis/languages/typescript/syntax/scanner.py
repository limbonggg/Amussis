"""String-aware TypeScript character scanner."""

from __future__ import annotations

from collections.abc import Generator


def _comment_marker(text: str, index: int, limit: int) -> str | None:
    if text[index] != "/" or index + 1 >= limit:
        return None
    following = text[index + 1]
    if following in "/*":
        return following
    return None


def _comment_stop(text: str, index: int, limit: int, marker: str) -> int:
    close = "\n" if marker == "/" else "*/"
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
            ch = text[i]
            if ch == "\\" and i + 1 < limit:
                yield (i, ch, True)
                yield (i + 1, text[i + 1], True)
                i += 2
                continue
            if ch == in_str:
                yield (i, ch, False)
                in_str = None
                i += 1
                continue
            yield (i, ch, True)
            i += 1
            continue
        ch = text[i]
        comment = _comment_marker(text, i, limit) if ch == "/" else None
        if comment is not None:
            stop = _comment_stop(text, i, limit, comment)
            while i < stop:
                yield (i, text[i], True)
                i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            yield (i, ch, True)
        else:
            yield (i, ch, False)
        i += 1
