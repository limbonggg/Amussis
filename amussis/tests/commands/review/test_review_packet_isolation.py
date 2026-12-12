"""NW-2(a): the full packet must not be written where a reviewer can glob it.

``write_packet_snapshot`` used to write the full (score-carrying) packet into
the same ``review_packets/`` directory as the blind packet, under the same
run stamp — any reviewer subagent could glob ``holistic_packet_*.json`` and
read the anchors the blind copy exists to hide. No code reads that file
(``review --prepare`` republishes the in-memory packet as ``query.json``),
so the full packet is no longer written at all: only the blind packet lands
on disk.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis.app.commands.review.packet.build import write_packet_snapshot


def _safe_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


_PACKET = {
    "command": "review",
    "dimensions": ["naming_quality"],
    "narrative": {"headline": "Strict 72.5 — target 85"},
    "score_snapshot": {"strict": 72.5},
    "config": {"target_strict_score": 85},
    "investigation_batches": [
        {"dimensions": ["naming_quality"], "score_snapshot": {"strict": 72.5}}
    ],
}


def test_no_full_packet_written_anywhere(tmp_path: Path) -> None:
    packet_dir = tmp_path / "review_packets"
    blind_path = packet_dir / "review_packet_blind_stamp.json"
    written_blind = write_packet_snapshot(
        _PACKET,
        stamp="stamp1",
        review_packet_dir=packet_dir,
        blind_path=blind_path,
        safe_write_text_fn=_safe_write,
    )
    assert written_blind == blind_path
    # The only artifact on disk is the blind packet; no score-carrying
    # ``holistic_packet_*.json`` exists for a reviewer glob to find.
    assert sorted(p.name for p in packet_dir.iterdir()) == [blind_path.name]
    assert list(tmp_path.rglob("holistic_packet_*.json")) == []
    blind_payload = json.loads(blind_path.read_text())
    assert "narrative" not in blind_payload
    assert "score_snapshot" not in blind_payload


def test_no_full_packet_resolver_remains() -> None:
    """The isolated full-packet location was removed with the write (NW-2a):
    there is no ``full_packet_path`` resolver and no ``full_packets/`` tree."""
    import amussis.intelligence.review.runtime.paths as paths_mod

    assert not hasattr(paths_mod, "full_packet_path")
    assert not hasattr(paths_mod, "FULL_PACKET_DIR")
