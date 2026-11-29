"""Shared language-plugin registry accessor for cross-language contract tests.

Batch F, finding F3/F-D: ``_full_langs()`` was defined twice — byte-identical
bodies in ``test_lang_standardization.py`` and ``test_lang_test_layout.py`` —
and iterated by eleven tests, none of which guarded against an empty result.
Forcing the helper to ``[]`` produced ``14 passed, 1 skipped, 0 failed``: every
loop asserted nothing.

Two defects, one fix:

* the duplication meant a guard added to one file left the other vacuous, so
  the accessor now lives here and both files import it;
* the guard lives in the accessor rather than at eleven call sites, so it
  cannot be forgotten at a new call site.
"""

from __future__ import annotations

from amussis.languages import available_langs, get_lang


def full_langs() -> list[str]:
    """Return language plugins with full-depth integration, refusing emptiness.

    An empty list is not a valid answer for the callers: they iterate it to
    assert cross-language contracts, so an empty registry turns eleven contract
    tests into no-ops. Raising here makes that a failure instead of a silent
    pass.
    """
    langs = [
        lang for lang in available_langs() if get_lang(lang).integration_depth == "full"
    ]
    assert langs, (
        "no full-depth language plugins registered — the contract tests that "
        "iterate this list would assert nothing"
    )
    return langs


__all__ = ["full_langs"]
