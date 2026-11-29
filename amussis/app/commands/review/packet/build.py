"""App-side packet snapshot persistence over the intelligence packet core.

``write_review_packet_snapshot`` is the runner-facing action: it persists
the immutable + blind packet pair for one run stamp. Packet construction
lives in the intelligence layer; this app shell keeps only the write.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.intelligence.review.runtime.paths import (
    blind_packet_path,
    review_packet_dir,
    runtime_project_root,
)

from .. import runner_packets as runner_packets_mod

def write_review_packet_snapshot(
    packet: dict[str, Any],
    *,
    stamp: str,
    project_root_override: Path | None = None,
    review_packet_dir_override: Path | None = None,
    blind_path_override: Path | None = None,
    safe_write_text_fn,
) -> tuple[Path, Path]:
    """Persist immutable + blind packet snapshots and return their paths.

    ``stamp`` must identify exactly one run (``runner_packets.run_identity()``,
    or an external session id): both artifacts are named after it, and the
    blind packet's hash is the reviewer's provenance proof, so two runs sharing
    a stamp means one submission that looks forged.  Pass the same
    ``blind_packet_path(stamp=stamp)`` value the caller publishes in
    ``query.json`` so the published path and the written file cannot diverge.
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
    return runner_packets_mod.write_packet_snapshot(
        packet,
        stamp=stamp,
        review_packet_dir=packet_dir,
        blind_path=blind_path,
        safe_write_text_fn=safe_write_text_fn,
    )

__all__ = ["write_review_packet_snapshot"]
