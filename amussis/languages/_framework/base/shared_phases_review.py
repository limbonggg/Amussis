"""Review-oriented shared detector phases (dupes, security, coverage, etc.)."""

from __future__ import annotations

import concurrent.futures
import contextvars
import hashlib
import importlib.metadata
import logging
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project, resolve_scan_file
from amussis.base.output.terminal import log
from amussis.base.tooling import compute_tool_hash
from amussis.engine._state.filtering import make_issue
from amussis.engine.detectors.dupes import detect_duplicates
from amussis.engine.detectors.jscpd_adapter import detect_with_jscpd
from amussis.engine.detectors.security.detector import (
    detect_security_issues as _detect_security_issues_default,
)
from amussis.engine.detectors.test_coverage.degradation import (
    HookDegradationTracker,
    hook_degradation_tracker,
)
from amussis.engine.detectors.test_coverage.detector import detect_test_coverage
from amussis.engine.contracts.zones import EXCLUDED_ZONES, filter_entries
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorEntry,
    LangRuntimeContract,
    LangSecurityResult,
    SignatureExtractionUnavailable,
)
from amussis.languages._framework.issue_factories import make_dupe_issues
from amussis.state_io import Issue

from .shared_phases_helpers import (
    _coverage_to_dict,
    _entries_to_issues,
    _filter_boilerplate_entries_by_zone,
    _find_external_test_files,
    _log_phase_summary,
    _record_detector_coverage,
)

logger = logging.getLogger(__name__)

# Compatibility export for language phase modules that still import the raw
# security detector symbol from this module.
detect_security_issues = _detect_security_issues_default

# v4: a jscpd run that produced no report is no longer stored as "zero
# duplicates" — it returns ``None`` (unmeasured). Bumping the version discards
# the empty entry lists v3 cached on that path, which would otherwise replay
# "clean" for an unchanged tree forever.
# v3: the fingerprint salts in tool identity (compute_tool_hash + external tool
# versions) and hashes file content — v2 used mtime+size, which replayed stale
# results after an mtime-preserving edit — and reduced-coverage security
# results are no longer cached.
_DETECTOR_CACHE_VERSION = 4
_PREFETCH_ATTR = "_shared_review_prefetch_futures"
_FUNCTION_CACHE_ATTR = "_shared_review_function_cache"
_PREFETCH_BOILERPLATE_KEY = "boilerplate"
_PREFETCH_SECURITY_KEY = "security_lang"
# Returned by ``_consume_prefetch_result`` when there was nothing to consume (no
# future was submitted, or the future raised). It is deliberately distinct from
# a future that *resolved* to ``None``: the boilerplate detector uses ``None``
# to mean "nothing measured", so collapsing the two made the phase re-run a
# 120s external tool whose answer it had already received.
_NO_PREFETCH = object()
# Per-scan detector inputs the prewarm already derived (discovered file list +
# content fingerprint). The phase runners consume the stash instead of
# re-walking ``file_finder``/``zone_map`` and re-hashing every file — one
# content read per detector per scan instead of two. Keyed by detector.
_PREFETCH_INPUTS_ATTR = "_shared_review_detector_inputs"
_PREFETCH_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2)
# One reusable read buffer per fingerprint pass; sized so a typical source tree
# hashes in one read per file without a per-file allocation.
_FINGERPRINT_CHUNK_SIZE = 1 << 20


