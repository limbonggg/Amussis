"""Bounded reads for repository-controlled review artifacts."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from amussis.base.search import query as search_query
from amussis.intelligence.review.importing import policy as importing_policy
from amussis.intelligence.review.runtime import paths as runtime_paths


def test_referenced_review_packets_ignores_oversized_query_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    referenced = packet_dir / "review_packet_blind_referenced.json"
    referenced.write_text("{}", encoding="utf-8")
    query_path = packet_dir.parent / "query.json"
    query_path.write_text(
        json.dumps({"blind_packet_path": str(referenced), "padding": "x" * 256}),
        encoding="utf-8",
    )
    monkeypatch.setattr(search_query, "QUERY_PAYLOAD_MAX_BYTES", 64)

    protected = runtime_paths._referenced_review_packets(packet_dir)

    assert protected == {packet_dir.parent / "review_packet_blind.json"}


def test_referenced_review_packets_survives_recursive_json_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    (packet_dir.parent / "query.json").write_text("{}", encoding="utf-8")

    def _recursive_failure(_text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(runtime_paths.json, "loads", _recursive_failure)

    protected = runtime_paths._referenced_review_packets(packet_dir)

    assert protected == {packet_dir.parent / "review_packet_blind.json"}


def test_prune_review_packets_survives_unresolvable_protected_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    new = packet_dir / "review_packet_blind_new.json"
    old.write_text("{}", encoding="utf-8")
    new.write_text("{}", encoding="utf-8")
    old_mtime = 1_000_000.0
    new_mtime = old_mtime + 100.0
    os.utime(old, (old_mtime, old_mtime))
    os.utime(new, (new_mtime, new_mtime))
    loop_path = tmp_path / "loop"
    real_resolve = Path.resolve

    def _resolve(path: Path, *args, **kwargs) -> Path:
        if path == loop_path:
            raise RuntimeError("Symlink loop")
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _resolve)

    pruned = runtime_paths.prune_review_packets(
        packet_dir,
        max_age_days=30,
        protected={loop_path},
        now=runtime_paths.datetime(2026, 1, 3, tzinfo=runtime_paths.UTC),
    )

    assert pruned == [old]


def test_prune_review_packets_survives_unresolvable_packet_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    new = packet_dir / "review_packet_blind_new.json"
    old.write_text("{}", encoding="utf-8")
    new.write_text("{}", encoding="utf-8")
    os.utime(old, (1_000_000.0, 1_000_000.0))
    os.utime(new, (1_000_100.0, 1_000_100.0))
    real_resolve = Path.resolve

    def _resolve(path: Path, *args, **kwargs) -> Path:
        if path == old:
            raise RuntimeError("Symlink loop")
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _resolve)

    pruned = runtime_paths.prune_review_packets(
        packet_dir,
        max_age_days=30,
        protected=set(),
        now=runtime_paths.datetime(2026, 1, 3, tzinfo=runtime_paths.UTC),
    )

    assert pruned == []
    assert old.exists()


def test_read_packet_bytes_refuses_oversized_and_outside_packets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    monkeypatch.setattr(runtime_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_DIR", packet_dir)
    monkeypatch.setattr(importing_policy, "REVIEW_PACKET_MAX_BYTES", 32)

    valid = packet_dir / "custom_packet.json"
    valid.write_bytes(b"{}")
    assert importing_policy._read_packet_bytes(valid) == b"{}"

    legacy = tmp_path / ".amussis" / "review_packet_blind.json"
    legacy.write_bytes(b"{}")
    assert importing_policy._read_packet_bytes(legacy) == b"{}"

    oversized = packet_dir / "oversized_packet.json"
    oversized.write_bytes(b"x" * 33)
    assert importing_policy._read_packet_bytes(oversized) is None

    outside = tmp_path / "outside_packet.json"
    outside.write_bytes(b"{}")
    assert importing_policy._read_packet_bytes(outside) is None
