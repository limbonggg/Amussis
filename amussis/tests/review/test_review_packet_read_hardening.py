"""Bounded reads for repository-controlled review artifacts."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from amussis.app.commands.review.importing import cmd as import_cmd_mod
from amussis.base.search import query as search_query
from amussis.intelligence.review.blind_packet import build_blind_packet
from amussis.intelligence.review.importing import coverage as importing_coverage
from amussis.intelligence.review.importing import policy as importing_policy
from amussis.intelligence.review.importing.parse import load_import_issues_data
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
        protected={loop_path, Path("bad\x00path")},
        now=runtime_paths.datetime(2026, 1, 3, tzinfo=runtime_paths.UTC),
    )

    assert pruned == [old]


def test_prune_review_packets_skips_dangling_symlink_candidate(
    tmp_path: Path,
) -> None:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    new = packet_dir / "review_packet_blind_new.json"
    dangling = packet_dir / "review_packet_blind_dangling.json"
    old.write_text("{}", encoding="utf-8")
    new.write_text("{}", encoding="utf-8")
    dangling.symlink_to(tmp_path / "missing.json")
    cutoff = runtime_paths.datetime(2026, 1, 3, tzinfo=runtime_paths.UTC)
    old_mtime = runtime_paths.datetime(2025, 11, 1, tzinfo=runtime_paths.UTC).timestamp()
    new_mtime = runtime_paths.datetime(2025, 12, 20, tzinfo=runtime_paths.UTC).timestamp()
    dangling_mtime = runtime_paths.datetime(2025, 12, 24, tzinfo=runtime_paths.UTC).timestamp()
    os.utime(old, (old_mtime, old_mtime))
    os.utime(new, (new_mtime, new_mtime))
    if os.utime in os.supports_follow_symlinks:
        os.utime(dangling, (dangling_mtime, dangling_mtime), follow_symlinks=False)

    pruned = runtime_paths.prune_review_packets(
        packet_dir,
        max_age_days=30,
        now=cutoff,
    )

    assert pruned == [old]
    assert new.exists()
    assert dangling.is_symlink()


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


def test_prune_review_packets_handles_out_of_range_mtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An extreme filesystem mtime must not abort pruning the other packets."""
    from types import SimpleNamespace

    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    old = packet_dir / "review_packet_blind_old.json"
    new = packet_dir / "review_packet_blind_new.json"
    extreme = packet_dir / "review_packet_blind_extreme.json"
    old.write_text("{}", encoding="utf-8")
    new.write_text("{}", encoding="utf-8")
    extreme.write_text("{}", encoding="utf-8")
    old_mtime = runtime_paths.datetime(
        2025, 11, 1, tzinfo=runtime_paths.UTC
    ).timestamp()
    new_mtime = runtime_paths.datetime(
        2025, 12, 20, tzinfo=runtime_paths.UTC
    ).timestamp()
    os.utime(old, (old_mtime, old_mtime))
    os.utime(new, (new_mtime, new_mtime))
    original_lstat = Path.lstat

    def _lstat(path: Path):
        if path == extreme:
            return SimpleNamespace(st_mtime=-1.0e30)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", _lstat)

    pruned = runtime_paths.prune_review_packets(
        packet_dir,
        max_age_days=30,
        now=runtime_paths.datetime(2026, 1, 3, tzinfo=runtime_paths.UTC),
    )

    assert pruned == [old, extreme]
    assert new.exists()
    assert not old.exists()
    assert not extreme.exists()


