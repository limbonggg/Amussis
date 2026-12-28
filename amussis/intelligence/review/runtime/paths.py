"""Shared runtime path resolution for review command flows.

All override hooks live here so tests patch a single module instead of
per-command boilerplate.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from amussis.base.discovery import backup_rotation
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, UsageError
from amussis.base.search import query as search_query

logger = logging.getLogger(__name__)

_UNSAFE_TOKEN_PARTS = ("/", "\\", "..")

_PACKET_GLOB = "review_packet_blind_*.json"
_LEGACY_PACKET_NAME = "review_packet_blind.json"
#: Shared byte ceiling for one retained review-packet read: the provenance
#: path hint, the content-addressed coverage join, and the sibling full
#: packet check all apply the same cap.
REVIEW_PACKET_MAX_BYTES = 16 * 1024 * 1024
#: A configured retention window beyond this would push ``now - timedelta``
#: past ``datetime.min``; treat it as unusable config and fall back to default.
MAX_HOLISTIC_MAX_AGE_DAYS = 36500

PROJECT_ROOT: Path | None = None
REVIEW_PACKET_DIR: Path | None = None
SUBAGENT_RUNS_DIR: Path | None = None
EXTERNAL_SESSION_ROOT: Path | None = None


def runtime_project_root(*, project_root_override: Path | None = None) -> Path:
    """Resolve project root with optional test override hook."""
    override = project_root_override if project_root_override is not None else PROJECT_ROOT
    if isinstance(override, Path):
        return override
    return get_project_root()


def review_packet_dir(
    *,
    project_root_override: Path | None = None,
    review_packet_dir_override: Path | None = None,
) -> Path:
    """Resolve `.amussis/review_packets` with optional override."""
    override = review_packet_dir_override if review_packet_dir_override is not None else REVIEW_PACKET_DIR
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "review_packets"


def review_packet_read_limit() -> int:
    """Return the byte ceiling for reading one retained review packet."""
    return min(backup_rotation.DOCUMENT_MAX_BYTES, REVIEW_PACKET_MAX_BYTES)


def _holistic_max_age_days(state_dir: Path) -> int:
    """The configured holistic-review staleness window (0 = never stale).

    ``state_dir`` is the ``.amussis`` directory (the packet directory's
    parent, itself resolved through the sandbox-aware ``review_packet_dir``),
    so this reads the project config without spelling the state directory
    literally. Going through the normal loader keeps the default and the
    operator-scope rules identical to every other consumer.
    """
    from amussis.base.config import ConfigView, load_config

    try:
        payload = load_config(state_dir / "config.json", read_only=True)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        logger.debug("Falling back to the default review packet age: %s", exc)
        payload = {}
    days = ConfigView.from_mapping(payload).holistic_max_age_days
    if days < 0 or days > MAX_HOLISTIC_MAX_AGE_DAYS:
        fallback = ConfigView.from_mapping({}).holistic_max_age_days
        logger.debug(
            "Holistic review packet age %s is out of range; using default %s",
            days,
            fallback,
        )
        return fallback
    return days


def _referenced_review_packets(packet_dir: Path) -> set[Path]:
    """Packets an import may still name: the legacy path and query.json's.

    Import identity is the packet's SHA-256, so any retained packet can in
    principle be named by a payload. The staleness window is the reference
    horizon (a review older than it is already marked stale); inside that
    horizon nothing is pruned. Beyond it, the packet the current query
    artifact still points at is kept regardless, because that is the one an
    in-flight import was handed.
    """
    protected = {packet_dir.parent / _LEGACY_PACKET_NAME}
    query_path = packet_dir.parent / "query.json"
    try:
        limit = min(
            backup_rotation.DOCUMENT_MAX_BYTES,
            search_query.QUERY_PAYLOAD_MAX_BYTES,
        )
        payload = json.loads(
            backup_rotation.read_document_text(query_path, max_bytes=limit)
        )
    except JSON_PARSE_EXCEPTIONS:
        return protected
    if not isinstance(payload, dict):
        return protected
    raw_path = payload.get("blind_packet_path")
    if isinstance(raw_path, str) and raw_path.strip():
        candidate = Path(raw_path.strip())
        if not candidate.is_absolute():
            candidate = packet_dir.parent.parent / candidate
        protected.add(candidate)
    return protected


def _resolve_protected_packets(
    protected: set[Path] | frozenset[Path],
) -> set[Path]:
    protected_paths: set[Path] = set()
    for path in protected:
        try:
            protected_paths.add(path.resolve())
        except (OSError, RuntimeError, ValueError):
            continue
    return protected_paths


def _packet_entries(packet_dir: Path) -> list[tuple[float, Path]] | None:
    try:
        candidates = list(packet_dir.glob(_PACKET_GLOB))
    except OSError as exc:
        logger.debug("Skipping review packet pruning for %s: %s", packet_dir, exc)
        return None
    entries: list[tuple[float, Path]] = []
    for packet in candidates:
        try:
            entries.append((packet.lstat().st_mtime, packet))
        except OSError as exc:
            logger.debug("Skipping unreadable review packet %s: %s", packet, exc)
    return entries


def _is_protected_or_unresolvable(
    packet: Path, protected_paths: set[Path]
) -> bool:
    try:
        return packet.resolve() in protected_paths
    except (OSError, RuntimeError, ValueError):
        return True


def _prune_stale_packets(
    ordered: list[tuple[float, Path]],
    *,
    cutoff_ts: float,
    protected_paths: set[Path],
) -> list[Path]:
    pruned: list[Path] = []
    for index, (mtime, packet) in enumerate(ordered):
        if index == 0:
            continue
        if _is_protected_or_unresolvable(packet, protected_paths):
            continue
        if mtime >= cutoff_ts:
            continue
        try:
            packet.unlink()
            packet.with_suffix(".hmac").unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("Could not prune stale review packet %s: %s", packet, exc)
            continue
        pruned.append(packet)
    return pruned


def prune_review_packets(
    packet_dir: Path,
    *,
    max_age_days: int,
    protected: set[Path] | frozenset[Path] = frozenset(),
    now: datetime | None = None,
) -> list[Path]:
    """Delete blind packets older than *max_age_days*; return what was pruned.

    ``max_age_days <= 0`` disables pruning (the config's "never stale"
    spelling). The newest packet and every protected path survive, so a
    prepared-but-not-yet-imported review is never removed out from under its
    importer; a packet and its ``.hmac`` sibling go together.
    """
    if max_age_days <= 0:
        return []
    cutoff = (now or datetime.now(UTC)) - timedelta(days=max_age_days)
    protected_paths = _resolve_protected_packets(protected)
    entries = _packet_entries(packet_dir)
    if entries is None:
        return []
    ordered = sorted(entries, key=lambda item: item[0], reverse=True)
    return _prune_stale_packets(
        ordered,
        cutoff_ts=cutoff.timestamp(),
        protected_paths=protected_paths,
    )


def validate_path_token(token: object, *, label: str) -> str:
    """Return ``token`` stripped, refusing anything that escapes its directory.

    Every run-scoped name a run generates ends up as a filename, so the
    check that guards an operator-supplied token has to guard generated
    stamps too: once a value reaches a path it is a path selector, whoever
    produced it.  ``label`` names the value in the caller's voice so the
    error stays attributable.
    """
    text = token.strip() if isinstance(token, str) else ""
    if not text:
        raise UsageError(f"{label} is required.")
    if any(part in text for part in _UNSAFE_TOKEN_PARTS):
        raise UsageError(f"invalid {label} value.")
    return text


def blind_packet_path(
    *,
    stamp: str,
    project_root_override: Path | None = None,
) -> Path:
    """Resolve THIS run's blind packet under `.amussis/review_packets`.

    ``stamp`` is required and must identify exactly one run.  One shared
    filename was the clobber: two concurrent ``review --prepare`` runs wrote
    the same file, the second overwrote the first, and the first reviewer's
    honest submission then failed provenance as a hash mismatch.  Nobody is
    meant to guess the name — take the path from the printed
    ``Blind packet: <path>`` line.  Never send a reviewer to query.json for
    it: that artifact carries the score anchors the blind packet strips.
    """
    token = validate_path_token(stamp, label="blind packet stamp")
    packet_dir = review_packet_dir(project_root_override=project_root_override)
    # Prepare is the only writer of blind packets, so this prepare-only
    # resolver is where retention is enforced: pruning here cannot race an
    # import that is reading the directory (imports never call it), and the
    # packet this run is about to write does not exist yet.
    prune_review_packets(
        packet_dir,
        max_age_days=_holistic_max_age_days(packet_dir.parent),
        protected=_referenced_review_packets(packet_dir),
    )
    return packet_dir / f"review_packet_blind_{token}.json"


def legacy_blind_packet_path(
    *,
    project_root_override: Path | None = None,
) -> Path:
    """Return the unstamped blind packet path, for legacy provenance reads.

    The state directory is taken as the *parent of the review packet
    directory*, not from ``get_state_dir()``: the sibling branch in
    ``importing/policy.py`` resolves an explicit relative ``packet_path``
    against ``runtime_project_root()``, and both branches of one provenance
    decision have to honour the same override chain or a caller that pins
    ``PROJECT_ROOT`` would trust one root and look for the legacy file in
    another.  Going through ``review_packet_dir`` also keeps this read inside
    the test state sandbox — that resolver is a registered
    ``STATE_PATH_RESOLVERS`` entry — without spelling a ``.amussis``
    literal here.
    """
    return (
        review_packet_dir(project_root_override=project_root_override).parent
        / _LEGACY_PACKET_NAME
    )


def subagent_runs_dir(
    *,
    project_root_override: Path | None = None,
    subagent_runs_dir_override: Path | None = None,
) -> Path:
    """Resolve subagent run artifact directory with optional override."""
    override = subagent_runs_dir_override if subagent_runs_dir_override is not None else SUBAGENT_RUNS_DIR
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "subagents" / "runs"


def external_session_root(
    *,
    project_root_override: Path | None = None,
    external_session_root_override: Path | None = None,
) -> Path:
    """Resolve external review session root with optional override."""
    override = external_session_root_override if external_session_root_override is not None else EXTERNAL_SESSION_ROOT
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "external_review_sessions"


__all__ = [
    "blind_packet_path",
    "external_session_root",
    "legacy_blind_packet_path",
    "REVIEW_PACKET_MAX_BYTES",
    "prune_review_packets",
    "review_packet_dir",
    "review_packet_read_limit",
    "runtime_project_root",
    "subagent_runs_dir",
    "validate_path_token",
]
