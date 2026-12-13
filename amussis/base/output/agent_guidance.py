"""Honest labeled guidance lines for the operating agent."""

from __future__ import annotations

import textwrap


# Guidance for working a subjective review item, shared by every surface
# that hands one to the operating agent (the rendered item and the
# post-render resolution hint) so the two cannot drift apart.
SUBJECTIVE_REVIEW_GUIDANCE = (
    "Hey — this is a subjective review item. Run"
    " `amussis review --prepare` to generate the"
    " review packet (one batch per dimension)."
    " Review each batch with your LLM/agent of"
    " choice, write ALL issues to issues.json,"
    " then import with `--import issues.json"
    " --scan-after-import`. Batches are"
    " pre-defined — do NOT regroup them yourself."
)


def print_agent_guidance(text: str) -> None:
    """Print tool-authored guidance lines for the operating agent.

    Every line is prefixed ``amussis ─`` so authorship is unambiguous:
    this is the tool speaking, never a user turn. No box that mimics
    harness-rendered user input — output-injection defenses belong to
    the agent, not to us.
    """
    print()
    for line in textwrap.wrap(text, width=72):
        print(f"amussis ─ {line}")
