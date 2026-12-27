"""Shared attestation validation, scope-impact, and audit-log helpers.

Attestation is an explicit operator statement recorded on the audit
trail. Literal magic-phrase matching ("not gaming", "i have actually",
"reviewed", ...) proved nothing about the statement -- any operator who
saw the error message could echo the words back. Validation instead
requires a substantive non-empty trimmed statement of at least 10
characters and rejects obvious unedited placeholders ("...", "<reason>",
"<why>", "TBD"). :func:`record_attested_lever` persists the statement
verbatim on ``attestation_log``.
"""

from __future__ import annotations

import sys
from pathlib import Path

from amussis.app.commands.helpers.state_persistence import (
    mutate_state_or_exit,
)
from amussis.base.attestation import (
    MIN_ATTESTATION_LENGTH,
    validate_substantive_attestation,
)
from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.enums import Status
from amussis.base.output.terminal import colorize
from amussis.engine.contracts.state_reads import last_scan_for_lang
from amussis.state_io import StateModel, get_state_file, utc_now, work_items_of


def _emit_warning(message: str) -> None:
    """Write attestation warnings to stderr consistently."""
    print(colorize(message, "yellow", stream=sys.stderr), file=sys.stderr)


def validate_attestation(attestation: str | None) -> bool:
    """Return True when the operator supplied a substantive attestation.

    Delegates to :func:`amussis.base.attestation.validate_substantive_attestation`:
    requires a trimmed non-empty string of at least 10 characters and
    rejects obvious unedited placeholders (``"..."``, ``"<reason>"``,
    ``"<why>"``, ``"TBD"``, etc.) without requiring any magic phrases.
    """
    return validate_substantive_attestation(attestation) is not None


def show_attestation_requirement(label: str) -> None:
    """Emit a warning that a substantive ``--attest`` statement is required."""
    _emit_warning(
        f"{label} requires a non-empty --attest "
        f"(at least {MIN_ATTESTATION_LENGTH} characters, not a placeholder) "
        "stating what you did."
    )


def matching_open_issue_count(state: StateModel, pattern: str) -> int:
    """Count the open work items a pattern will drop out of scope (read-only).

    Shared by ``exclude`` and ``config set exclude`` so the attestation audit
    entry's ``affected`` count and the disclosure line report the same number
    before the next scan hides those issues.
    """
    issues = work_items_of(state)
    return sum(
        1
        for issue in issues.values()
        if isinstance(issue, dict)
        and issue.get("status") == Status.OPEN
        and matches_exclusion(str(issue.get("file", "")), pattern)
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
      authorised it.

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
                "scan_at": last_scan_for_lang(state) or None,
                "command": command,
                "pattern": subject,
                "attestation": attestation,
                "affected": affected,
            }
        )
        return affected

    mutate_state_or_exit(_apply, state_file)


__all__ = [
    "matching_open_issue_count",
    "record_attested_lever",
    "show_attestation_requirement",
    "validate_attestation",
]
