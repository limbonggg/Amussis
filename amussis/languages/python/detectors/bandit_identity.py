"""Identity helpers for bandit findings.

Bandit renders ``code`` as a numbered context block, so the content digest
must strip those prefixes; repeated identical findings are spelled as
trailing occurrences (``#2``…). The normalization itself lives in the L1
contract :mod:`amussis.engine.contracts.security_identity` so the mint and
the state migration share one rule.
"""

from __future__ import annotations

from amussis.engine.contracts.security_identity import identity_content


def assign_occurrence_suffixes(entries: list[dict]) -> None:
    """Give repeated ``(file, name)`` findings ``#2``/``#3``… names in place.

    Identity is content, so two genuinely identical findings in one file mint
    the same name. The state contract spells occurrences as a trailing ``#N``
    (bare is the first), and without the suffix the second record would
    overwrite the first at merge time. Entries are deduped by position first,
    so only findings at different positions are counted.
    """
    seen: dict[tuple[str, str], int] = {}
    for entry in entries:
        key = (str(entry.get("file", "")), str(entry.get("name", "")))
        occurrence = seen.get(key, 0) + 1
        seen[key] = occurrence
        if occurrence > 1:
            entry["name"] = f"{key[1]}#{occurrence}"


__all__ = ["assign_occurrence_suffixes", "identity_content"]