def _submit_with_context(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> concurrent.futures.Future[Any]:
    """Submit work to the prefetch executor with the caller's ContextVars."""
    ctx = contextvars.copy_context()
    return _PREFETCH_EXECUTOR.submit(ctx.run, fn, *args, **kwargs)


# The pre-salt layout stored one flat payload directly at
# ``detectors[detector]`` (version/threshold/fingerprint/functions/...).
# The salted layout only ever maps a language name to a mapping, so any
# non-mapping value marks the node as legacy-or-corrupt and the whole node is
# dropped: the unsalted payload cannot be attributed to a language, and a
# partial wipe would leave dict-valued stragglers (``functions``, ``coverage``)
# behind as inert fake slots forever.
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


def _get_prefetch_futures(
    lang: object,
    *,
    create: bool,
) -> dict[str, concurrent.futures.Future[Any]]:
    """Read/write in-memory review prefetch futures attached to LangRun."""
    payload = getattr(lang, _PREFETCH_ATTR, None)
    if isinstance(payload, dict):
        # Filter to only valid str->Future entries; rebuild only when needed.
        bad_keys = [
            k for k, v in payload.items()
            if not isinstance(k, str) or not isinstance(v, concurrent.futures.Future)
        ]
        if bad_keys:
            for k in bad_keys:
                payload.pop(k, None)
        return payload
    if not create:
        return {}
    initialized: dict[str, concurrent.futures.Future[Any]] = {}
    setattr(lang, _PREFETCH_ATTR, initialized)
    return initialized


def _pop_prefetch_future(
    lang: object,
    key: str,
) -> concurrent.futures.Future[Any] | None:
    """Detach and return one prefetch future."""
    futures = _get_prefetch_futures(lang, create=False)
    future = futures.pop(key, None)
    if not futures:
        try:
            delattr(lang, _PREFETCH_ATTR)
        except AttributeError:
            pass
    if isinstance(future, concurrent.futures.Future):
        return future
    return None


def _stash_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
    files: list[str],
    fingerprint: str,
) -> None:
    """Remember the prewarm-derived inputs for one detector's phase."""
    stash = getattr(lang, _PREFETCH_INPUTS_ATTR, None)
    if not isinstance(stash, dict):
        stash = {}
        setattr(lang, _PREFETCH_INPUTS_ATTR, stash)
    # Copy: the prefetch future holds the same list object, and a plugin-facing
    # ``detect_lang_security_detailed`` may mutate it while the phase iterates.
    stash[detector] = (
        str(Path(scan_root).resolve()),
        zone_map,
        list(files),
        fingerprint,
    )


def _consume_detector_inputs(
    lang: object,
    *,
    detector: str,
    scan_root: Path,
    zone_map: object,
) -> tuple[list[str], str] | None:
    """Pop the prewarm-derived (files, fingerprint) when the context matches.

    The stash is only valid for the same scan root and zone-map object the
    prewarm fingerprinted; any other call shape recomputes, so a phase invoked
    without a matching prewarm behaves exactly as before.
    """
    stash = getattr(lang, _PREFETCH_INPUTS_ATTR, None)
    if not isinstance(stash, dict):
        return None
    entry = stash.pop(detector, None)
    if not stash:
        try:
            delattr(lang, _PREFETCH_INPUTS_ATTR)
        except AttributeError:
            pass
    if (
        isinstance(entry, tuple)
        and len(entry) == 4
        and entry[0] == str(Path(scan_root).resolve())
        and entry[1] is zone_map
        and isinstance(entry[2], list)
        and isinstance(entry[3], str)
    ):
        return entry[2], entry[3]
    return None


def _consume_prefetch_result(
    lang: object,
    key: str,
) -> object:
    """Return the completed prefetch result, swallowing async failures.

    ``_NO_PREFETCH`` means the phase must run the detector itself. A future that
    resolved to ``None`` is returned as ``None`` — the detector *did* run and
    its "nothing measured" answer is authoritative, so re-running it would
    double an expensive external invocation for no new information.
    """
    future = _pop_prefetch_future(lang, key)
    if future is None:
        return _NO_PREFETCH
    try:
        return future.result()
    except Exception:
        logger.debug("prefetch %s failed, falling back to synchronous run", key, exc_info=True)
        return _NO_PREFETCH


def _has_phase(
    phases: list[object],
    *,
    labels: set[str],
    run_names: set[str],
) -> bool:
    for phase in phases:
        label = str(getattr(phase, "label", "")).strip().lower()
        run = getattr(phase, "run", None)
        run_name = str(getattr(run, "__name__", "")).strip().lower()
        run_func = getattr(run, "func", None)
        run_func_name = str(getattr(run_func, "__name__", "")).strip().lower()
        if label in labels or run_name in run_names or run_func_name in run_names:
            return True
    return False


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
    extracted = lang.extract_functions(path)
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


# External executables that back a language's security phase. Their versions
# are folded into the cache key so an upgrade on unchanged inputs does not
# replay the previous run's findings. Languages absent here run in-process
# detectors, whose identity compute_tool_hash() already captures.
_SECURITY_EXTERNAL_TOOLS: dict[str, tuple[str, ...]] = {
    # Python runs `sys.executable -m bandit`; the distribution version probe
    # also covers venv-local installs that never place a script on PATH.
    "python": ("bandit",),
    "cxx": ("clang-tidy", "cppcheck"),
}

