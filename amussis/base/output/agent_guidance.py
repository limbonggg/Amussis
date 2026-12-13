"""Honest labeled guidance lines for the operating agent."""

from __future__ import annotations

import textwrap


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
