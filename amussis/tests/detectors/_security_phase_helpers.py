"""Shared security-phase language doubles for detector tests."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

from amussis.languages._framework.base.types import LangSecurityResult


def make_security_lang(
    review_cache: dict | None,
    detect: Callable[..., LangSecurityResult],
) -> SimpleNamespace:
    return SimpleNamespace(
        zone_map=None,
        name="python",
        file_finder=lambda _path: ["src/app.py"],
        review_cache=review_cache,
        runtime_cache={},
        detector_coverage={},
        detect_lang_security_detailed=detect,
    )