_TOOL_KEY_CACHE_KEY = "_shared_review_detector_tool_key"


def _probe_tool_identity(tool: str) -> str:
    """Cheap identity for one external tool: distribution version, else the
    resolved executable path + its mtime, else a 'missing' marker."""
    try:
        version = importlib.metadata.version(tool)
    except importlib.metadata.PackageNotFoundError:
        version = None
    if version:
        return f"{tool}:{version}"
    resolved = shutil.which(tool)
    if resolved:
        try:
            stat = Path(resolved).stat()
            return f"{tool}:{resolved}:{stat.st_mtime_ns}"
        except OSError:
            return f"{tool}:{resolved}:unstat"
    return f"{tool}:missing"


def _detector_tool_key(lang: object, tools: tuple[str, ...]) -> str:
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
        [compute_tool_hash(), *[_probe_tool_identity(tool) for tool in tools]]
    )
    if isinstance(runtime_cache, dict):
        runtime_cache[cache_key] = key
    return key


def _security_tool_key(lang: object) -> str:
    external = _SECURITY_EXTERNAL_TOOLS.get(str(getattr(lang, "name", "")), ())
    return _detector_tool_key(lang, external)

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
    return [entry for entry in entries if isinstance(entry, dict)]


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
    if not detector or status not in {"full", "reduced"}:
        return None
    confidence_raw = payload.get("confidence", 1.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        confidence = 1.0
    return DetectorCoverageStatus(
        detector=detector,
        status=status,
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
    raw_coverage = cache.get("coverage")
    coverage = _coverage_from_record(raw_coverage) if raw_coverage is not None else None
    if raw_coverage is not None and coverage is None:
        # A coverage record we cannot decode cannot prove the analysis finished.
        return None
    if coverage is not None and coverage.status != "full":
        return None
    normalized_entries = [entry for entry in entries if isinstance(entry, dict)]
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


def prewarm_review_phase_detectors(
    path: Path,
    lang: LangRuntimeContract,
    phases: list[object],
) -> None:
    """Start expensive shared review detectors in background for overlap."""
    futures = _get_prefetch_futures(lang, create=True)

    if _has_phase(
        phases,
        labels={"boilerplate duplication"},
        run_names={"phase_boilerplate_duplication"},
    ):
        boilerplate_cache = _boilerplate_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        )
        detector_files = _resolve_detector_files(path, lang)
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=detector_files,
            salt=f"boilerplate:{getattr(lang, 'name', '')}:{_detector_tool_key(lang, ('jscpd',))}",
        )
        cached_entries = (
            _load_cached_boilerplate_entries(boilerplate_cache, fingerprint=fingerprint)
            if isinstance(boilerplate_cache, dict)
            else None
        )
        if cached_entries is None and _PREFETCH_BOILERPLATE_KEY not in futures:
            futures[_PREFETCH_BOILERPLATE_KEY] = _submit_with_context(
                detect_with_jscpd,
                path,
            )
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_BOILERPLATE_KEY,
            scan_root=path,
            zone_map=None,
            files=detector_files,
            fingerprint=fingerprint,
        )

    if _has_phase(
        phases,
        labels={"security"},
        run_names={"phase_security"},
    ):
        file_finder = getattr(lang, "file_finder", None)
        files = file_finder(path) if file_finder else []
        zone_map = getattr(lang, "zone_map", None)
        security_cache = _security_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        )
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=files,
            zone_map=zone_map,
            include_zone=True,
            salt=f"security:{getattr(lang, 'name', '')}:{_security_tool_key(lang)}",
        )
        cached_result = (
            _load_cached_security_result(security_cache, fingerprint=fingerprint)
            if isinstance(security_cache, dict)
            else None
        )
        if cached_result is None and _PREFETCH_SECURITY_KEY not in futures:
            futures[_PREFETCH_SECURITY_KEY] = _submit_with_context(
                lang.detect_lang_security_detailed,
                files,
                zone_map,
            )
        _stash_detector_inputs(
            lang,
            detector=_PREFETCH_SECURITY_KEY,
            scan_root=path,
            zone_map=zone_map,
            files=files,
            fingerprint=fingerprint,
        )


