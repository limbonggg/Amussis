"""Security id re-key for the v3 -> v4 migration (identity contract §6).

Split out of :mod:`amussis.engine._state.id_migration` so both modules stay
under the 500-line convention; the facade keeps the public names. Bandit's
mint (``bandit_adapter``) strips line-number prefixes from its code block, so
the digest here must do the same or a migrated record orphans against the
next scan.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

_DIGITS_RE = re.compile(r"^\d+$")
_LINE_OCCURRENCE_RE = re.compile(r"^(?:\d+)?#(\d+)$")
_LINE_NUMBER_PREFIX_RE = re.compile(r"^(\d+)[ \t]")
_BANDIT_TEST_ID_RE = re.compile(r"^B\d+$")


def _line_text(text: str, line: int) -> str | None:
    """Return *text*'s line numbered *line*, with its prefix removed."""
    for raw in text.splitlines():
        match = _LINE_NUMBER_PREFIX_RE.match(raw)
        if match is not None and int(match.group(1)) == line:
            return raw[match.end():]
    return None


def _identity_content(content: str, line: int | None = None) -> str:
    """Strip bandit's ``<line-number> `` prefixes from one code block.

    ``bandit_adapter.identity_content`` applies the same rule when minting
    ids; the two must stay in lockstep or a migrated record orphans against
    the next scan. When *line* is known and appears in the block, only that
    line's text is kept; otherwise every prefix is stripped.
    """
    if line is not None:
        selected = _line_text(content, line)
        if selected is not None:
            return selected
    return "\n".join(
        _LINE_NUMBER_PREFIX_RE.sub("", one, count=1)
        for one in content.splitlines()
    )


def _bandit_provenance(detail: dict[str, Any]) -> bool | None:
    """Whether a security record came from bandit: True/False, None if unstated.

    Bandit is the only security source whose stored content is a numbered
    code block. Generic entries (``make_security_entry``) hash the raw source
    line, so stripping their prefixes would re-key them onto an id the next
    scan never mints. A record carrying no provenance at all is normalized
    (pre-provenance bandit state); a record that names a non-bandit source is
    not.
    """
    if detail.get("source") == "bandit":
        return True
    if detail.get("test_name"):
        return True
    kind = detail.get("kind")
    if isinstance(kind, str) and kind:
        return _BANDIT_TEST_ID_RE.match(kind) is not None
    return None


def _security_rekey(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one v3 double-path security id from its stored content.

    ``security::<f>::security::<check>::<f>::<line>[::<i>-<slug>]`` becomes
    ``security::<f>::security::<check>::<sha256(normalized content)[:16]>``,
    where the normalization strips bandit's line-number prefixes so a shifted
    code block keeps its identity; non-bandit records keep the raw content
    digest their mint uses. An occurrence slug is preserved verbatim, and a
    ``<line>#<n>`` suffix folds into the digest as ``#<n>`` (the shape the
    mint emits for repeated identical findings). A record without stored
    content keeps its old id: it cannot be re-keyed, resolves by absence on
    the next scan, and the suspect guard still governs that resolution.
    """
    rest = parts[2:]
    if len(rest) < 3 or rest[0] != "security":
        return ""
    if len(rest) == 3:
        # Already v4: security::<f>::security::<check>::<digest>[#N].
        # Passing it through keeps a trailing occurrence suffix.
        return "::".join(parts)
    detail = item.get("detail") if isinstance(item, dict) else None
    record_detail = detail if isinstance(detail, dict) else {}
    content = record_detail.get("content")
    if not isinstance(content, str) or not content:
        return ""
    digest_source = content[:200]
    if _bandit_provenance(record_detail) is not False:
        raw_line = record_detail.get("line")
        line_number = (
            raw_line
            if isinstance(raw_line, int) and not isinstance(raw_line, bool)
            else None
        )
        digest_source = _identity_content(digest_source, line_number)
    digest = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()[:16]
    tail = rest[3:]
    occurrence = ""
    if tail and _DIGITS_RE.match(tail[0]):
        tail = tail[1:]
    if tail:
        match = _LINE_OCCURRENCE_RE.match(tail[0])
        if match is not None:
            occurrence = f"#{match.group(1)}"
            tail = tail[1:]
    head = [parts[0], parts[1], "security", rest[1], digest + occurrence]
    return "::".join(head + tail) if tail else "::".join(head)


def _cxx_security_rekey(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one C++ security-tools id, keeping its dedupe token.

    ``security::<f>::security::<kind>::<rel>::<line>::<token>`` becomes
    ``security::<f>::security::<kind>::<token>`` — the token is the content
    key (minted sibling shape), never a digest of ``detail.content``.
    Discriminator: the C++ detail carries a ``check_id`` key; the generic
    Python security detail does not (bandit carries ``source`` but no
    ``check_id`` and follows the digest rule). The 5-segment form is
    already v4 and passes through unchanged (idempotency).
    """
    if len(parts) == 5:
        return "::".join(parts)
    if len(parts) >= 6:
        return "::".join([parts[0], parts[1], "security", parts[3], parts[-1]])
    return ""


def rekey_security_id(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one double-path security id, or "" when it keeps no identity.

    C++ security-tools records carry ``detail.check_id`` and keep their
    dedupe token; generic/bandit records digest stored content.
    """
    detail = item.get("detail") if isinstance(item, dict) else None
    if isinstance(detail, dict) and "check_id" in detail:
        return _cxx_security_rekey(parts, item)
    return _security_rekey(parts, item)


__all__ = ["rekey_security_id"]
