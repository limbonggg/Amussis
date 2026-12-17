"""Direct tests for review packet snapshot redaction and prepare guardrails."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import amussis.intelligence.review.coordinator as coordinator_mod
import amussis.app.commands.review.prepare as prepare_mod
from amussis.app.commands.review.prepare import do_prepare
from amussis.app.commands.review.packet.build import write_packet_snapshot
from amussis.base.exception_sets import CommandError
from amussis.tests._import_edges import (
    imports_under,
    offending_files,
)


def _colorize(text: str, _style: str) -> str:
    return text

def test_write_packet_snapshot_redacts_target_from_blind_packet(tmp_path):
    packet = {
        "command": "review",
        "config": {"target_strict_score": 98, "noise_budget": 10},
        "blind_packet_sha256": "a" * 64,
        "blind_packet_hmac": "b" * 64,
        "narrative": {"headline": "target score pressure"},
        "next_command": "amussis scan",
        "dimensions": ["high_level_elegance"],
    }
    review_packet_dir = tmp_path / "review_packets"
    blind_path = tmp_path / "review_packet_blind.json"

    def _safe_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    written_blind = write_packet_snapshot(
        packet,
        stamp="20260218_160000",
        review_packet_dir=review_packet_dir,
        blind_path=blind_path,
        safe_write_text_fn=_safe_write,
    )

    blind_payload = json.loads(written_blind.read_text())

    # no full packet is written at all — the score-carrying copy
    # has no on-disk reader (prepare republishes the in-memory packet as
    # query.json), so nothing globbable beside the blind packet leaks.
    assert list(review_packet_dir.glob("holistic_packet_*.json")) == []
    assert "target_strict_score" not in blind_payload["config"]
    assert "blind_packet_sha256" not in blind_payload
    assert "blind_packet_hmac" not in blind_payload
    assert blind_payload["config"]["noise_budget"] == 10
    assert "narrative" not in blind_payload
    assert "next_command" not in blind_payload


_P_SETUP = "amussis.app.commands.review.prepare.setup_lang_concrete"
_P_BUILD_PAYLOAD = "amussis.app.commands.review.prepare.build_review_packet_payload"
_P_WRITE_QUERY = "amussis.app.commands.review.prepare.write_query"
_P_PROJECT_ROOT = "amussis.intelligence.review.runtime.paths.PROJECT_ROOT"
_P_REVIEW_PACKET_DIR = "amussis.intelligence.review.runtime.paths.REVIEW_PACKET_DIR"


@contextmanager
def _pinned_packet_dir(tmp_path: Path):
    """Keep prepare's artifacts inside ``tmp_path`` for the duration.

    A test can no longer ask ``runtime_paths`` for "the" blind packet: the
    filename carries a per-run stamp, so the only honest way to find it is to
    read back what prepare published.  Pinning the root keeps that read
    inside this test's own tree.
    """
    packet_dir = tmp_path / ".amussis" / "review_packets"
    with (
        patch(_P_PROJECT_ROOT, tmp_path),
        patch(_P_REVIEW_PACKET_DIR, packet_dir),
    ):
        yield packet_dir


def _do_prepare_patched(
    *,
    total_files: int = 3,
    state: dict | None = None,
    config: dict | None = None,
    dimensions: list[str] | None = None,
):
    """Call do_prepare with mocked dependencies; return captured write_query payload."""
    args = SimpleNamespace(path=".", dimensions=None)
    captured: dict = {}

    def _fake_write_query(payload):
        captured.update(payload)

    with (
        patch(_P_SETUP, return_value=(SimpleNamespace(name="python"), [])),
        patch(
            _P_BUILD_PAYLOAD,
            side_effect=(
                lambda **_kwargs: (
                    (_ for _ in ()).throw(ValueError("no files found at path '.'. Nothing to review."))
                    if total_files == 0
                    else {
                        "total_files": total_files,
                        "dimensions": dimensions or [],
                        "investigation_batches": [],
                        "workflow": [],
                        "narrative": {"headline": "x"},
                        "config": {"noise_budget": (config or {}).get("noise_budget")},
                    }
                )
            ),
        ),
        patch(_P_WRITE_QUERY, side_effect=_fake_write_query),
    ):
        do_prepare(
            args,
            state=state or {},
            lang=SimpleNamespace(name="python"),
            _state_path=None,
            config=config or {},
        )
    return captured


def test_review_prepare_zero_files_exits_with_error(capsys):
    """Regression guard for issue #127: 0-file result must error, not silently succeed."""
    with pytest.raises(CommandError) as exc:
        _do_prepare_patched(total_files=0)
    # No files at the named path is bad user input (exit 2), like every
    # other missing-path refusal -- not the malformed-packet failure (1).
    assert exc.value.exit_code == 2
    assert "no files found" in exc.value.message.lower()