def clear_review_phase_prefetch(lang: object) -> None:
    """Drop in-memory prefetch futures and function caches after scan run."""
    futures = _get_prefetch_futures(lang, create=False)
    for future in futures.values():
        if isinstance(future, concurrent.futures.Future) and not future.done():
            future.cancel()
    if hasattr(lang, _PREFETCH_ATTR):
        try:
            delattr(lang, _PREFETCH_ATTR)
        except AttributeError:
            pass
    if hasattr(lang, _FUNCTION_CACHE_ATTR):
        try:
            delattr(lang, _FUNCTION_CACHE_ATTR)
        except AttributeError:
            pass
    try:
        delattr(lang, _PREFETCH_INPUTS_ATTR)
    except AttributeError:
        pass


def phase_dupes(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase runner: detect duplicate functions via lang.extract_functions."""
    functions = _resolve_review_functions(path, lang)

    if lang.zone_map is not None:
        before = len(functions)
        functions = [
            function
            for function in functions
            if lang.zone_map.get(getattr(function, "file", "")) not in EXCLUDED_ZONES
        ]
        excluded = before - len(functions)
        if excluded:
            log(f"         zones: {excluded} functions excluded (non-production)")

    entries, total_functions = detect_duplicates(
        functions,
        cache=_dupes_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        ),
    )
    issues = make_dupe_issues(entries, log)
    return issues, {"dupes": total_functions}


def phase_boilerplate_duplication(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase runner: detect repeated boilerplate code via jscpd."""
    cache = _boilerplate_cache(
        getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
    )
    stashed = _consume_detector_inputs(
        lang,
        detector=_PREFETCH_BOILERPLATE_KEY,
        scan_root=path,
        zone_map=None,
    )
    if stashed is not None:
        detector_files, fingerprint = stashed
    else:
        detector_files = _resolve_detector_files(path, lang)
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=detector_files,
            salt=f"boilerplate:{getattr(lang, 'name', '')}:{_detector_tool_key(lang, ('jscpd',))}",
        )
    entries = (
        _load_cached_boilerplate_entries(cache, fingerprint=fingerprint)
        if isinstance(cache, dict)
        else None
    )
    if entries is None:
        prefetched = _consume_prefetch_result(lang, _PREFETCH_BOILERPLATE_KEY)
        if prefetched is _NO_PREFETCH:
            entries = detect_with_jscpd(path)
        else:
            # A consumed prefetch is the answer, including ``None`` ("jscpd
            # produced no report"). Re-running the external tool here would
            # double a 120s invocation and re-print its warning.
            entries = prefetched if isinstance(prefetched, list) else None
        if isinstance(cache, dict) and entries is not None:
            _store_cached_boilerplate_entries(
                cache,
                fingerprint=fingerprint,
                entries=entries,
            )
    if entries is None:
        # ``None`` is the adapter's "nothing measured" answer (no command,
        # non-zero exit, timeout, missing/unparsable report). Publishing a
        # reduced record here keeps the phase's own output from being
        # recomputed as ``full / 1.0`` by persistence; it does not claim a
        # specific cause. A completed empty report is a list and stays clean.
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="boilerplate_duplication",
                status="reduced",
                confidence=0.0,
                summary=(
                    "Boilerplate duplication was not measured: jscpd produced "
                    "no usable report."
                ),
                impact=(
                    "Repeated code blocks in this language are unreported, so "
                    "duplication evidence and the duplication score may be "
                    "incomplete."
                ),
                remediation=(
                    "Verify that jscpd can run on this path and emit its JSON "
                    "report, then rerun the scan."
                ),
                tool="jscpd",
                reason="jscpd_unavailable",
            ),
        )
        return [], {}
    entries = _filter_boilerplate_entries_by_zone(
        entries, lang.zone_map, scan_root=path
    )
    minimum_lines = max(1, int(getattr(lang, "boilerplate_min_lines", 4)))
    entries = [
        entry
        for entry in entries
        if int(entry.get("window_size", 0)) >= minimum_lines
    ]

    issues: list[Issue] = []
    for entry in entries:
        locations = entry["locations"]
        first = locations[0]
        # jscpd reports locations relative to the scan root it was handed, so
        # compose them with ``path`` before normalizing against the project
        # root. ``rel()`` would anchor them at the process CWD instead and
        # print "../elsewhere/app/x.py" for a scan started outside the project.
        loc_preview = ", ".join(
            f"{rel_to_project(Path(path) / item['file'])}:{item['line']}"
            for item in locations[:4]
        )
        if len(locations) > 4:
            loc_preview += f", +{len(locations) - 4} more"
        issues.append(
            make_issue(
                "boilerplate_duplication",
                rel_to_project(Path(path) / first["file"]),
                entry["id"],
                tier=3,
                confidence="medium",
                summary=(
                    f"Boilerplate block repeated across {entry['distinct_files']} files "
                    f"(window {entry['window_size']} lines): {loc_preview}"
                ),
                detail={
                    "distinct_files": entry["distinct_files"],
                    "window_size": entry["window_size"],
                    "locations": locations,
                    "sample": entry["sample"],
                },
            )
        )

    if issues:
        log(f"         boilerplate duplication: {len(issues)} clusters")
    distinct_files = len({loc["file"] for entry in entries for loc in entry["locations"]})
    return issues, {"boilerplate_duplication": distinct_files}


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

