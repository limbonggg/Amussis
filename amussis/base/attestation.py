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
    if (
        trimmed.startswith("<")
        and trimmed.endswith(">")
        and ">" not in trimmed[1:-1]
    ) or (
        trimmed.startswith("[")
        and trimmed.endswith("]")
        and "]" not in trimmed[1:-1]
    ):
        return None
    normalized = collapsed.strip(_STRIP_PUNCT).lower()
    if not normalized or normalized in _PLACEHOLDER_TOKENS:
        return None
    tokens = [
        token
        for token in (
            part.strip(_TOKEN_STRIP_PUNCT).lower()
            for part in collapsed.split()
        )
        if token
    ]
    if tokens and all(token in _PLACEHOLDER_TOKENS for token in tokens):
        return None
    if len(tokens) > 1 and len(set(tokens)) == 1:
        return None
    alnum = [ch for ch in collapsed.lower() if ch.isalnum()]
    if not alnum or len(set(alnum)) <= 1:
        return None
    return trimmed


__all__ = [
    "MIN_ATTESTATION_LENGTH",
    "validate_substantive_attestation",
]
