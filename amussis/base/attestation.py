"""Negation-aware attestation phrase matching shared by every gate.

Word-bounded, negation-aware matching used by attestation gates: a
statement that denies the act a phrase grants must not satisfy the gate.
Lives here so command-layer gates and the importing policy layer share one
implementation without either importing the other's package.
"""

from __future__ import annotations

import re

#: Tokens that void a keyword match when they sit within a few words of it.
#: Bare substring matching reads ``unreviewed`` as ``reviewed`` and "not
#: reviewed" as ``reviewed``, so an attestation that denies the act it is
#: meant to grant used to pass the gate. Negation-aware matching is not
#: unbypassable -- a phrase gate never is -- but a statement that says the
#: opposite of the grant no longer satisfies it.
_PRECEDING_NEGATORS = frozenset(
    {
        "not", "never", "no", "without", "cannot", "cant", "can't",
        "wont", "won't", "didnt", "didn't", "dont", "don't",
        "havent", "haven't", "hasnt", "hasn't", "hadnt", "hadn't",
    }
)
_FOLLOWING_NEGATORS = frozenset({"nothing", "none", "never"})

#: Punctuation a negator can carry while keeping its meaning ("not," still
#: voids). Apostrophes are stripped too, so ``can't`` and ``cant`` agree.
_NEGATOR_STRIP = ".,;:!?\"'`()—–-"


def keyword_match_spans(phrase: str, normalized: str) -> list[tuple[int, int]]:
    """(start, end) word-index spans of every word-bounded occurrence.

    Public because ``plan/override/skip.py`` and the attested-external
    import gate compose their phrase checks from it — a second
    implementation is how "unreviewed" came to satisfy "reviewed" in one
    gate but not the other.
    """
    phrase = " ".join(phrase.split()).lower()
    spans = []
    for match in re.finditer(rf"\b{re.escape(phrase)}\b", normalized):
        start = len(normalized[: match.start()].split())
        end = len(normalized[: match.end()].split())
        spans.append((start, end))
    return spans


def phrase_present(
    phrase: str, normalized: str, occupied: frozenset[int]
) -> bool:
    """Whether ``phrase`` occurs in ``normalized`` without being negated.

    ``occupied`` is the set of word indices already claimed by *any*
    keyword occurrence: a negator inside another keyword ("not" inside
    "not gaming") modifies that keyword, not the neighbour its window
    happens to touch. A match is void when a free negator sits within
    three words before it ("not reviewed") or two after ("reviewed
    nothing").
    """
    words = normalized.split()
    for start_index, end_index in keyword_match_spans(phrase, normalized):
        negated = False
        for i in range(max(0, start_index - 3), start_index):
            if i not in occupied and words[i].strip(_NEGATOR_STRIP) in _PRECEDING_NEGATORS:
                negated = True
                break
        if not negated:
            for i in range(end_index, min(len(words), end_index + 2)):
                if i not in occupied and words[i].strip(_NEGATOR_STRIP) in _FOLLOWING_NEGATORS:
                    negated = True
                    break
        if not negated:
            return True
    return False


__all__ = [
    "keyword_match_spans",
    "phrase_present",
]