def phase_security(
    path: Path,
    lang: LangRuntimeContract,
    *,
    detect_security_issues: Callable[..., tuple[list[DetectorEntry], int]] = (
        _detect_security_issues_default
    ),
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect security issues (cross-language + lang-specific)."""
    zone_map = lang.zone_map
    # The prewarm already walked ``file_finder`` and hashed every file for the
    # cache-key fingerprint; reuse that pass instead of re-hashing the whole
    # tree a second time inside the phase.
    stashed = _consume_detector_inputs(
        lang,
        detector=_PREFETCH_SECURITY_KEY,
        scan_root=path,
        zone_map=zone_map,
    )
    if stashed is not None:
        files, security_fingerprint = stashed
    else:
        files = lang.file_finder(path) if lang.file_finder else []
        security_fingerprint = _file_fingerprint(
            scan_root=path,
            files=files,
            zone_map=zone_map,
            include_zone=True,
            salt=f"security:{getattr(lang, 'name', '')}:{_security_tool_key(lang)}",
        )
    entries, cross_lang_scanned = detect_security_issues(
        files,
        zone_map,
        lang.name,
        scan_root=path,
    )
    # Read the skip count before ``max()`` below can collapse the counting
    # result into a plain int: a lang detector that scanned more files would
    # otherwise hide the files the cross-language detector could not open.
    skipped_files = _unreadable_file_count(cross_lang_scanned)
    lang_scanned = 0

    security_cache = _security_cache(
        getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
    )
    lang_result = (
        _load_cached_security_result(
            security_cache,
            fingerprint=security_fingerprint,
        )
        if isinstance(security_cache, dict)
        else None
    )
    if lang_result is None:
        prefetched = _consume_prefetch_result(lang, _PREFETCH_SECURITY_KEY)
        # ``_NO_PREFETCH`` (nothing submitted, or the future raised) and any
        # non-result payload both fall through to the synchronous detector; a
        # language detector always returns a result, so there is no legitimate
        # "ran and measured nothing" value to confuse this with.
        lang_result = prefetched if isinstance(prefetched, LangSecurityResult) else None
        if lang_result is None:
            lang_result = lang.detect_lang_security_detailed(files, zone_map)
        if isinstance(security_cache, dict):
            _store_cached_security_result(
                security_cache,
                fingerprint=security_fingerprint,
                result=lang_result,
            )
    lang_entries = lang_result.entries
    lang_scanned = max(0, int(lang_result.files_scanned))
    _record_detector_coverage(lang, lang_result.coverage)
    entries.extend(lang_entries)

    entries = filter_entries(zone_map, entries, "security")
    potential = max(cross_lang_scanned, lang_scanned)

    results = _entries_to_issues(
        "security",
        entries,
        include_zone=True,
        zone_map=zone_map,
    )
    if skipped_files:
        # Never print the "clean (N files scanned)" line: the files that could
        # not be opened were not verified, so there is no clean result to
        # report. One honest line replaces it.
        if results:
            log(
                f"         security: {len(results)} issues "
                f"({potential} files scanned, {skipped_files} unreadable — "
                "coverage reduced)"
            )
        else:
            log(
                f"         security: {skipped_files} unreadable file(s) not "
                f"scanned — no findings in {potential} files scanned "
                "(coverage reduced)"
            )
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=round(potential / (potential + skipped_files), 2),
                summary=(
                    "Security coverage is partial: "
                    f"{skipped_files} unreadable file(s) were not scanned."
                ),
                impact="Hardcoded secrets in unreadable files are not reported.",
                remediation=(
                    "Fix the file permissions or remove the unreadable path, then rescan."
                ),
                reason="unreadable_files",
            ),
        )
    else:
        _log_phase_summary("security", results, potential, "files scanned")

    # The full fallback goes through the canonical recorder (the only runtime
    # writer), but only when no security record exists: merging it into a
    # reduced record (unreadable files, a missing-bandit prerequisite, TS SQL
    # security) would keep the reduced status but append a contradictory
    # "complete" summary.
    coverage_map = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage_map, dict) or "security" not in coverage_map:
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="security",
                status="full",
                confidence=1.0,
                summary="Security coverage complete for enabled detectors.",
            ),
        )

    return results, {"security": potential}


def _record_test_coverage_degradation(
    lang: LangRuntimeContract,
    degradation: HookDegradationTracker,
) -> None:
    """Report test-coverage hook degradation through the scan-coverage channel.

    A missing or failing language hook does not make the detector quiet, it makes
    it generic: ``has_testable_logic`` falls back to "everything is testable", so
    the untested count inflates and the score drops with no visible cause. Both
    failure modes are reported once per phase through ``_record_detector_coverage``
    so they reach the existing "Score Integrity" / coverage-warning surfaces.

    A language that simply has no hook is ``absent``, not degraded, and reports
    nothing — that is the intended behaviour for 23 of the 33 languages.
    """
    for lang_name, error in degradation.load_failures.items():
        lookups = degradation.load_failure_counts.get(lang_name, 0)
        lookup_text = f"{lookups} lookup{'s' if lookups != 1 else ''}"
        detail = f" ({error})" if error else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.5,
                summary=(
                    f"Language hook '{lang_name}' failed to load after {lookup_text}"
                    f"{detail}; generic heuristics treated every production file as "
                    "testable."
                ),
                impact=(
                    "Untested-file counts are inflated and the coverage score is "
                    "lower than the codebase justifies."
                ),
                remediation=(
                    f"Fix the '{lang_name}' language module import error and rerun the scan."
                ),
                tool="",
                reason="hook_load_failed",
            ),
        )

    for hook_name, count in degradation.execution_failure_counts.items():
        files = degradation.execution_failures.get(hook_name, [])
        file_text = f" (first: {', '.join(files)})" if files else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.6,
                summary=(
                    f"'{hook_name}' hook raised on {count} file"
                    f"{'s' if count != 1 else ''}{file_text}; the generic fallback "
                    "was used instead."
                ),
                impact=(
                    "Affected files were classified without the language-aware hook."
                ),
                remediation=(
                    f"Fix the '{hook_name}' hook in the language module and rerun the scan."
                ),
                tool="",
                reason="hook_execution_failed",
            ),
        )


def phase_test_coverage(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect test coverage gaps."""
    lang.external_test_file_count = 0
    zone_map = lang.zone_map
    if zone_map is None:
        return [], {}

    graph = lang.dep_graph or lang.build_dep_graph(path)
    extra = _find_external_test_files(path, lang)
    with hook_degradation_tracker() as degradation:
        entries, potential = detect_test_coverage(
            graph,
            zone_map,
            lang.name,
            extra_test_files=extra or None,
            complexity_map=lang.complexity_map or None,
        )
    _record_test_coverage_degradation(lang, degradation)
    entries = filter_entries(zone_map, entries, "test_coverage")

    results = _entries_to_issues("test_coverage", entries, default_name="")
    scan_root = path.resolve()
    external_test_file_count = sum(
        not Path(test_file).resolve().is_relative_to(scan_root)
        for test_file in extra
    )
    lang.external_test_file_count = external_test_file_count
    note = ""
    if external_test_file_count:
        noun = "file" if external_test_file_count == 1 else "files"
        note = (
            f"{external_test_file_count} external test {noun} "
            "outside the scan path considered"
        )
    # ``potential`` is the LOC-weighted scoring denominator, not a file count.
    # Label it accordingly so large projects do not appear to contain thousands
    # more production files than discovery actually found.
    _log_phase_summary(
        "test coverage",
        results,
        potential,
        "weighted coverage units",
        note=note,
    )

    return results, {"test_coverage": potential}


def phase_private_imports(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect cross-module private imports."""
    zone_map = lang.zone_map
    graph = lang.dep_graph or lang.build_dep_graph(path)

    entries, potential = lang.detect_private_imports(graph, zone_map)
    entries = filter_entries(zone_map, entries, "private_imports")

    results = _entries_to_issues("private_imports", entries)
    _log_phase_summary("private imports", results, potential, "files scanned")

    return results, {"private_imports": potential}


def phase_subjective_review(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect subjective dimensions needing review.

    Creates one issue per unassessed/stale subjective dimension instead of
    per-file coverage markers.  The per-file review cache is still used by
    ``review --prepare`` to know which files to queue, but does not generate
    individual issues.
    """
    from amussis.base.subjective_dimensions_metadata import (
        default_dimension_keys_for_lang,
        dimension_display_name,
    )

    assessments = lang.subjective_assessments if isinstance(lang.subjective_assessments, dict) else {}
    default_dims = default_dimension_keys_for_lang(lang.name)
    potential = len(default_dims)

    results: list[Issue] = []
    for dim_key in default_dims:
        assessment = assessments.get(dim_key)
        if isinstance(assessment, dict):
            is_placeholder = (
                assessment.get("placeholder") is True
                or assessment.get("source") == "scan_reset_subjective"
                or assessment.get("reset_by") == "scan_reset_subjective"
            )
            if not is_placeholder:
                continue  # assessed and not stale — skip
            reason = "stale"
            summary = (
                f"{dimension_display_name(dim_key, lang_name=lang.name)} — "
                "assessment reset by scan, re-review recommended"
            )
        else:
            reason = "unassessed"
            summary = (
                f"{dimension_display_name(dim_key, lang_name=lang.name)} — "
                "no assessment on record, run `amussis review --prepare`"
            )

        results.append(
            make_issue(
                "subjective_review",
                ".",
                dim_key,
                tier=4,
                confidence="low",
                summary=summary,
                detail={"reason": reason, "dimension": dim_key},
            )
        )

    _log_phase_summary("subjective review", results, potential, "dimensions")

    return results, {"subjective_review": potential}


def phase_signature(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Detect declaration variance without changing other function consumers."""
    from amussis.engine.detectors.signature import detect_signature_variance

    signature_extractor = getattr(lang, "extract_signature_functions", None)
    if signature_extractor is None:
        functions = _resolve_review_functions(path, lang)
    else:
        try:
            functions = signature_extractor(path)
        except SignatureExtractionUnavailable as error:
            _record_detector_coverage(
                lang,
                DetectorCoverageStatus(
                    detector="signature",
                    status="reduced",
                    confidence=0.0,
                    summary="Signature declarations could not be extracted safely.",
                    impact="No signature conclusions were inferred from fallback function bodies.",
                    remediation="Install the language parser and rerun the scan.",
                    reason=str(error),
                ),
            )
            log(f"         signature analysis unavailable: {error}")
            return [], {}

    issues: list[Issue] = []
    potentials: dict[str, int] = {}

    if not functions:
        return issues, potentials

    entries, _total = detect_signature_variance(functions, min_occurrences=3)
    for entry in entries:
        issues.append(
            make_issue(
                "signature",
                entry["files"][0],
                f"signature_variance::{entry['name']}",
                tier=3,
                confidence="medium",
                summary=(
                    f"'{entry['name']}' has {entry['signature_count']} different signatures "
                    f"across {entry['file_count']} files"
                ),
            )
        )
    if entries:
        potentials["signature"] = len(entries)
        log(f"         signature variance: {len(entries)}")

    return issues, potentials


__all__ = [
    "clear_review_phase_prefetch",
    "phase_boilerplate_duplication",
    "phase_dupes",
    "phase_private_imports",
    "prewarm_review_phase_detectors",
    "phase_security",
    "phase_signature",
    "phase_subjective_review",
    "phase_test_coverage",
]