def test_read_packet_bytes_refuses_oversized_and_outside_packets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    monkeypatch.setattr(runtime_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_DIR", packet_dir)
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_MAX_BYTES", 32)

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


@pytest.mark.parametrize(
    "raw_packet_path",
    ["bad\x00path", "~no-such-review-user/packet.json"],
)
def test_import_payload_unresolvable_packet_path_is_refused_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_packet_path: str,
) -> None:
    """A hostile packet_path hint must degrade to untrusted, not crash import."""
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    monkeypatch.setattr(runtime_paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_DIR", packet_dir)
    payload = tmp_path / "issues.json"
    payload.write_text(
        json.dumps(
            {
                "issues": [],
                "assessments": {"naming_quality": 100},
                "provenance": {
                    "kind": "blind_review_batch_import",
                    "blind": True,
                    "runner": "claude",
                    "packet_sha256": "0" * 64,
                    "packet_path": raw_packet_path,
                },
            }
        ),
        encoding="utf-8",
    )

    data = load_import_issues_data(str(payload))

    reason = data["_assessment_policy"]["reason"]
    assert "blind packet path outside the review packet directory" in reason


def test_read_sha256_matched_bytes_refuses_oversized_candidate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_MAX_BYTES", 32)

    small_data = b"{}"
    (packet_dir / "review_packet_blind_small.json").write_bytes(small_data)
    assert importing_coverage._read_sha256_matched_bytes(
        packet_dir, hashlib.sha256(small_data).hexdigest()
    ) == small_data

    oversized_data = b'{"padding":"' + b"x" * 32 + b'"}'
    assert len(oversized_data) > 32
    (packet_dir / "review_packet_blind_oversized.json").write_bytes(
        oversized_data
    )
    assert (
        importing_coverage._read_sha256_matched_bytes(
            packet_dir, hashlib.sha256(oversized_data).hexdigest()
        )
        is None
    )


_SIBLING_PACKET = "holistic_packet_20261221_000000_abcd1234.json"


def _drift_packet_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, dict, Path, bytes]:
    packet_dir = tmp_path / "review_packets"
    packet_dir.mkdir()
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_DIR", packet_dir)
    full = {
        "command": "review",
        "dimensions": ["naming_quality"],
        "prepared_packet_contract": {"retrospective": False},
    }
    blind = build_blind_packet(full)
    blind_bytes = (json.dumps(blind, indent=2) + "\n").encode("utf-8")
    (packet_dir / "review_packet_blind_20261221_000000_abcd1234.json").write_bytes(
        blind_bytes
    )
    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "reviewed_packet": {
                    "packet_sha256": hashlib.sha256(blind_bytes).hexdigest()
                }
            }
        ),
        encoding="utf-8",
    )
    return payload, blind, packet_dir, blind_bytes


def test_drift_packet_ignores_oversized_sibling_packet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload, blind, packet_dir, blind_bytes = _drift_packet_fixture(
        tmp_path, monkeypatch
    )
    full_bytes = (
        json.dumps(
            {
                "command": "review",
                "dimensions": ["naming_quality"],
                "prepared_packet_contract": {"retrospective": False},
                "padding": "x" * 512,
            },
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    limit = len(blind_bytes) + 16
    assert len(full_bytes) > limit
    monkeypatch.setattr(runtime_paths, "REVIEW_PACKET_MAX_BYTES", limit)
    (packet_dir / _SIBLING_PACKET).write_bytes(full_bytes)

    result = import_cmd_mod._drift_packet_for_import(payload)

    assert result == blind


def test_drift_packet_normalizes_uppercase_packet_sha(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload, blind, _packet_dir, _blind_bytes = _drift_packet_fixture(
        tmp_path, monkeypatch
    )
    raw = json.loads(payload.read_text(encoding="utf-8"))
    raw["reviewed_packet"]["packet_sha256"] = raw["reviewed_packet"][
        "packet_sha256"
    ].upper()
    payload.write_text(json.dumps(raw), encoding="utf-8")

    result = import_cmd_mod._drift_packet_for_import(payload)

    assert result == blind


def test_drift_packet_survives_recursive_sibling_packet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload, blind, packet_dir, _ = _drift_packet_fixture(
        tmp_path,
        monkeypatch,
    )
    (packet_dir / _SIBLING_PACKET).write_bytes(b"[" * 2000 + b"]" * 2000)

    result = import_cmd_mod._drift_packet_for_import(payload)

    assert result == blind
