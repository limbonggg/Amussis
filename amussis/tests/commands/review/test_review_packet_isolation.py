"""The full packet must not be written where a reviewer can glob it.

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
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from amussis.app.commands.review.packet import build as packet_build
from amussis.app.commands.review.packet.build import write_packet_snapshot
from amussis.base.exception_sets import UsageError
from amussis.intelligence.review.runtime import paths as review_paths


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


def _write_packet(path: Path, *, age_days: float) -> None:
    path.write_text("{}", encoding="utf-8")
    path.with_suffix(".hmac").write_text("hmac\n", encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    os.utime(path.with_suffix(".hmac"), (stamp, stamp))


def test_prune_review_packets_keeps_recent_referenced_and_newest(tmp_path: Path) -> None:
    """Only stale, unreferenced, non-newest packets (and their HMAC) go."""
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    referenced = packet_dir / "review_packet_blind_referenced.json"
    recent = packet_dir / "review_packet_blind_recent.json"
    _write_packet(old, age_days=60)
    _write_packet(referenced, age_days=50)
    _write_packet(recent, age_days=1)

    pruned = review_paths.prune_review_packets(
        packet_dir,
        max_age_days=30,
        protected={referenced},
        now=datetime.now(UTC),
    )

    assert pruned == [old]
    assert not old.exists()
    assert not old.with_suffix(".hmac").exists()
    assert referenced.exists() and referenced.with_suffix(".hmac").exists()
    assert recent.exists()


def test_prune_review_packets_never_removes_the_newest(tmp_path: Path) -> None:
    """Even an all-stale directory keeps its latest packet as the archive."""
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    older = packet_dir / "review_packet_blind_older.json"
    newest = packet_dir / "review_packet_blind_newest.json"
    _write_packet(older, age_days=90)
    _write_packet(newest, age_days=60)

    pruned = review_paths.prune_review_packets(
        packet_dir, max_age_days=30, now=datetime.now(UTC)
    )

    assert pruned == [older]
    assert newest.exists()


def test_prune_review_packets_disabled_when_window_is_never(tmp_path: Path) -> None:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    _write_packet(old, age_days=365)
    _write_packet(packet_dir / "review_packet_blind_new.json", age_days=1)

    assert review_paths.prune_review_packets(packet_dir, max_age_days=0) == []
    assert old.exists()


def test_prepare_resolves_prunes_with_the_configured_window(
    tmp_path: Path, monkeypatch
) -> None:
    """blind_packet_path runs retention with holistic_max_age_days from config."""
    from amussis.intelligence.review.runtime.paths import blind_packet_path

    state_dir = tmp_path / ".amussis"
    packet_dir = state_dir / "review_packets"
    packet_dir.mkdir(parents=True)
    (state_dir / "config.json").write_text(
        json.dumps({"holistic_max_age_days": 7}), encoding="utf-8"
    )
    stale = packet_dir / "review_packet_blind_stale.json"
    referenced = packet_dir / "review_packet_blind_referenced.json"
    fresh = packet_dir / "review_packet_blind_fresh.json"
    _write_packet(stale, age_days=10)
    _write_packet(referenced, age_days=60)
    _write_packet(fresh, age_days=1)
    (state_dir / "query.json").write_text(
        json.dumps({"blind_packet_path": str(referenced)}), encoding="utf-8"
    )
    monkeypatch.setattr(review_paths, "REVIEW_PACKET_DIR", packet_dir)

    resolved = blind_packet_path(stamp="this-run", project_root_override=tmp_path)

    assert resolved == packet_dir / "review_packet_blind_this-run.json"
    assert not stale.exists(), "10 days old is past the configured 7-day window"
    assert referenced.exists(), "the packet query.json names is kept for its import"
    assert fresh.exists()


def test_write_packet_snapshot_refuses_packet_over_read_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packet_dir = tmp_path / "review_packets"
    blind_path = packet_dir / "review_packet_blind_stamp.json"
    monkeypatch.setattr(packet_build, "review_packet_read_limit", lambda: 8)

    with pytest.raises(UsageError, match="size limit") as excinfo:
        write_packet_snapshot(
            _PACKET,
            stamp="stamp1",
            review_packet_dir=packet_dir,
            blind_path=blind_path,
            safe_write_text_fn=_safe_write,
        )
    assert excinfo.value.exit_code == 2
    assert not blind_path.exists()


def test_prepare_falls_back_for_out_of_range_retention_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from amussis.intelligence.review.runtime.paths import blind_packet_path

    state_dir = tmp_path / ".amussis"
    packet_dir = state_dir / "review_packets"
    packet_dir.mkdir(parents=True)
    (state_dir / "config.json").write_text(
        json.dumps({"holistic_max_age_days": 3_000_000}), encoding="utf-8"
    )
    monkeypatch.setattr(review_paths, "REVIEW_PACKET_DIR", packet_dir)

    resolved = blind_packet_path(stamp="this-run", project_root_override=tmp_path)

    assert resolved == packet_dir / "review_packet_blind_this-run.json"


def test_no_full_packet_resolver_remains() -> None:
    """The isolated full-packet location was removed with the write —
    there is no ``full_packet_path`` resolver and no ``full_packets/`` tree."""
    import amussis.intelligence.review.runtime.paths as paths_mod

    assert not hasattr(paths_mod, "full_packet_path")
    assert not hasattr(paths_mod, "FULL_PACKET_DIR")


def test_prune_review_packets_is_exported() -> None:
    assert "prune_review_packets" in review_paths.__all__
