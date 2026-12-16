"""Detector-cache layer for shared review phases.

Cache payload access, per-language salting, tool identity keys, content
fingerprints and the cached boilerplate/security result load-store pairs
consumed by the review phase runners and the prefetch machinery.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
from pathlib import Path
from typing import Any, Literal, cast

from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.discovery.paths import get_project_root
from amussis.base.exec_resolution import resolve_tool_path
from amussis.base.tooling import compute_tool_hash
from amussis.languages._framework.base.shared_phases_helpers import _coverage_to_dict
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorEntry,
    LangSecurityResult,
    LangRuntimeContract,
)
from amussis.languages._framework.base.shared_phases_cache_validation import (
    _valid_cached_boilerplate_entry,
    _valid_cached_security_entry,
    _valid_cached_smell_entry,
)

_DETECTOR_CACHE_VERSION = 4


_FUNCTION_CACHE_ATTR = "_shared_review_function_cache"


_FINGERPRINT_CHUNK_SIZE = 1 << 20


def _detector_cache(
    review_cache: object,
    detector: str,
    lang_name: str,
) -> dict[str, object] | None:
    """Return the mutable per-language detector cache payload.

    Payloads live at ``detectors[detector][lang_name]``: a pinned ``--state``
    file is allowed to serve scans for different languages, and an unsalted
    single slot let one language's run be read as — then overwritten by —
    another's. A node that still holds the old flat payload is discarded on
    first access rather than replayed.
    """
    if not isinstance(review_cache, dict):
        return None
    detectors = review_cache.get("detectors")
    if not isinstance(detectors, dict):
        detectors = {}
        review_cache["detectors"] = detectors
    slots = detectors.get(detector)
    if not isinstance(slots, dict):
        slots = {}
        detectors[detector] = slots
    elif any(not isinstance(value, dict) for value in slots.values()):
        slots.clear()
    payload = slots.get(lang_name)
    if not isinstance(payload, dict):
        payload = {}
        slots[lang_name] = payload
    return payload


def _dupes_cache(
    review_cache: object, lang_name: str
) -> dict[str, object] | None:
    return _detector_cache(review_cache, "dupes", lang_name)


def _boilerplate_cache(
    review_cache: object, lang_name: str
) -> dict[str, object] | None:
    return _detector_cache(review_cache, "boilerplate", lang_name)


def _security_cache(
    review_cache: object, lang_name: str
) -> dict[str, object] | None:
    return _detector_cache(review_cache, "security", lang_name)


def _smells_cache(
    review_cache: object, lang_name: str
) -> dict[str, object] | None:
    return _detector_cache(review_cache, "smells", lang_name)


def _load_cached_smell_entries(
    cache: dict[str, object],
    *,
    fingerprint: str,
) -> tuple[list[dict], int] | None:
    """Load cached Python smell entries when the fingerprint is unchanged."""
    if cache.get("version") != _DETECTOR_CACHE_VERSION:
        return None
    if cache.get("fingerprint") != fingerprint:
        return None
    entries = cache.get("entries")
    total_files = cache.get("total_files")
    if not isinstance(entries, list) or not isinstance(total_files, int):
        return None
    if isinstance(total_files, bool) or total_files < 0:
        return None
    if any(not _valid_cached_smell_entry(entry) for entry in entries):
        return None
    return list(entries), total_files


def _store_cached_smell_entries(
    cache: dict[str, object],
    *,
    fingerprint: str,
    entries: list[dict],
    total_files: int,
) -> None:
    """Persist Python smell entries for unchanged scans."""
    cache.clear()
    cache.update(
        {
            "version": _DETECTOR_CACHE_VERSION,
            "fingerprint": fingerprint,
            "entries": [entry for entry in entries if isinstance(entry, dict)],
            "total_files": max(0, int(total_files)),
        }
    )


def _resolve_review_functions(path: Path, lang: LangRuntimeContract):
    """Resolve language function extraction once per scan path."""
    cache = getattr(lang, _FUNCTION_CACHE_ATTR, None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(lang, _FUNCTION_CACHE_ATTR, cache)
    cache_key = str(path.resolve())
    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return cached
    extract_functions = lang.extract_functions
    if extract_functions is None:
        return []
    extracted = extract_functions(path)
    cache[cache_key] = extracted
    return extracted


def _resolve_detector_files(path: Path, lang: LangRuntimeContract) -> list[str]:
    """Resolve a detector file list for cache fingerprinting."""
    zone_map = getattr(lang, "zone_map", None)
    if zone_map is not None and hasattr(zone_map, "all_files"):
        zone_files = zone_map.all_files()
        if isinstance(zone_files, list):
            return zone_files
    file_finder = getattr(lang, "file_finder", None)
    if file_finder:
        return file_finder(path)
    return []


def _resolve_detector_file_path(scan_root: Path, filepath: str) -> Path:
    """Resolve a detector file path to a readable file.

    Detector file lists are project-relative discovery keys (``file_finder`` /
    ``zone_map.all_files()``), so composing one with the scan root duplicates
    the prefix whenever the scan root is a subdirectory: ``--path src`` turned
    ``src/a.py`` into ``src/src/a.py``, which never opens, so every file hashed
    as an error marker and the content fingerprint stopped tracking edits.
    ``resolve_scan_file`` is the established convention for this ambiguity —
    scan-root-first, project root as fallback — so a genuine ``src/src/a.py``
    still wins and a discovery key resolves where it actually lives.
    """
    return resolve_scan_file(filepath, scan_root=scan_root)


_SECURITY_EXTERNAL_TOOLS: dict[str, tuple[str, ...]] = {
    "python": ("bandit",),
    "cxx": ("clang-tidy", "cppcheck"),
}


_TOOL_KEY_CACHE_KEY = "_shared_review_detector_tool_key"


def _probe_tool_identity(tool: str, scan_root: Path | None = None) -> str:
    """Cheap identity for one external tool: distribution version, else the
    resolved executable path + its mtime, else a 'missing' marker."""
    try:
        version = importlib.metadata.version(tool)
    except importlib.metadata.PackageNotFoundError:
        version = None
    if version:
        return f"{tool}:{version}"
    resolved = resolve_tool_path(
        tool, scan_root if scan_root is not None else get_project_root()
    )
    if resolved:
        try:
            stat = Path(resolved).stat()
            return f"{tool}:{resolved}:{stat.st_mtime_ns}"
        except OSError:
            return f"{tool}:{resolved}:unstat"
    return f"{tool}:missing"


def _detector_tool_key(
    lang: object, tools: tuple[str, ...], scan_root: Path | None = None
) -> str:
    """Tool identity for one scan invocation, memoized on lang.runtime_cache.

    compute_tool_hash() (memoized per scan by tool_hash_memo_scope) identifies
    amussis's own detectors; each external tool contributes a version probe —
    one metadata lookup or PATH stat per tool, never per file.
    """
    runtime_cache = getattr(lang, "runtime_cache", None)
    cache_key = (_TOOL_KEY_CACHE_KEY, tools)
    if isinstance(runtime_cache, dict):
        cached = runtime_cache.get(cache_key)
        if isinstance(cached, str):
            return cached
    key = "|".join(
        [
            compute_tool_hash(),
            *[_probe_tool_identity(tool, scan_root) for tool in tools],
        ]
    )
    if isinstance(runtime_cache, dict):
        runtime_cache[cache_key] = key
    return key


def _bandit_skip_tests_override() -> list[str] | None:
    """Operator-scoped ``bandit_skip_tests`` as the Python detector reads it.

    Mirrors ``amussis.languages.python._security._load_bandit_skip_tests``:
    malformed values are ignored so the cache salt tracks the effective list.
    """
    from amussis.base.config import operator_scope_overrides

    raw = operator_scope_overrides().get("bandit_skip_tests")
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return raw
    return None


def _allow_jscpd_npx_override() -> bool:
    """Operator consent for the pinned npx jscpd fallback (literal ``True``)."""
    from amussis.base.config import operator_scope_overrides

    return operator_scope_overrides().get("allow_jscpd_npx") is True


def _security_tool_key(lang: object, scan_root: Path | None = None) -> str:
    """Security tool identity plus the operator config that changes findings."""
    external = _SECURITY_EXTERNAL_TOOLS.get(str(getattr(lang, "name", "")), ())
    tool_key = _detector_tool_key(lang, external, scan_root)
    skip_tests = _bandit_skip_tests_override()
    return f"{tool_key}:bandit_skip_tests={json.dumps(skip_tests, separators=(',', ':'))}"


def _boilerplate_tool_key(lang: object, scan_root: Path | None = None) -> str:
    """jscpd tool identity plus the operator config that changes results."""
    tool_key = _detector_tool_key(lang, ("jscpd",), scan_root)
    allow_npx = _allow_jscpd_npx_override()
    return f"{tool_key}:allow_jscpd_npx={int(allow_npx)}"


def _hash_file_into(hasher: Any, resolved: Path, buffer: bytearray) -> None:
    """Feed one file's bytes into the fingerprint hasher.

    An unreadable input hashes a marker naming the failure instead of being
    skipped: a file that cannot be read cannot be analysed either, so its cache
    entry must not match a run that did read it.
    """
    view = memoryview(buffer)
    try:
        with resolved.open("rb") as handle:
            while read := handle.readinto(buffer):
                hasher.update(view[:read])
    except OSError as error:
        hasher.update(f"!{type(error).__name__}:{error.errno}".encode("ascii", "ignore"))


def _file_fingerprint(
    *,
    scan_root: Path,
    files: list[str],
    zone_map=None,
    include_zone: bool = False,
    salt: str = "",
) -> str:
    """Build a stable file-signature hash from salt + path + content + zone.

    Content, not mtime+size: ``rsync -a``, container image layers and
    ``touch -r`` all preserve timestamps, so a timestamp key replays a stale
    detector result for a file whose bytes changed. Hashing costs one
    sequential read of the same bytes the detectors go on to parse, which is
    orders of magnitude cheaper than the analysis it gates.
    """
    hasher = hashlib.blake2b(digest_size=20)
    hasher.update(str(scan_root.resolve()).encode("utf-8", errors="replace"))
    hasher.update(b"\0")
    hasher.update(salt.encode("utf-8", errors="replace"))
    hasher.update(b"\0")
    buffer = bytearray(_FINGERPRINT_CHUNK_SIZE)
    for filepath in sorted({str(item) for item in files}):
        resolved = _resolve_detector_file_path(scan_root, filepath)
        normalized = filepath.replace("\\", "/")
        hasher.update(normalized.encode("utf-8", errors="replace"))
        hasher.update(b"\0")
        _hash_file_into(hasher, resolved, buffer)
        hasher.update(b"\0")
        if include_zone and zone_map is not None:
            zone = zone_map.get(filepath)
            zone_value = getattr(zone, "value", zone)
            hasher.update(str(zone_value or "").encode("utf-8", errors="replace"))
            hasher.update(b"\0")
    return hasher.hexdigest()


def _boilerplate_fingerprint(
    scan_root: Path, lang: object, files: list[str]
) -> str:
    """Fingerprint jscpd inputs plus the operator config that changes them."""
    salt = (
        f"boilerplate:{getattr(lang, 'name', '')}"
        f":{_boilerplate_tool_key(lang, scan_root)}"
    )
    return _file_fingerprint(scan_root=scan_root, files=files, salt=salt)


def _security_fingerprint(
    scan_root: Path, lang: object, files: list[str], zone_map=None
) -> str:
    """Fingerprint security inputs plus the operator config that changes them."""
    salt = (
        f"security:{getattr(lang, 'name', '')}"
        f":{_security_tool_key(lang, scan_root)}"
    )
    return _file_fingerprint(
        scan_root=scan_root,
        files=files,
        zone_map=zone_map,
        include_zone=True,
        salt=salt,
    )


def _load_cached_boilerplate_entries(
    cache: dict[str, object],
    *,
    fingerprint: str,
) -> list[dict] | None:
    """Load cached boilerplate entries when fingerprint is unchanged."""
    if cache.get("version") != _DETECTOR_CACHE_VERSION:
        return None
    if cache.get("fingerprint") != fingerprint:
        return None
    entries = cache.get("entries")
    if not isinstance(entries, list):
        return None
    if any(not _valid_cached_boilerplate_entry(entry) for entry in entries):
        return None
    return list(entries)


def _store_cached_boilerplate_entries(
    cache: dict[str, object],
    *,
    fingerprint: str,
    entries: list[dict],
) -> None:
    """Persist boilerplate detector entries for unchanged scans."""
    cache.clear()
    cache.update(
        {
            "version": _DETECTOR_CACHE_VERSION,
            "fingerprint": fingerprint,
            "entries": [entry for entry in entries if isinstance(entry, dict)],
        }
    )


def _coverage_from_record(payload: object) -> DetectorCoverageStatus | None:
    """Rebuild coverage dataclass from serialized cache payload."""
    if not isinstance(payload, dict):
        return None
    detector = str(payload.get("detector", "")).strip()
    status = str(payload.get("status", "")).strip()
    if not detector:
        return None
    status_value: Literal["full", "reduced"]
    if status == "full":
        status_value = "full"
    elif status == "reduced":
        status_value = "reduced"
    else:
        return None
    confidence_raw = payload.get("confidence", 1.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        confidence = 1.0
    return DetectorCoverageStatus(
        detector=detector,
        status=status_value,
        confidence=confidence,
        summary=str(payload.get("summary", "") or ""),
        impact=str(payload.get("impact", "") or ""),
        remediation=str(payload.get("remediation", "") or ""),
        tool=str(payload.get("tool", "") or ""),
        reason=str(payload.get("reason", "") or ""),
    )


def _security_result_is_complete(result: LangSecurityResult) -> bool:
    """Whether a language security result represents a finished analysis.

    A reduced-coverage result means a detector was skipped — missing tool,
    timeout, unparsable output. Caching it would replay the gap for as long as
    the input files are unchanged: the fingerprint tracks inputs only, so
    installing the missing tool could never take effect. Degraded results are
    recomputed on the next scan instead.
    """
    return result.coverage is None or result.coverage.status == "full"


def _load_cached_security_result(
    cache: dict[str, object],
    *,
    fingerprint: str,
) -> LangSecurityResult | None:
    """Load cached language-specific security result when unchanged.

    Only a completed (full-coverage) analysis is replayable: a cached degraded
    result, or a coverage record that cannot be decoded, is a cache miss so the
    detector runs again.
    """
    if cache.get("version") != _DETECTOR_CACHE_VERSION:
        return None
    if cache.get("fingerprint") != fingerprint:
        return None
    entries = cache.get("entries")
    files_scanned = cache.get("files_scanned")
    if not isinstance(entries, list) or not isinstance(files_scanned, int):
        return None
    if isinstance(files_scanned, bool) or files_scanned < 0:
        return None
    raw_coverage = cache.get("coverage")
    coverage = _coverage_from_record(raw_coverage) if raw_coverage is not None else None
    if raw_coverage is not None and coverage is None:
        return None
    if coverage is not None and coverage.status != "full":
        return None
    if any(not _valid_cached_security_entry(entry) for entry in entries):
        return None
    normalized_entries = cast(list[DetectorEntry], list(entries))
    return LangSecurityResult(
        entries=normalized_entries,
        files_scanned=max(0, files_scanned),
        coverage=coverage,
    )


def _store_cached_security_result(
    cache: dict[str, object],
    *,
    fingerprint: str,
    result: LangSecurityResult,
) -> None:
    """Persist language-specific security results for unchanged scans.

    A degraded result is dropped instead of stored, so the next scan retries
    the skipped detector and picks up a tool installed in the meantime.
    """
    cache.clear()
    if not _security_result_is_complete(result):
        return
    cache.update(
        {
            "version": _DETECTOR_CACHE_VERSION,
            "fingerprint": fingerprint,
            "entries": [entry for entry in result.entries if isinstance(entry, dict)],
            "files_scanned": max(0, int(result.files_scanned)),
            "coverage": (
                _coverage_to_dict(result.coverage) if result.coverage is not None else None
            ),
        }
    )
