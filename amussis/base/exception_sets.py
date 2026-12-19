"""Shared exception types and the CLI exit-code taxonomy.

Before the codes moved onto the classes, ``CommandError`` had
``exit_code: int = 1`` and every raise site that wanted a different code passed
it by hand -- 71 sites, each an independent chance to disagree with the next.
The rule now lives on the class, so a raise site only mentions a code when it
deliberately departs from its class's natural category.

Vocabulary:

===========  ===========  ====================================================
code         name         meaning
===========  ===========  ====================================================
0            ok           the command did what was asked
1            failure      it ran and failed, for a reason the user cannot fix
                          by changing the invocation
2            usage        the invocation or the input was wrong (bad flag,
                          missing file, malformed payload) -- fix and retry
3            blocked      refused by a workflow gate (unfinished queue, stale
                          review, untrusted plugins); well-formed but not
                          allowed yet
130          interrupted  SIGINT (128 + SIGINT), the shell convention
===========  ===========  ====================================================

``2`` and ``3`` are the two that carry real information: a wrapper can retry on
``2`` after correcting input, but retrying on ``3`` is pointless until the queue
is drained. ``1`` stays the catch-all so no existing caller changes meaning.

There is deliberately no ``unavailable`` code. The shell convention pairs
``127``/``124`` with launch-failure/timeout, but a review subprocess that
cannot launch is a failure like any other and exits ``1``. Mapping those
numbers to dedicated CLI codes here would make a matching number look like a
contract, so do not add one on that strength.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3
EXIT_INTERRUPTED = 130


class CommandError(Exception):
    """Raised by command helpers to signal a user-facing CLI error.

    The CLI entrypoint catches this and prints ``message`` to stderr
    before exiting with ``exit_code``.  Helpers should raise this instead
    of calling ``sys.exit()`` directly so that the error path is testable
    and composable.

    ``exit_code`` defaults to the class's ``default_exit_code``, so the common
    case is ``raise SomeError("...")`` with no code at all.

    ``document_emitted`` is set when the command already wrote its
    machine-readable JSON document to stdout *before* raising -- an
    incomplete tool run that printed real findings and then refuses by exit
    code.  The CLI funnel reads the marker and stays out of stdout, so one
    invocation never gets two documents; without it the funnel cannot tell
    this raise apart from one where nothing has printed yet.
    """

    default_exit_code: ClassVar[int] = EXIT_FAILURE
    code: str = "failure"

    def __init__(
        self,
        message: str,
        *,
        exit_code: int | None = None,
        details: dict[str, Any] | None = None,
        document_emitted: bool = False,
    ) -> None:
        self.message = message
        self.exit_code = self.default_exit_code if exit_code is None else exit_code
        self.details = dict(details or {})
        self.document_emitted = document_emitted
        # A failure-category error that overrides its exit code must carry
        # the matching machine ``code``: consumers branch on ``error.code``,
        # so ``CommandError("...", exit_code=EXIT_USAGE)`` answering
        # ``code="failure"`` told them a fixable usage error was an
        # unfixable failure . Classes with a deliberate
        # non-failure default keep their category even under a bespoke
        # override (``PlanGateBlockedError`` at exit 9 stays
        # ``blocked``); only failure-default classes -- ``CommandError``
        # itself and ``LangResolutionError``, which picks 2 vs 1 per
        # instance -- re-derive from the final exit code.
        if exit_code is not None and type(self).default_exit_code == EXIT_FAILURE:
            self.code = {
                EXIT_FAILURE: "failure",
                EXIT_USAGE: "usage",
                EXIT_BLOCKED: "blocked",
                EXIT_INTERRUPTED: "interrupted",
            }.get(exit_code, "failure")
        super().__init__(message)


class PacketValidationError(CommandError):
    """Raised for malformed/missing review packet inputs.

    A bad packet is an input problem: the caller handed over something we cannot
    use, and the fix is to regenerate or repair the input. ``2``, not ``1``.
    """

    default_exit_code: ClassVar[int] = EXIT_USAGE
    code: str = "usage"


class PlanGateBlockedError(CommandError):
    """Raised when a plan command is refused by a workflow or cluster gate.

    The invocation is well-formed and nothing failed: the gate is simply not
    cleared yet (triage incomplete, no scan this cycle, a cluster guard, a
    protected review item). ``EXIT_BLOCKED`` per the exit-code table
    (docs/reference/cli.md#exit-codes). A caller cannot branch on ``3`` if one
    gate says ``3`` and another says ``2``.

    Distinct from :class:`PacketValidationError`: a malformed packet is a usage
    error (``2``), a refused-but-well-formed request is a gate (``3``).
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "blocked"


class ScanRequiredError(CommandError):
    """A command needs a completed scan, and there is not one yet.

    The invocation is well-formed and nothing failed: the workflow simply has no
    inventory to read. The exit-code table lists "no supported code under the
    scan path" under ``3`` (docs/reference/cli.md#exit-codes), and a fresh checkout
    is the same family -- retrying unchanged is
    pointless until ``amussis scan`` runs.

    This used to print the remedy to **stdout** and return, so the process
    exited ``0``: ``amussis next --format json`` emitted prose with a success
    code, and a wrapper checking ``== 0`` could not tell a refusal from an
    answer. The remedy now reaches stderr through the ``CommandError`` funnel,
    which is where the diagnostics contract says they belong
    (docs/reference/cli.md#diagnostics-and-stdout).
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "blocked"


class StateConsolidationRequiredError(CommandError):
    """A read-only load found legacy per-language state files still unmerged.

    Consolidating them rewrites ``.amussis/state.json`` and rotates the
    siblings, which a read-only command must not do, so the command refuses
    (exit ``3``) until a write-capable command consolidates.
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "state-consolidation-required"


class StateUnreadableError(CommandError):
    """A read-only load met a state document it cannot normalize without writing.

    The write-capable loader repairs such a document, recovers it from its
    backup or quarantines it; a read-only command must not change the state it
    judges, so the command refuses (exit ``3``) and names the command that
    recovers.
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "state-unreadable"


class TargetOutsideProjectError(CommandError):
    """A command was pointed at a tree whose results cannot be stored here.

    ``--path`` changes what is read, never where state lives: ``state_path``
    resolves ``get_project_root() / ".amussis"`` and the root is the
    environment/CWD.  A write-capable command aimed at another project would
    therefore record findings about different code in *this* project's state.
    The invocation is malformed in intent, not refused by a gate, so this is
    ``EXIT_USAGE`` (``2``) -- distinct from :class:`PlanGateBlockedError`.
    """

    default_exit_code: ClassVar[int] = EXIT_USAGE
    code: str = "usage"


class UntrustedStateDirectoryError(CommandError):
    """The project's ``.amussis`` state could write outside the project.

    Every state artifact (``state-<lang>.json``, ``plan.json``, ``config.json``,
    ``progression.jsonl``, ``query.json``, review packets) is written under
    ``<project>/.amussis``. A symlinked *directory* is followed
    (``mkdir(exist_ok=True)`` accepts it), and several writers follow a
    symlinked *file* instead of replacing it: the progression log is appended
    with ``open(..., "a")``, and ``Path.write_bytes`` and ``shutil.copy2`` open
    their destination for writing. So both the directory and each of its entries
    are checked.

    The verification walk is bounded by depth, unique-directory and
    inspected-entry budgets, so a tree too large to verify is refused with the
    exceeded budget named in the reason; a tree that cannot be resolved or read
    is refused as unreadable. The invocation is well-formed and nothing failed
    -- the environment is refused, like a gate.
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "blocked"


class LockTimeoutError(CommandError, TimeoutError):
    """Another amussis command held a state/plan lock past the wait deadline.

    The invocation is well-formed and nothing is broken -- the write is
    blocked until the holder releases, and retrying unchanged before then is
    pointless. That is the ``blocked`` category (``3``), not a failure: a
    wrapper can wait for the other command to finish and retry.

    The dual inheritance follows :class:`ForwardIncompatibleWriteRefused` and
    is load-bearing both ways: the CLI funnel only maps :class:`CommandError`
    to an exit code, so contention must be one to reach ``3`` instead of a
    traceback, while degrade-capable callers (the review-import plan sync)
    already catch ``TimeoutError`` around lock waits and must keep catching it.
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "blocked"


class ForwardIncompatibleWriteRefused(CommandError, ValueError):
    """A write door refused a document written by a newer amussis version.

    A forward-incompatible state or plan loads read-only: writing it back
    would downgrade the file and destroy the fields this build cannot parse.
    The refusal is deliberate and well-formed, so it shares the exit-code table
    with the other workflow refusals (``EXIT_BLOCKED``, ``3``).

    The dual inheritance is deliberate and load-bearing. The CLI funnel only
    maps :class:`CommandError` to an exit code, so the refusal must be one to
    reach ``3`` instead of a traceback. At the same time, library callers and
    degrade paths already catch ``ValueError`` around state/plan writes; the
    refusal must stay inside that family so those catches keep working instead
    of becoming a new uncaught exception type.
    """

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "forward-incompatible-write"


class TriageValidationError(CommandError):
    """Raised for invalid triage-stage attestation or workflow inputs.

    Attestation text and stage inputs are user-supplied arguments, so a
    rejection is a usage error.
    """

    default_exit_code: ClassVar[int] = EXIT_USAGE
    code: str = "usage"

class ReviewDimensionDataError(PacketValidationError):
    """The review-dimension payload on disk is missing, unreadable or invalid.

    Raised by the dimension loaders so the CLI renders a one-line refusal
    naming the file instead of a traceback. It joins the
    :class:`PacketValidationError` family (``2``) rather than bare
    ``CommandError`` (``1``): the payload is review input the operator can
    repair -- the supported custom-dimension flow is a hand-edited
    ``dimensions.override.json``, and the bundled copy is equally an
    "edit the named file and retry" fix. This is deliberately NOT a
    ``ValueError``: several review paths catch ``ValueError`` broadly around
    plugin/data access, and a validation failure that a ``log-and-continue``
    handler can swallow becomes the fail-open zero this class exists to
    prevent. Callers that must distinguish it catch this class (or
    ``CommandError``).
    """


class UsageError(CommandError):
    """The invocation or its input was wrong, and a more specific class does not fit.

    This is the taxonomy's largest category and it had no class, so every
    raise site that wanted ``2`` had to spell ``exit_code=EXIT_USAGE`` by hand
    -- and most did not, leaving ``2`` indistinguishable from ``1`` for a
    wrapper. Use this for a missing or contradictory flag
    (``--update-title requires --update-step``), an unknown enum value
    (``--fix nope``, ``dev nonsense``), a missing or malformed user-supplied
    file, or a rejected attestation/note. The remedy is always "fix the input
    and retry", which is what distinguishes it from :class:`CommandError`
    (nothing the user can change) and from :class:`PlanGateBlockedError`
    (well-formed, but pending work must drain first).

    Do not use it for a failure to write or read the product's own state: a
    disk error is a ``1`` no matter how the command was invoked.
    """

    default_exit_code: ClassVar[int] = EXIT_USAGE
    code: str = "usage"


class StateStoragePathError(UsageError):
    """The invocation asked for SQLite on a state path that cannot own a DB."""


class StateMigrationConflictError(UsageError):
    """A migration target exists with different state and was not forced."""


class StateReservedKeyError(ValueError):
    """A state document uses a key reserved for SQLite metadata."""


class StateStorageCorruptError(CommandError):
    """Persisted SQLite state is corrupt, unreadable, or fails integrity parity.

    Deliberately a bare ``CommandError`` (never ``ValueError`` or ``OSError``):
    ``JSON_PARSE_EXCEPTIONS`` contains both, and ``load_state`` catches that
    tuple to trigger the JSON backup/quarantine fallback. A SQLite integrity
    failure must fail closed instead of degrading to a JSON read.
    """

    code: str = "state-corrupt"


class StateStorageForwardIncompatibleError(CommandError):
    """SQLite state was written by a newer schema version and is read-only."""

    default_exit_code: ClassVar[int] = EXIT_BLOCKED
    code: str = "forward-incompatible-state"


class StateStorageOwnershipError(CommandError):
    """A SQLite target is not proven to be owned by Amussis; refuse to touch it."""

    code: str = "state-ownership"


class StateStorageReadOnlyError(CommandError):
    """SQLite state could not be read without writing or opening sidecars."""

    code: str = "state-read-only"


class GrammarUnavailable(Exception):
    """A tree-sitter grammar could not be initialised for a detector.

    Raised instead of returning no findings: "the grammar is missing" and "the
    code is clean" must never be the same observable result. Detector phases
    catch this, record reduced detector coverage and continue with zero
    findings, so a missing optional grammar degrades the scan visibly without
    aborting it.

    The base is deliberately plain :class:`Exception`, not ``RuntimeError``
    (which is what ``SignatureExtractionUnavailable`` subclasses).
    ``PARSE_INIT_ERRORS`` already contains ``RuntimeError``, and every raise
    site sits next to a handler for that tuple: a ``RuntimeError``-derived
    subclass would be swallowed by the handler that is meant to *report* it,
    leaving the silent zero this class exists to remove. Do not "tidy" the base
    class to ``RuntimeError``.

    Lives here, at the base layer, so both ``engine.detectors`` (L1) and
    ``languages._framework`` (L2) can import it downward; the tree-sitter
    package re-exports it as the public name.
    """

    def __init__(self, grammar: str, cause: BaseException | None = None) -> None:
        detail = f" ({cause})" if cause is not None else ""
        super().__init__(f"tree-sitter grammar '{grammar}' is unavailable{detail}")
        self.grammar = grammar
        self.cause = cause

# The throw-prone exchange of decoding and parsing a persisted JSON document.
#
# Reading a JSON artifact off disk is never a pure operation: the bytes may be
# unreadable (``OSError``), may not be UTF-8 (``UnicodeDecodeError``), or may
# not be the document the reader expects (``ValueError``, which already covers
# ``json.JSONDecodeError``).  A pathologically nested document adds a fourth
# failure mode: ``json.loads`` raises ``RecursionError``, which subclasses
# ``RuntimeError`` -- not ``ValueError`` -- so a catch of the first three alone
# lets it escape as a raw traceback.  Such a document is just as unparseable as
# a torn write, and every read door that uses this tuple must degrade it like
# corruption -- backup, quarantine, fresh start -- never crash.
#
# ``TypeError`` is deliberately absent: unlike these, it signals a programming
# error at the call site, and swallowing it would mask bugs.
JSON_PARSE_EXCEPTIONS: tuple[type[BaseException], ...] = (
    OSError,
    UnicodeDecodeError,
    ValueError,
    RecursionError,
)

PLAN_LOAD_EXCEPTIONS = (
    OSError,
    ValueError,
    UnicodeDecodeError,
    json.JSONDecodeError,
    RecursionError,
)

__all__ = [
    "EXIT_BLOCKED",
    "EXIT_FAILURE",
    "EXIT_INTERRUPTED",
    "EXIT_OK",
    "EXIT_USAGE",
    "CommandError",
    "ForwardIncompatibleWriteRefused",
    "GrammarUnavailable",
    "JSON_PARSE_EXCEPTIONS",
    "LockTimeoutError",
    "PLAN_LOAD_EXCEPTIONS",
    "PacketValidationError",
    "PlanGateBlockedError",
    "ReviewDimensionDataError",
    "ScanRequiredError",
    "StateConsolidationRequiredError",
    "StateMigrationConflictError",
    "StateReservedKeyError",
    "StateStorageCorruptError",
    "StateStorageForwardIncompatibleError",
    "StateStorageOwnershipError",
    "StateStoragePathError",
    "StateStorageReadOnlyError",
    "StateUnreadableError",
    "TargetOutsideProjectError",
    "TriageValidationError",
    "UntrustedStateDirectoryError",
    "UsageError",
]
