"""App-side packet snapshot persistence over the intelligence packet core.

``write_review_packet_snapshot`` persists the blind packet for reviewers;
``run_identity`` mints the run stamp. Packet construction lives in the
intelligence layer; this app shell keeps only the write.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError
from amussis.intelligence.review.blind_packet import build_blind_packet
from amussis.intelligence.review.runtime.paths import (
    blind_packet_path,
    review_packet_dir,
    review_packet_read_limit,
    runtime_project_root,
)


def run_stamp() -> str:
    """Stable UTC run stamp for artifact paths.

    Second-resolution, so two runs started inside one second share it.  Use
    :func:`run_identity` for anything whose filename a later run would
    overwrite — a blind packet's hash is its reviewer's only proof of
    provenance, and a shared filename destroys it.
    """
    return datetime.now(UTC).strftime("%Y%m%d_%H%M%S")


def run_identity() -> str:
    """Return a per-run identity: :func:`run_stamp` plus four random bytes.

    ``20261123_141501_9f3ac201`` — readable ordering from the stamp, uniqueness
    from the token, and still a single safe filename component (see
    ``runtime_paths.validate_path_token``, which rejects ``/``, ``\\`` and
    ``..``).
    """
    return f"{run_stamp()}_{secrets.token_hex(4)}"


def write_packet_snapshot(
    packet: dict[str, Any],
    *,
    stamp: str,
    review_packet_dir: Path,
    blind_path: Path,
    safe_write_text_fn=safe_write_text,
) -> Path:
    """Persist the blind packet snapshot and return its path.

    The full packet carries ``narrative`` and ``score_snapshot`` —
    the anchors the blind copy strips. It used to be written into
    ``review_packet_dir`` beside the blind packet under the same stamp, so a
    reviewer subagent could glob ``holistic_packet_*.json`` and read the
    anchors. No code reads that file: ``review --prepare`` republishes the
    in-memory packet as ``query.json`` (``write_query``), never the on-disk
    full packet, and its provenance check reads the blind bytes only. The
    full file is therefore no longer written at all; the reviewer-visible
    dir receives only the blind packet.
    """
    review_packet_dir.mkdir(parents=True, exist_ok=True)
    blind_packet = build_blind_packet(packet)
    payload = json.dumps(blind_packet, indent=2) + "\n"
    limit = review_packet_read_limit()
    if len(payload.encode("utf-8")) > limit:
        raise CommandError(
            "Error: blind review packet exceeds the retained-packet size limit "
            f"({limit} bytes); reduce the review scope or batch size before "
            "preparing.",
            exit_code=1,
        )
    blind_path.parent.mkdir(parents=True, exist_ok=True)
    safe_write_text_fn(blind_path, payload)
    return blind_path


def write_review_packet_snapshot(
    packet: dict[str, Any],
    *,
    stamp: str,
    project_root_override: Path | None = None,
    review_packet_dir_override: Path | None = None,
    blind_path_override: Path | None = None,
    safe_write_text_fn,
) -> Path:
    """Persist the blind packet snapshot and return its path.

    ``stamp`` must identify exactly one run (``run_identity()``, or an
    external session id): the blind packet's hash is the reviewer's
    provenance proof, so two runs sharing a stamp means one submission that
    looks forged.  Pass the same ``blind_packet_path(stamp=stamp)`` value
    the caller publishes in ``query.json`` so the published path and the
    written file cannot diverge.

    Only the blind packet is written: the full score-carrying
    packet has no on-disk reader and must not sit where a reviewer glob
    can find it.
    """
    runtime_root = runtime_project_root(project_root_override=project_root_override)
    blind_path = blind_path_override or blind_packet_path(
        project_root_override=runtime_root,
        stamp=stamp,
    )
    packet_dir = review_packet_dir(
        project_root_override=runtime_root,
        review_packet_dir_override=review_packet_dir_override,
    )
    return write_packet_snapshot(
        packet,
        stamp=stamp,
        review_packet_dir=packet_dir,
        blind_path=blind_path,
        safe_write_text_fn=safe_write_text_fn,
    )


__all__ = ["run_identity", "run_stamp", "write_review_packet_snapshot"]