def test_review_prepare_zero_files_hints_scan_path(capsys):
    """When state has a scan_path, the error hint mentions it."""
    with pytest.raises(CommandError) as exc:
        _do_prepare_patched(total_files=0, state={"scan_path": "."})
    assert "--path" in exc.value.message


def test_review_prepare_query_redacts_target_score():
    captured = _do_prepare_patched(
        total_files=3,
        config={"target_strict_score": 98, "noise_budget": 10},
    )

    assert "config" in captured
    config = captured["config"]
    assert isinstance(config, dict)
    assert "target_strict_score" not in config
    assert config.get("noise_budget") == 10
    assert "narrative" not in captured
    assert "prepared_packet_contract" not in captured


def test_review_prepare_publishes_the_blind_packet_it_announces(tmp_path, capsys):
    """``review --prepare`` must leave the packet it points reviewers at.

    Prepare is the documented first step for every blind-review workflow, and
    the only name a reviewer may use is the one prepare publishes: the printed
    ``Blind packet:`` line, mirrored as ``query.json["blind_packet_path"]``.
    The filename carries a per-run stamp, so neither the test nor any caller
    reads it off ``runtime_paths`` — guessing a fixed name is how two
    concurrent runs came to overwrite each other.
    """
    with _pinned_packet_dir(tmp_path) as packet_dir:
        captured = _do_prepare_patched(
            dimensions=["naming_quality", "logic_clarity"],
        )

    blind_path = Path(captured["blind_packet_path"])
    assert blind_path.parent == packet_dir
    assert blind_path.exists(), "prepare must persist the blind packet"
    blind_payload = json.loads(blind_path.read_text())
    assert blind_payload["dimensions"] == ["naming_quality", "logic_clarity"]
    assert captured["blind_packet_sha256"] == hashlib.sha256(
        blind_path.read_bytes()
    ).hexdigest()
    assert "blind_packet_sha256" not in blind_payload
    assert "blind_packet_hmac" not in blind_payload
    assert "narrative" not in blind_payload
    assert "target_strict_score" not in blind_payload.get("config", {})
    assert "blind_packet_path" not in blind_payload

    out = capsys.readouterr().out
    assert "Blind packet:" in out
    assert str(blind_path) in out
    assert captured["blind_packet_sha256"] in out

def test_two_prepares_get_distinct_blind_packets(tmp_path, capsys):
    """Back-to-back prepares must each own a blind packet, neither clobbered.

    Both runs used to write ``.amussis/review_packet_blind.json``, so the
    second overwrote the first and the first reviewer's honest submission then
    failed provenance as a "hash mismatch" — a self-inflicted refusal that
    looked like the reviewer had cheated.  Local counterpart of
    ``test_two_external_sessions_get_distinct_blind_packets``.
    """
    with _pinned_packet_dir(tmp_path) as packet_dir:
        first = _do_prepare_patched(dimensions=["naming_quality", "logic_clarity"])
        first_path = Path(first["blind_packet_path"])
        first_bytes = first_path.read_bytes()

        second = _do_prepare_patched(dimensions=["high_level_elegance"])
        second_path = Path(second["blind_packet_path"])

    assert first_path != second_path, "two prepares must not share one blind packet"
    assert first_path.exists() and second_path.exists(), (
        "both runs' packets must still be on disk"
    )
    assert first_path.read_bytes() == first_bytes, (
        "the second prepare must not modify the packet the first run handed out"
    )

    assert hashlib.sha256(first_bytes).hexdigest() != hashlib.sha256(
        second_path.read_bytes()
    ).hexdigest()
    assert json.loads(first_path.read_text())["dimensions"] == [
        "naming_quality",
        "logic_clarity",
    ]
    assert json.loads(second_path.read_text())["dimensions"] == ["high_level_elegance"]

    on_disk = sorted(packet_dir.glob("review_packet_blind_*.json"))
    assert len(on_disk) == 2
    assert set(on_disk) == {first_path, second_path}
    # no full packet is written anywhere — a reviewer globbing
    # the packet dir (or the state dir) finds only blind packets.
    assert list(packet_dir.glob("holistic_packet_*.json")) == []
    assert list((tmp_path / ".amussis").glob("**/holistic_packet_*.json")) == []
    assert not (tmp_path / ".amussis" / "review_packet_blind.json").exists()

    out = capsys.readouterr().out
    assert out.count("Blind packet:") == 2
    assert str(first_path) in out
    assert str(second_path) in out

