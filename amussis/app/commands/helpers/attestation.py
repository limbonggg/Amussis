"""Shared attestation and note validation helpers.

The negation-aware phrase matcher lives in :mod:`amussis.base.attestation`
so gates outside the command layer (review import policy) share it too.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from amussis.app.commands.helpers.state_persistence import (
    mutate_state_or_exit,
)
from amussis.base.attestation import keyword_match_spans, phrase_present
from amussis.base.output.terminal import colorize
from amussis.engine._state.schema import utc_now
from amussis.state_io import get_state_file

_REQUIRED_ATTESTATION_PHRASES = ("i have actually", "not gaming")
_ATTESTATION_KEYWORD_HINT = ("I have actually", "not gaming")
_MIN_NOTE_LENGTH = 50

#: ``suppress``-style judgment attestations require "not gaming" plus one
#: reviewed-style phrase.  "I have actually" claims a concrete change the
#: user may not have made (suppression changes config, not code), so
#: "reviewed" also satisfies this gate.  ``plan skip`` keeps its own
#: identical judgment contract in ``plan/override/skip.py``.
JUDGMENT_ATTESTATION_PHRASES = ("not gaming",)
JUDGMENT_ATTESTATION_ALTERNATIVES = (("i have actually", "reviewed"),)


def _emit_warning(message: str) -> None:
    """Write resolve preflight warnings to stderr consistently."""
    print(colorize(message, "yellow"), file=sys.stderr)


def _missing_attestation_keywords(
    attestation: str | None,
    *,
    required_phrases: Sequence[str] | None = None,
    any_of_phrases: Sequence[Sequence[str]] | None = None,
) -> list[str]:
    normalized = " ".join((attestation or "").strip().lower().split())
    phrases = tuple(required_phrases or _REQUIRED_ATTESTATION_PHRASES)
    groups = [
        tuple(phrase.strip().lower() for phrase in group if phrase)
        for group in (any_of_phrases or ())
    ]
    # Every word index a keyword occurrence already claims. A negator inside
    # a claimed span modifies that keyword, not the neighbour its window
    # touches: "not gaming" must not void the "i have actually" after it.
    occupied: set[int] = set()
    for phrase in (*phrases, *(p for group in groups for p in group)):
        for start, end in keyword_match_spans(phrase, normalized):
            occupied.update(range(start, end))
    claimed = frozenset(occupied)
    missing = [
        _quote_phrase(phrase)
        for phrase in phrases
        if not phrase_present(phrase, normalized, claimed)
    ]
    for normalized_group in groups:
        if normalized_group and not any(
            phrase_present(phrase, normalized, claimed)
            for phrase in normalized_group
        ):
            missing.append(_render_phrase_group(normalized_group))
    return missing


def validate_attestation(
    attestation: str | None,
    *,
    required_phrases: Sequence[str] | None = None,
    any_of_phrases: Sequence[Sequence[str]] | None = None,
) -> bool:
    return not _missing_attestation_keywords(
        attestation,
        required_phrases=required_phrases,
        any_of_phrases=any_of_phrases,
    )


def show_attestation_requirement(
    label: str,
    attestation: str | None,
    example: str,
    *,
    required_phrases: Sequence[str] | None = None,
    any_of_phrases: Sequence[Sequence[str]] | None = None,
) -> None:
    phrases = tuple(required_phrases or _REQUIRED_ATTESTATION_PHRASES)
    missing = _missing_attestation_keywords(
        attestation,
        required_phrases=phrases,
        any_of_phrases=any_of_phrases,
    )
    if not attestation:
        _emit_warning(f"{label} requires --attest.")
    elif missing:
        missing_str = ", ".join(missing)
        _emit_warning(
            f"{label} attestation is missing required keyword(s): {missing_str}."
        )
    display_phrases = list(
        _ATTESTATION_KEYWORD_HINT if required_phrases is None else tuple(required_phrases)
    )
    _emit_warning(
        f"Required keywords: {_phrase_requirement_text(display_phrases, any_of_phrases)}."
    )
    print(colorize(f'Example: --attest "{example}"', "dim"), file=sys.stderr)


def _quote_phrase(phrase: str) -> str:
    """Quote plain phrases while leaving already-formatted alternatives alone."""
    return phrase if "'" in phrase else f"'{phrase}'"


def _render_phrase_group(phrases: Sequence[str]) -> str:
    """Render an alternative group the way ``any()`` enforces it.

    More than one member is parenthesised: bare ``'a' or 'b'`` joined into a
    requirement sentence reads as ``(required AND 'a') OR 'b'``, which invites an
    attestation the gate refuses.
    """
    quoted = [_quote_phrase(phrase) for phrase in phrases]
    joined = " or ".join(quoted)
    return f"({joined})" if len(quoted) > 1 else joined


def _phrase_requirement_text(
    required_phrases: Sequence[str],
    any_of_phrases: Sequence[Sequence[str]] | None,
) -> str:
    """Render required/alternative phrases as they are enforced.

    The gate asks for every required phrase AND, per alternative group, at least
    one member -- so required phrases join with " and " at any count and each
    group is parenthesised as one conjunct.  This is the shape
    ``_missing_attestation_keywords`` checks against, so the text a reader
    follows can never ask for something the gate rejects or accept something the
    gate refuses.
    """
    parts = [_quote_phrase(phrase) for phrase in required_phrases]
    for group in any_of_phrases or ():
        normalized = tuple(phrase for phrase in group if phrase)
        if normalized:
            parts.append(_render_phrase_group(normalized))
    return " and ".join(parts)


def attestation_requirement_help(
    required_phrases: Sequence[str] | None = None,
    any_of_phrases: Sequence[Sequence[str]] | None = None,
) -> str:
    """Render the enforced attestation rule as a ``--attest`` help clause.

    The help used to spell out a keyword rule in prose nobody maintained, so it
    drifted from the gate ("BOTH keywords 'I have actually' and 'not gaming'"
    against a check that accepted "not gaming" plus either of two alternatives).
    Deriving the sentence from the same constants the check compares against is
    the only way the two cannot disagree.
    """
    phrases = tuple(required_phrases or _REQUIRED_ATTESTATION_PHRASES)
    return f"Must include {_phrase_requirement_text(phrases, any_of_phrases)}."


def validate_note_length(note: str | None) -> bool:
    """Return True if the note meets the minimum length requirement."""
    return note is not None and len(note.strip()) >= _MIN_NOTE_LENGTH


def show_note_length_requirement(note: str | None) -> None:
    """Emit a warning about minimum note length."""
    current = len((note or "").strip())
    _emit_warning(
        f"Note must be at least {_MIN_NOTE_LENGTH} characters (got {current}). "
        f"Describe what you actually did."
    )


def record_attested_lever(
    state_file: Path | None,
    *,
    command: str,
    subject: str,
    attestation: str,
    affected: int,
) -> None:
    """Append an attested scope change to the state audit log.

    ``state_file`` is the caller's resolved runtime state path. ``None``
    (no ``--state``, no detected language, and no *single* ``state-*.json``)
    falls back to :func:`get_state_file`, so this one rule can no longer be
    applied three ways -- the bug this replaces recorded the same signed
    statement on the ``exclude`` route and silently dropped it on
    ``zone set`` / ``config set``, depending only on how many language state
    files the project had.

    Two rules, both deliberate:

    * **Never silent, never creating.** With no state file at all the entry
      has nowhere to attach, and this function does not manufacture one:
      writing ``state.json`` here would flip the "no scans yet" refusals
      that key on the file's existence, and the entry's ``timestamp`` is
      ``last_scan`` -- null on a fabricated document. The lever still
      applies (excluding a vendored directory before the first scan is a
      legitimate flow), so the loss is surfaced on stderr instead of
      dropped silently.
    * **Audit first.** Callers run this before the marker and lever writes:
      an entry for a lever whose write then fails is a benign extra record
      -- it truthfully documents an attested attempt -- while the old
      audit-last order could persist a moved lever with no record of who
      authorised it, the hole the attestation gate exists to close.

    The mutator touches ONLY ``attestation_log``. Issues and potentials stay
    exactly as the scan wrote them, so the recompute that every state write
    runs reproduces the published score: the command cannot print -- or
    persist -- a gain the next scan has not earned.
    """
    if not isinstance(state_file, Path):
        state_file = get_state_file()
    if not state_file.exists():
        _emit_warning(
            f"  {command} applied to {subject}, but the attestation is not on "
            f"the audit record: no scan state exists yet at {state_file}. "
            "Run `amussis scan` first if the attestation must be recorded."
        )
        return

    def _apply(state):
        state.setdefault("attestation_log", []).append(
            {
                "timestamp": utc_now(),
                # ``last_scan`` is repository-controlled state, not a clock:
                # the row needs a wall-clock time the scanned tree cannot
                # choose. The scan it pertains to stays readable as scan_at.
                "scan_at": state.get("last_scan"),
                "command": command,
                "pattern": subject,
                "attestation": attestation,
                "affected": affected,
            }
        )
        return affected

    mutate_state_or_exit(_apply, state_file)


__all__ = [
    "_MIN_NOTE_LENGTH",
    "JUDGMENT_ATTESTATION_ALTERNATIVES",
    "JUDGMENT_ATTESTATION_PHRASES",
    "attestation_requirement_help",
    "record_attested_lever",
    "show_attestation_requirement",
    "show_note_length_requirement",
    "validate_attestation",
    "validate_note_length",
]
