"""Terminal rendering for structured messages emitted by engine decision cores.

Engine cores decide *what* the operator should read; the application decides
how it looks.  A core therefore hands the application a
:class:`DecisionMessage` and this module turns it into terminal output.
"""

from __future__ import annotations

from amussis.base.output.terminal import colorize
from amussis.engine._plan.triage.validation.decision_messages import DecisionMessage


def render_decision_message(message: DecisionMessage) -> None:
    """Render one decision message on stdout.

    A message with a colour is rendered through ``colorize`` exactly as the
    pre-move ``print(colorize(...))`` sites did; an uncoloured message is
    printed verbatim.
    """
    if message.color is None:
        print(message.text)
        return
    print(colorize(message.text, message.color))


__all__ = ["render_decision_message"]
