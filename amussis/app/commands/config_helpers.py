"""Small helpers kept beside :mod:`amussis.app.commands.config`.

Split out so the config command module stays within its size ratchet.
"""

from __future__ import annotations

from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.terminal import colorize


def _invalid_tag(usable: bool, clamped: bool) -> str:
    """Tag an ignored stored value, distinguishing clamp from default fallback.

    A value consumers clamp into range (``target_strict_score`` 150 -> 100.0)
    or reject as non-finite was numeric; saying "using default" would
    misreport the effective display. Only a non-numeric value that fell back
    to the schema default gets the default wording.
    """
    if usable:
        return ""
    if clamped:
        return colorize(" (invalid, clamped)", "yellow")
    return colorize(" (invalid, using default)", "yellow")


def _usage_error(exc: Exception) -> CommandError:
    """Render an exception's first argument as a clean usage message.

    ``str(KeyError(msg))`` reprs its argument, so the operator saw quotes
    around the message -- ``'Unknown config key: nosuchkey'`` with the leading
    and trailing quote -- for the one class of mistake whose text was written
    to be read verbatim.
    """
    message = exc.args[0] if exc.args else str(exc)
    return UsageError(str(message))
