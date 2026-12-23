"""Bounded reads for repository-controlled review artifacts."""

from __future__ import annotations

import json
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

    assert protected == {packet_dir / "review_packet_blind.json"}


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
