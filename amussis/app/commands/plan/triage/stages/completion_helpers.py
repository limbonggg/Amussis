"""Stdout capture and refusal-replay helpers for triage completion."""

from __future__ import annotations

import contextlib
import io
import sys
from collections.abc import Callable

from amussis.base.output.terminal import colorize, safe_block

from ..validation.refusals import refusal_from_lines


class _TtyMirror(io.StringIO):
    """A capture buffer that reports the real stdout's TTY status.

    ``colorize`` resolves ``sys.stdout`` at call time and gates on
    ``isatty()``. A plain in-memory buffer is not a TTY, so every captured
    print would render without colour and the replay would silently drop the
    escapes a terminal user would have seen. Mirroring the real stdout keeps
    the captured text byte-identical to what the callee prints on its own.
    """

    def __init__(self, tty: bool, encoding: str) -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:
        return self._encoding
    @encoding.setter
    def encoding(self, value: str) -> None:
        self._encoding = value


def _capture_stdout_verbatim(
    fn: Callable[..., object], *args: object, **kwargs: object
) -> tuple[object, str]:
    """Run ``fn`` with stdout captured verbatim, escape sequences included.

    Returns ``(result, captured_text)``. The text keeps the colour and the
    indentation the callee produced, so a caller that replays it on stdout
    reproduces exactly what the callee would have printed. A caller that puts
    it on an exception must run it through :func:`safe_block` first: refusals
    are plain text by contract, and a log file must not collect terminal
    control sequences.

    The replay stays verbatim because the only thing it can carry is what the
    captured code printed: when stdout is a live terminal ``_TtyMirror``
    reports True and ``colorize`` emits its escape pairs into the capture, and
    on a redirected stdout it reports False and the capture holds plain text,
    where :func:`safe_block` would have been a no-op. Mirroring itself bounds
    nothing -- a CSI sequence inside an untrusted *fragment* would ride the
    replay untouched. So the hardening lives one level down, where fragments
    are composed: every printer under this capture wraps its repo-derived
    names in ``safe_display(..., limit=0)``, the same rule the engine decision
    cores follow, and what is left on stdout is only ``colorize``'s own pairs.
    A new printer that prints a raw name breaks that rule, not the replay.

    This is deliberately not :func:`captured_stdout`: that helper strips the
    captured text, which is right for an exception payload but destroys the
    replay of a gate's success-path output. The gate cannot be run twice to
    recover the two renderings — the auto-confirm gates persist the plan.

    A stream that cannot answer ``isatty()`` is treated as not-a-TTY, which is
    the safe direction: no escapes are emitted into the capture, so the replay
    stays plain rather than crashing the gate it wraps.
    """
    try:
        tty = sys.stdout.isatty()
    except (AttributeError, OSError, ValueError):
        tty = False
    buffer = _TtyMirror(tty, getattr(sys.stdout, "encoding", None) or "utf-8")
    with contextlib.redirect_stdout(buffer):
        result = fn(*args, **kwargs)
    return result, buffer.getvalue()


def _print_completion_coverage_warning(*, organized: int, total: int) -> None:
    """Print the benign partial-coverage notice at completion time.

    Only the ``organized < total`` case lives here, and it is a notice rather
    than a refusal — completion proceeds, so it stays on stdout at exit 0.
    The zero-coverage case used to print from this function and then ``return``
    one line later; it is a refusal and now raises at the call site, so the
    text reaches stderr instead of being read as progress by an agent driver.
    """
    if total <= 0 or organized >= total:
        return
    remaining = total - organized
    print(
        colorize(
            f"  Warning: {remaining}/{total} issues are not yet in any cluster.",
            "yellow",
        )
    )


def _run_refusing_gate(
    gate: Callable[[], object],
    refuse: Callable[[str], Exception],
    fallback: str,
) -> object:
    """Run a guidance-emitting gate and turn its refusal into a non-zero exit.

    The completion gates print their guidance and return a falsy value. A
    refusal on stdout with exit 0 is read as success by whatever drives
    ``plan triage``, so the captured text goes onto the exception instead:
    stderr, non-zero, one machine-readable outcome. The exception carries the
    :func:`safe_block` copy, so the whole control-sequence class is gone — not
    just the CSI forms — while the guidance keeps its line breaks.

    A gate that PASSES can still print — the auto-confirm line, the
    new-issues recap — so benign output is replayed rather than swallowed,
    and it is replayed verbatim so its colour and indentation survive.
    """
    result, captured = _capture_stdout_verbatim(gate)
    if not result:
        raise refuse(safe_block(captured).strip() or fallback)
    if captured.strip():
        sys.stdout.write(captured)
    return result


def _run_refusing_lookup(
    fn: Callable[..., object],
    refuse: Callable[[str], Exception],
    fallback: str,
    *args: object,
    **kwargs: object,
) -> object:
    """Run a helper that signals refusal by returning ``None``.

    Same contract as :func:`_run_refusing_gate` for the validators that hand
    back a resolved value instead of a boolean — ``--strategy`` resolution, the
    attestation prompt. Their guidance is printed by the decision core, so it
    is captured onto the exception; a helper that succeeds while printing a
    recap keeps that recap on stdout.
    """
    result, captured = _capture_stdout_verbatim(fn, *args, **kwargs)
    if result is None:
        raise refuse(
            refusal_from_lines(safe_block(captured).splitlines()) or fallback
        )
    if captured.strip():
        sys.stdout.write(captured)
    return result


def _print_completion_jump_back_guidance() -> None:
    """Print the post-summary guidance for revisiting earlier triage stages."""
    print()
    print(
        colorize(
            "  To revise an earlier stage: amussis plan triage --stage <observe|reflect|organize|enrich|sense-check>",
            "dim",
        )
    )
    print(colorize("  Pass --report to update, or omit to keep existing analysis.", "dim"))
