"""Ruff ``noqa`` suppression index for bandit findings.

Split out of :mod:`amussis.languages.python.detectors.bandit_adapter` to keep
the adapter under the module-size ratchet.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

_NOQA_RE = re.compile(
    r"#\s*noqa(?::\s*(?P<codes>[A-Z]+[0-9]+(?:[,\s]+[A-Z]+[0-9]+)*))?",
    re.IGNORECASE,
)


class NoqaIndex:
    """Per-run cache of ruff ``noqa`` suppressions, parsed once per path.

    Honors ruff's flake8-bandit suppressions the way Bandit honors its own
    ``nosec``: a bare ``noqa`` suppresses every check on the line, and
    ``noqa: S608`` (optionally among other codes) suppresses the Bandit test
    whose number matches — ``B608``. Without this, every ruff-suppressed site is
    reported twice: silenced by ruff, re-flagged by Bandit. Bandit strips its own
    ``nosec`` lines before results reach this adapter, so only the ruff form is
    handled here.

    A scan reports many findings per file, so each path is parsed once per run
    and lookups become dict reads instead of fresh file reads. Entries map a
    line number to ``None`` for a bare noqa or to the casefolded codes otherwise.
    """

    def __init__(self) -> None:
        self._lines: dict[Path, dict[int, frozenset[str] | None]] = {}

    def suppressed(self, filepath: str, line_number: int, test_id: str) -> bool:
        """Return True if the source line carries a ruff ``noqa`` for *test_id*."""
        if line_number <= 0 or not (test_id.startswith("B") and test_id[1:].isdigit()):
            return False
        path = Path(filepath)
        if not path.is_absolute():
            path = get_project_root() / filepath
        lines = self._lines.get(path)
        if lines is None:
            lines = self._parse(path)
            self._lines[path] = lines
        if line_number not in lines:
            return False
        codes = lines[line_number]
        if codes is None:
            return True
        ruff_code = f"S{test_id[1:]}"
        return ruff_code.casefold() in codes

    @staticmethod
    def _parse(path: Path) -> dict[int, frozenset[str] | None]:
        """Map noqa-bearing lines of *path*; unreadable files index as empty."""
        lines: dict[int, frozenset[str] | None] = {}
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                for number, text in enumerate(handle, start=1):
                    match = _NOQA_RE.search(text)
                    if match is None:
                        continue
                    codes = match.group("codes")
                    lines[number] = (
                        None
                        if codes is None
                        else frozenset(
                            token.casefold()
                            for token in re.split(r"[,\s]+", codes.strip())
                            if token
                        )
                    )
        except OSError as exc:
            log_best_effort_failure(logger, f"read noqa source file {path}", exc)
        return lines


__all__ = ["NoqaIndex"]
