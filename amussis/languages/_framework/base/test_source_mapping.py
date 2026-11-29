"""Deterministic fuzzy test-to-source matching shared by language backends.

Every language backend maps a test file to the production file it covers by
deriving candidate paths from the test's own name (``test_X.py`` -> ``X.py``)
and checking them against the project's production set. That exact-path step is
precise and order-independent.

The fallback for layouts where the source lives in a different directory tree
than its test cannot be precise: it matches on basename alone, so any number of
production files may qualify. Two properties matter there, and this module
enforces both.

Determinism
    Iterating a ``set`` of production paths yields a different order on every
    interpreter run (``PYTHONHASHSEED``). Returning "the first basename match"
    therefore made the reported set of untested files change between identical
    scans: ``languages/cxx/tests/test_commands.py`` resolved to
    ``languages/rust/commands.py`` on one seed and to
    ``app/commands/plan/triage/stages/commands.py`` on another, moving the
    coverage score with it.

Honesty
    A basename shared by several production files is not evidence for any one
    of them. Crediting one arbitrarily hides an untested file and inflates the
    coverage score, so an unresolved tie returns ``None`` -- the file stays
    reported as untested, which is the safe direction. A tie is broken only by
    real evidence: the candidate sharing the longest directory prefix with the
    test (same package) wins, and only when that winner is unique.
"""

from __future__ import annotations

import os
from collections.abc import Iterable


def _shared_prefix_length(left: str, right: str) -> int:
    """Return how many leading path components ``left`` and ``right`` share."""
    shared = 0
    for a, b in zip(left.split(os.sep), right.split(os.sep)):
        if a != b:
            break
        shared += 1
    return shared


def _resolve_matches(test_path: str, matches: list[str]) -> str | None:
    """Pick the one production file ``matches`` agrees on, or ``None``.

    ``matches`` are production files that already qualified by some
    order-independent test (basename equality, path suffix). One candidate is
    the answer. Several are only resolvable when exactly one shares the longest
    directory prefix with the test -- otherwise crediting any of them would hide
    an untested file, so this refuses.
    """
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]

    test_dir = os.path.dirname(test_path)
    ranked = sorted(
        matches,
        key=lambda path: (
            -_shared_prefix_length(test_dir, os.path.dirname(path)),
            path,
        ),
    )
    best = ranked[0]
    best_score = _shared_prefix_length(test_dir, os.path.dirname(best))
    if _shared_prefix_length(test_dir, os.path.dirname(ranked[1])) == best_score:
        return None
    return best


def match_production_by_basename(
    test_path: str,
    production_files: Iterable[str],
    candidate_basenames: set[str],
) -> str | None:
    """Pick one production file by basename, or ``None`` when that is a guess.

    ``candidate_basenames`` are the basenames derived from the test's own name.
    """
    return _resolve_matches(
        test_path,
        [p for p in production_files if os.path.basename(p) in candidate_basenames],
    )


def match_production_by_suffix(
    test_path: str,
    production_files: Iterable[str],
    candidate_suffixes: Iterable[str],
) -> str | None:
    """Pick one production file ending in a candidate path suffix.

    ``candidate_suffixes`` are root-relative paths derived from the test's own
    location (``app/Models/User.php``). Suffixes are tried in the order given,
    so the caller's preference -- most specific first -- is preserved.
    """
    for suffix in candidate_suffixes:
        matches = [
            p
            for p in production_files
            if p.replace("\\", "/").endswith(suffix)
        ]
        if matches:
            return _resolve_matches(test_path, matches)
    return None


__all__ = ["match_production_by_basename", "match_production_by_suffix"]
