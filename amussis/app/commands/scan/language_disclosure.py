"""Disclosure helpers for languages a scan could not or did not cover.

A file finder that raises proves nothing about its language: it may be
absent, present, or half-readable.  These helpers keep that distinction
visible -- one stderr warning per failed probe -- and say what a
single-language scan left out.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from pathlib import Path

from amussis.app.commands.helpers.by_language import detect_present_languages_detailed
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import colorize
from amussis.languages.framework import get_lang


def warn_finder_errors(finder_errors: Mapping[str, str]) -> None:
    """Name every language whose file finder failed, on stderr.

    A finder that raised proves nothing about its language: it may be
    absent, present, or half-readable.  Without this warning a language that
    was never looked at leaves no trace at all.
    """
    for lang_name in sorted(finder_errors):
        print(
            colorize(
                f"  * Language probe failed for '{lang_name}': "
                f"{finder_errors[lang_name]} -- its files were not scanned.",
                "yellow",
                stream=sys.stderr,
            ),
            file=sys.stderr,
        )


def unscanned_language_counts(
    path: Path, scanned: str | None
) -> tuple[list[tuple[str, int]], dict[str, str]]:
    """Return ``(rows, finder_errors)`` for every present language but *scanned*.

    ``rows`` holds ``(language, file count)`` for the languages whose finder
    reported files; presence and finder failures come from
    :func:`detect_present_languages_detailed`, so this disclosure and the
    presence-only callers cannot disagree about which languages are present.
    A language whose finder raised is returned in ``finder_errors`` instead
    of being dropped: "found nothing" and "could not look" are different
    facts.
    """
    present, finder_errors = detect_present_languages_detailed(path)
    if scanned is not None:
        finder_errors.pop(scanned, None)
    rows: list[tuple[str, int]] = []
    for lang_name in present:
        if lang_name == scanned:
            continue
        lang = get_lang(lang_name)
        finder = getattr(lang, "file_finder", None)
        count = len(finder(path)) if finder else 0
        if count > 0:
            rows.append((lang_name, count))
    return sorted(rows, key=lambda row: (-row[1], row[0])), finder_errors


def disclose_unscanned_languages(args: argparse.Namespace, runtime) -> None:
    """Say what a single-language scan left out, and how to include it.

    One ``scan`` commits to one language -- the explicit ``--lang`` or the
    auto-detected winner -- and scores only that language's files.  On a
    polyglot tree the headline then reads ``100.0/100`` for a repository whose
    other languages were never opened: three files measured, fifteen implied.
    ``--by-language`` is the remedy, and it has to be said at the moment the
    number is printed rather than reconstructed later by whoever wonders why
    the score moved.
    """
    if getattr(args, "_by_language_child", False):
        return
    scanned = getattr(getattr(runtime, "lang", None), "name", None)
    if not scanned:
        return
    path = Path(getattr(args, "path", None) or get_project_root())
    unscanned, finder_errors = unscanned_language_counts(path, scanned)
    warn_finder_errors(finder_errors)
    if not unscanned:
        return
    total = sum(count for _name, count in unscanned)
    listed = ", ".join(f"{name} ({count})" for name, count in unscanned)
    plural = total != 1
    print(
        colorize(
            f"  * Scanned {scanned} only: {total} file{'s' if plural else ''} in "
            f"other language{'s' if plural else ''} "
            f"{'were' if plural else 'was'} not scanned -- {listed}.",
            "yellow",
        )
    )
    print(
        colorize(
            "    The score below covers those files alone, not the project. "
            "Run `amussis scan --by-language` to score every language.",
            "yellow",
        )
    )


__all__ = [
    "disclose_unscanned_languages",
    "unscanned_language_counts",
    "warn_finder_errors",
]
