"""Identity helpers for bandit findings.

Split out of :mod:`amussis.languages.python.detectors.bandit_adapter` to keep
the adapter under the module-size ratchet. Bandit renders ``code`` as a
numbered context block, so the content digest must strip those prefixes;
repeated identical findings are spelled as trailing occurrences (``#2``…).
"""

from __future__ import annotations

import re

_LINE_NUMBER_PREFIX_RE = re.compile(r"^(\d+)[ \t]")


def _line_text(text: str, line: int) -> str | None:
    """Return *text*'s line numbered *line*, with its prefix removed."""
    for raw in text.splitlines():
        match = _LINE_NUMBER_PREFIX_RE.match(raw)
        if match is not None and int(match.group(1)) == line:
            return raw[match.end():]
    return None


def identity_content(code: object, line: int | None = None) -> str:
    """Strip bandit's ``<line-number> `` prefixes from one code block.

    Bandit renders ``code`` as the numbered source context around a finding
    (``"%i %s" % (line, text)``), so inserting or deleting any line above the
    finding renumbers every prefix and changes what should be a content
    digest. Identity is the finding's own source line, not where it sits:
    when *line* is known and appears in the block, only that line's text is
    kept; otherwise every prefix is stripped and the block is kept verbatim.
    ``id_migration_security`` carries the same rule for re-keying persisted
    state; the two must stay in lockstep.
    """
    text = code if isinstance(code, str) else str(code or "")
    if line is not None:
        selected = _line_text(text, line)
        if selected is not None:
            return selected
    return "\n".join(
        _LINE_NUMBER_PREFIX_RE.sub("", one, count=1)
        for one in text.splitlines()
    )


def assign_occurrence_suffixes(entries: list[dict]) -> None:
    """Give repeated ``(file, name)`` findings ``#2``/``#3``… names in place.

    Identity is content, so two genuinely identical findings in one file mint
    the same name. The state contract spells occurrences as a trailing ``#N``
    (bare is the first), and without the suffix the second record would
    overwrite the first at merge time. Entries are deduped by position first,
    so only findings at different positions are counted.
    """
    seen: dict[tuple[str, str], int] = {}
    for entry in entries:
        key = (str(entry.get("file", "")), str(entry.get("name", "")))
        occurrence = seen.get(key, 0) + 1
        seen[key] = occurrence
        if occurrence > 1:
            entry["name"] = f"{key[1]}#{occurrence}"


__all__ = ["assign_occurrence_suffixes", "identity_content"]
