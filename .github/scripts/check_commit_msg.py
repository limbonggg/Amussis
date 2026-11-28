#!/usr/bin/env python3
"""Reject internal-development references in commit messages.

Commit messages ship to every user who reads the history; internal process
terms (wave numbers, mission files, harness-internal URI schemes) mean
nothing to them and leak how the sausage is made. Describe the user-visible
change instead of the internal wave/mission that produced it.

This gate runs through the commit-msg hook when that hook is installed
(`make install-hooks`).

Standard library only, mirroring `.github/scripts/scan_blobs.py`.

Exit codes: 0 clean, 1 findings, 2 configuration error.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# (rule name, pattern, hint). Patterns stay narrow on purpose: a gate that
# fires on ordinary prose trains authors to bypass it.
RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "wave-reference",
        re.compile(r"\bwave[ -]?\d+|\bW\d{2,}\b", re.IGNORECASE),
        "name the user-visible change, not the internal wave",
    ),
    (
        "internal-uri",
        re.compile(r"\b(?:local|agent|history|proc|skill|cfg|out)://\S+"),
        "internal harness paths do not exist for readers of this history",
    ),
)


@dataclass(frozen=True)
class Finding:
    line: int
    matched: str
    rule: str


def check_message(text: str) -> list[Finding]:
    """Return one finding per offending match; git comment lines are skipped."""
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.startswith("#"):
            continue
        for rule, pattern, _ in RULES:
            for match in pattern.finditer(line):
                findings.append(Finding(lineno, match.group(0), rule))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reject internal-development references in a commit message."
    )
    parser.add_argument("path", help="path to the commit-message file")
    args = parser.parse_args(argv)
    try:
        text = Path(args.path).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"check_commit_msg: cannot read {args.path}: {exc}", file=sys.stderr)
        return 2
    findings = check_message(text)
    if not findings:
        return 0
    print(
        "commit message must stay user-facing: "
        "internal development reference(s) found:",
        file=sys.stderr,
    )
    hints = {rule: hint for rule, _, hint in RULES}
    for finding in findings:
        print(
            f"  line {finding.line}: {finding.matched!r} "
            f"({finding.rule}; {hints[finding.rule]})",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
