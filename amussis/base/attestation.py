"""Shared substantive attestation validation.

Attestation is an explicit operator statement recorded verbatim on the
audit trail. Literal magic-phrase checks ("not gaming", "i have actually",
"reviewed", "without awareness", "unbiased") were echoable theater; this
module replaces them with a single honest gate shared across CLI commands
and review imports: a non-empty trimmed statement of at least
``MIN_ATTESTATION_LENGTH`` characters that is not an unedited placeholder.
"""

from __future__ import annotations

MIN_ATTESTATION_LENGTH = 10

_PLACEHOLDER_TOKENS = frozenset(
    {
        "tbd",
        "todo",
        "n/a",
        "na",
        "none",
        "null",
        "placeholder",
        "reason",
        "why",
        "attest",
        "attestation",
    }
)

_STRIP_PUNCT = " ._-:;!?<>[](){}\"'`"
_TOKEN_STRIP_PUNCT = _STRIP_PUNCT + ","


def _is_enclosed_without_inner(trimmed: str, start: str, end: str) -> bool:
    if len(trimmed) < len(start) + len(end):
        return False
    return (
        trimmed.startswith(start)
        and trimmed.endswith(end)
        and end not in trimmed[len(start) : -len(end)]
    )


def _is_template_placeholder(trimmed: str) -> bool:
    return _is_enclosed_without_inner(
        trimmed, "<", ">"
    ) or _is_enclosed_without_inner(trimmed, "[", "]")


def _normalized_tokens(collapsed: str) -> list[str]:
    return [
        token
        for token in (
            part.strip(_TOKEN_STRIP_PUNCT).lower()
            for part in collapsed.split()
        )
        if token
    ]


def _all_placeholder_tokens(tokens: list[str]) -> bool:
    return bool(tokens) and all(
        token in _PLACEHOLDER_TOKENS for token in tokens
    )


def _is_repeated_single_token(tokens: list[str]) -> bool:
    return len(tokens) > 1 and len(set(tokens)) == 1


def _has_alnum_variety(collapsed: str) -> bool:
    alnum = [ch for ch in collapsed.lower() if ch.isalnum()]
    return bool(alnum) and len(set(alnum)) > 1


def _has_substantive_content(collapsed: str) -> bool:
    normalized = collapsed.strip(_STRIP_PUNCT).lower()
    if not normalized or normalized in _PLACEHOLDER_TOKENS:
        return False
    tokens = _normalized_tokens(collapsed)
    if _all_placeholder_tokens(tokens):
        return False
    if _is_repeated_single_token(tokens):
        return False
    return _has_alnum_variety(collapsed)


def validate_substantive_attestation(attestation: str | None) -> str | None:
    """Return the trimmed attestation string when substantive, else ``None``.

    Requires a trimmed string whose whitespace-collapsed length is at least
    :data:`MIN_ATTESTATION_LENGTH` characters and rejects empty/whitespace-only
    inputs, single angle- or square-bracketed template placeholders
    (``<reason>``, ``<why>``, ``[TBD]``), standalone or repeated placeholder
    tokens (``TBD``, ``N/A``, ``TBD TBD TBD``, ``reason reason``),
    punctuation-only strings (``...``), repeated-token padding
    (``fixed fixed fixed``), and single-character repeats.
    """
    if not isinstance(attestation, str):
        return None
    trimmed = attestation.strip()
    collapsed = " ".join(trimmed.split())
    if len(collapsed) < MIN_ATTESTATION_LENGTH:
        return None
    if _is_template_placeholder(trimmed):
        return None
    if not _has_substantive_content(collapsed):
        return None
    return trimmed


__all__ = [
    "MIN_ATTESTATION_LENGTH",
    "validate_substantive_attestation",
]
