"""Content-identity normalization shared by bandit mint and state migration.

Bandit renders ``code`` as a numbered source context block, so a finding's
identity is its own source line, not the surrounding window. The mint path
(:mod:`amussis.languages.python.detectors.bandit_identity`, L3) and the state
migration (:mod:`amussis.engine._state.id_migration_security`, L4) both
import this L1 contract so a fresh scan and a migrated record can never mint
different spellings.
"""

from __future__ import annotations

import re

_LINE_NUMBER_PREFIX_RE = re.compile(r"^(\d+)[ \t]")


def split_line_number(raw: str) -> tuple[int, str] | None:
    """Return ``(line number, text)`` when *raw* carries bandit's prefix."""
    match = _LINE_NUMBER_PREFIX_RE.match(raw)
    if match is None:
        return None
    return int(match.group(1)), raw[match.end():]


def line_text(text: str, line: int) -> str | None:
    """Return *text*'s line numbered *line*, with its prefix removed."""
    for raw in text.splitlines():
        parsed = split_line_number(raw)
        if parsed is not None and parsed[0] == line:
            return parsed[1]
    return None


def identity_content(code: object, line: int | None = None) -> str:
    """Strip bandit's ``<line-number> `` prefixes from one code block.

    Bandit renders ``code`` as the numbered source context around a finding
    (``"%i %s" % (line, text)``), so inserting or deleting any line above the
    finding renumbers every prefix and changes what should be a content
    digest. Identity is the finding's own source line, not where it sits:
    when *line* is known and appears in the block, only that line's text is
    kept; otherwise every prefix is stripped and the block is kept verbatim.
    Truncation to the stored 200-char budget happens AFTER this selection,
    never before.
    """
    text = code if isinstance(code, str) else str(code or "")
    if line is not None:
        selected = line_text(text, line)
        if selected is not None:
            return selected
    return "\n".join(
        _LINE_NUMBER_PREFIX_RE.sub("", one, count=1)
        for one in text.splitlines()
    )


__all__ = ["identity_content", "line_text", "split_line_number"]
