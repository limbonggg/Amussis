"""Raw/display diagnostic pairs for triage terminal boundaries."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.output.terminal import safe_block, safe_display


@dataclass(frozen=True)
class Diagnostic:
    """A diagnostic that keeps its raw contract separate from stdout rendering.

    ``raw`` is the value returned to callers, written to run logs, and stored in
    machine summaries.  ``display`` is derived from the same trusted template,
    with dynamic fragments passed through :func:`safe_display` so a hostile
    value cannot inject control characters or a forged stdout line while
    trusted multiline layout remains intact.
    """

    raw: str
    display: str

    @classmethod
    def from_template(cls, template: str, **values: object) -> Diagnostic:
        """Build raw/display text from one trusted template.

        Dynamic fragments are rendered raw for ``raw`` and through
        ``safe_display`` for ``display``.  Static template newlines and
        indentation therefore remain canonical instead of being collapsed.
        """
        return cls(
            raw=template.format(**values),
            display=template.format(
                **{key: safe_display(value, limit=0) for key, value in values.items()}
            ),
        )

    @classmethod
    def static(cls, message: str) -> Diagnostic:
        """Build a diagnostic whose trusted text is safe for both surfaces."""
        return cls(raw=message, display=message)

    @classmethod
    def from_pair(cls, raw: str, display: str | None = None) -> Diagnostic:
        """Build from a raw string plus an optional precomputed display copy.

        With ``display=None`` the raw text is trusted static producer text —
        the engine's evidence validators deliberately leave ``display_message``
        unset for canonical multiline templates, and their stdout formatter
        falls back to the raw message preserving layout.  The display copy
        therefore goes through :func:`safe_block` (layout preserved, control
        characters neutralised), not :func:`safe_display`, whose whitespace
        collapsing would destroy the template's structure.
        """
        return cls(raw=raw, display=safe_block(raw) if display is None else display)


__all__ = ["Diagnostic"]
