"""One refusal policy for the whole ``plan triage`` package.

A triage refusal is not an answer.  When a stage or a confirmation refuses,
nothing was recorded, nothing was confirmed and the plan did not change — but
a printed line on stdout plus exit 0 tells an agent driver the opposite, and
the driver moves on to the next stage as if the gate had been cleared.  So
every refusal in this package raises:

* :class:`~amussis.base.exception_sets.TriageValidationError` (exit ``2``)
  when the caller's *input* is the problem — a missing ``--report``, a report
  or attestation that is too short, JSON that will not decode, evidence that
  cannot be parsed.  ``2`` means "fix the argument and retry".
* :class:`~amussis.base.exception_sets.PlanGateBlockedError` (exit ``3``)
  when the input is fine and a *workflow gate* refused — the predecessor
  stage is not complete, the cluster work has not been done, the report does
  not cite enough issues.  ``3`` means "drain the queue first"; retrying with
  the same argument is pointless.

The reason travels on the exception, so ``cli.py`` writes it to stderr and
stdout keeps carrying only progress the caller asked for.

Several shared helpers (``stages.rendering``, ``stages.flow_helpers``,
``lifecycle``) still render their diagnostics straight to stdout.  Their
contracts are consumed by the review runners, so they are not rewritten here;
call sites in this package run them through :func:`captured_stdout` and put
the captured text on the exception instead of letting it reach stdout.
"""

from __future__ import annotations

import contextlib
import io
from collections.abc import Iterable
from typing import Any, Callable

from amussis.base.exception_sets import PlanGateBlockedError, TriageValidationError

__all__ = [
    "captured_stdout",
    "refuse_blocked",
    "refuse_usage",
    "refusal_from_lines",
]


def refuse_usage(message: str) -> TriageValidationError:
    """Build the exit-2 refusal for malformed or missing triage input.

    Returned rather than raised so a call site reads ``raise refuse_usage(...)``
    and the refusal stays the last statement of the branch.
    """
    return TriageValidationError(message)


def refuse_blocked(message: str) -> PlanGateBlockedError:
    """Build the exit-3 refusal for a workflow-gate refusal."""
    return PlanGateBlockedError(message)


def captured_stdout(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> tuple[Any, str]:
    """Run ``fn`` and return ``(result, whatever_it_printed)``.

    Used at the boundary where a shared helper renders a diagnostic that this
    package must deliver as a refusal reason instead of as stdout prose.  An
    in-memory stream is not a tty, so ``colorize`` contributes no escape
    sequences and the captured text is plain — safe to put on an exception
    message.  Leading indentation is stripped because ``emit_error`` supplies
    its own two-space prefix on stderr.
    """
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = fn(*args, **kwargs)
    return result, buffer.getvalue().strip()


def refusal_from_lines(lines: Iterable[str]) -> str:
    """Join the lines one decision core emitted into a single refusal message.

    Engine cores emit pre-rendered text that already carries the two-space
    margin the terminal renderer used to print it, so only the first line is
    dedented: ``emit_error`` supplies that margin on stderr and the rest of the
    block keeps the layout the core chose.
    """
    rendered = list(lines)
    if not rendered:
        return ""
    return "\n".join([rendered[0].lstrip(), *rendered[1:]])