def test_review_prepare_supersedes_an_earlier_blind_packet(tmp_path):
    """A new prepare repoints the review without rewriting the old packet.

    The stale packet used to be *overwritten*: whoever held the previous path
    read dimensions the current run no longer asked about, while the
    provenance hash happily "matched" a file describing a different review.
    Each run now owns its own file, so the earlier packet survives verbatim
    and ``query.json`` points at the new one — a stale file can no longer
    masquerade as this run's, and a reviewer mid-review is not yanked out
    from under.
    """
    with _pinned_packet_dir(tmp_path):
        first = _do_prepare_patched(dimensions=["naming_quality"])
        first_path = Path(first["blind_packet_path"])
        first_bytes = first_path.read_bytes()

        second = _do_prepare_patched(dimensions=["logic_clarity"])
        second_path = Path(second["blind_packet_path"])

    assert first_path != second_path
    assert first_path.read_bytes() == first_bytes, (
        "an earlier run's packet must survive a new prepare untouched"
    )
    second_dimensions = json.loads(second_path.read_text())["dimensions"]
    assert second_dimensions == ["logic_clarity"]
    assert "naming_quality" not in second_dimensions


def test_review_command_modules_avoid_package_level_review_facade_imports() -> None:
    """`app.commands.review` must import review-intelligence *submodules*, not the facade.

    Checked on the AST rather than the file text, so a docstring that merely
    mentions the facade import is not a false positive. All three banned shapes
    — ``from amussis.intelligence import review``,
    ``from amussis.intelligence.review import x`` and
    ``import amussis.intelligence.review as r`` — produce the exact module
    name ``amussis.intelligence.review`` in the import set; importing a
    *submodule* produces ``amussis.intelligence.review.<sub>`` instead.
    """
    package_root = Path(__file__).resolve().parents[3]
    review_root = package_root / "app" / "commands" / "review"
    facade = "amussis.intelligence.review"
    offenders = {
        str(Path(path).relative_to(package_root))
        for path, names in offending_files(
            review_root, facade, package="amussis.app.commands.review"
        ).items()
        if facade in names
    }
    assert offenders == set()


def test_intelligence_review_modules_do_not_import_app_review_commands() -> None:
    """The intelligence layer must never reach up into the app layer."""
    package_root = Path(__file__).resolve().parents[3]
    review_intel_root = package_root / "intelligence" / "review"
    hits = offending_files(
        review_intel_root,
        "amussis.app.commands.review",
        package="amussis.intelligence.review",
    )
    assert {
        str(Path(path).relative_to(package_root)): sorted(names)
        for path, names in hits.items()
    } == {}


def test_review_packet_payload_ownership_is_centered_in_packet_build() -> None:
    """Packet payload construction lives in `packet.build`, not `coordinator`."""
    for module in (prepare_mod,):
        assert "amussis.intelligence.review.packet.build" in imports_under(
            module, "amussis.intelligence.review.packet"
        ), module.__name__
        assert (
            imports_under(module, "amussis.intelligence.review.coordinator") == set()
        ), module.__name__

    assert not hasattr(coordinator_mod, "build_review_packet_payload")
    assert not hasattr(coordinator_mod, "write_review_packet_snapshot")
