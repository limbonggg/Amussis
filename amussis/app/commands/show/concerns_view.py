"""Concerns special-view rendering helpers for show command."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine._concerns.generators import generate_concerns


def _show_concerns(state: dict, lang_name: str | None) -> None:
    """Render current design concerns from mechanical signals."""
    concerns = generate_concerns(state)
    if not concerns:
        print(colorize("  No design concerns detected.", "green"))
        return

    print(colorize(f"\n  {len(concerns)} design concern(s):\n", "bold"))
    dismissals = coerce_mapping(state.get("concern_dismissals"))

    for i, concern in enumerate(concerns, 1):
        # concern.type is engine-authored: a closed set of literals in
        # engine/_concerns (text._classify plus the two generator literals), so
        # it is not payload-derived. Everything else below comes from issue
        # records or dismissal prose and is sanitised inline.
        print(
            colorize(
                f"  {i}. [{concern.type}] {safe_display(concern.file, limit=0)}",
                "cyan",
            )
        )
        print(f"     {safe_display(concern.summary, limit=0)}")
        for evidence in concern.evidence:
            print(
                colorize(
                    f"       - {safe_display(evidence, limit=0)}", "dim"
                )
            )
        print(
            colorize(
                f"     ? {safe_display(concern.question, limit=0)}", "yellow"
            )
        )

        prev = dismissals.get(concern.fingerprint)
        if isinstance(prev, dict):
            reasoning = prev.get("reasoning", "")
            if reasoning:
                print(
                    colorize(
                        "     (previously dismissed: "
                        f"{safe_display(reasoning, limit=0)})",
                        "dim",
                    )
                )
        print()


__all__ = ["_show_concerns"]
