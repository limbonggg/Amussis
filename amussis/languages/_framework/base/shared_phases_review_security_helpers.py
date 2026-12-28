"""Security-phase helpers extracted from shared_phases_review."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.languages._framework.base.shared_phases_cache import (
    _load_cached_security_result,
    _store_cached_security_result,
)
from amussis.languages._framework.base.shared_phases_prefetch import (
    _PREFETCH_SECURITY_KEY,
    _consume_prefetch_result,
)
from amussis.languages._framework.base.types import (
    DetectorEntry,
    LangRuntimeContract,
    LangSecurityResult,
)
from amussis.engine.contracts.zones import FileZoneMap

_SECURITY_GENERIC_SKIPPED_KEY = "skipped"


def _unreadable_file_count(scanned: object) -> int:
    """Files the security detector could not read, carried on its scan count.

    Injectable detector doubles return a plain ``int``; only the real detector
    attaches ``.skipped`` (see ``SecurityScanCount``), so an unknown shape reads
    as "nothing skipped" rather than inventing reduced coverage.
    """
    try:
        return max(0, int(getattr(scanned, "skipped", 0)))
    except (TypeError, ValueError):
        return 0


def _cached_unreadable_file_count(cache: dict[str, object]) -> int:
    """Replay the skipped-file count stored beside the cached generic entries."""
    raw_count = cache.get(_SECURITY_GENERIC_SKIPPED_KEY, 0)
    if not isinstance(raw_count, (str, bytes, int, float)):
        return 0
    try:
        return max(0, int(raw_count))
    except (TypeError, ValueError):
        return 0


def _generic_security_entries(
    path: Path,
    lang: LangRuntimeContract,
    generic_cache: dict[str, object] | None,
    files: list[str],
    zone_map: FileZoneMap | None,
    security_fingerprint: str,
    detect_security_issues: Callable[..., tuple[list[DetectorEntry], int]],
) -> tuple[list[DetectorEntry], int, int]:
    generic_result = (
        _load_cached_security_result(
            generic_cache,
            fingerprint=security_fingerprint,
        )
        if isinstance(generic_cache, dict)
        else None
    )
    if generic_result is not None:
        entries = list(generic_result.entries)
        cross_lang_scanned = generic_result.files_scanned
        assert isinstance(generic_cache, dict)
        skipped_files = _cached_unreadable_file_count(generic_cache)
        return entries, cross_lang_scanned, skipped_files
    entries, cross_lang_scanned = detect_security_issues(
        files,
        zone_map,
        lang.name,
        scan_root=path,
    )
    skipped_files = _unreadable_file_count(cross_lang_scanned)
    if isinstance(generic_cache, dict):
        _store_cached_security_result(
            generic_cache,
            fingerprint=security_fingerprint,
            result=LangSecurityResult(
                entries=list(entries),
                files_scanned=max(0, int(cross_lang_scanned)),
            ),
        )
        generic_cache[_SECURITY_GENERIC_SKIPPED_KEY] = skipped_files
    return entries, cross_lang_scanned, skipped_files


def _lang_security_result(
    path: Path,
    lang: LangRuntimeContract,
    zone_map: FileZoneMap | None,
    files: list[str],
    security_fingerprint: str,
    security_cache: dict[str, object] | None,
) -> LangSecurityResult:
    lang_result = (
        _load_cached_security_result(
            security_cache,
            fingerprint=security_fingerprint,
        )
        if isinstance(security_cache, dict)
        else None
    )
    if lang_result is None:
        prefetched = _consume_prefetch_result(
            lang, _PREFETCH_SECURITY_KEY, scan_root=path, zone_map=zone_map,
            files=files, fingerprint=security_fingerprint,
        )
        lang_result = prefetched if isinstance(prefetched, LangSecurityResult) else None
        if lang_result is None:
            lang_result = lang.detect_lang_security_detailed(files, zone_map)
        if isinstance(security_cache, dict):
            _store_cached_security_result(
                security_cache,
                fingerprint=security_fingerprint,
                result=lang_result,
            )
    return lang_result
