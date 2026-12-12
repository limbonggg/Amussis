"""Command-level contract: review evidence persists with its import.

The expected count is joined once, before the mutation door, from the
retained blind packet the payload names -- content-addressed under
``.amussis/review_packets``, never from the mutable ``query.json`` render
artifact. A missing, mismatching, or evidence-free packet is an honest
``null`` (unknown), never a fabricated zero and never a refused import.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.app.commands.review.importing.cmd import (
    do_import,
    do_validate_import,
)
from amussis.app.commands.review.importing.flags import ReviewImportConfig
from amussis.base.exception_sets import CommandError, PacketValidationError

_LANG = SimpleNamespace(name="python")


def _write_retained_packet(
    tmp_path: Path,
    batches: list[dict],
    *,
    stamp: str = "20261209_000000_abcd1234",
) -> str:
    """Write batches as a retained blind packet snapshot; return its SHA-256."""
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True, exist_ok=True)
    packet = {"command": "review", "investigation_batches": batches}
    data = (json.dumps(packet, indent=2) + "\n").encode("utf-8")
    (packet_dir / f"review_packet_blind_{stamp}.json").write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _write_payload(
    tmp_path: Path,
    *,
    name: str = "review.json",
    packet_sha256: str | None = None,
    **extra,
) -> Path:
    path = tmp_path / name
    payload = {"issues": []}
    if packet_sha256 is not None:
        payload["reviewed_packet"] = {"packet_sha256": packet_sha256}
    payload.update(extra)
    path.write_text(json.dumps(payload))
    return path


def _import_file(
    tmp_path: Path,
    payload_path: Path,
    *,
    state_file: Path | None = None,
    config: ReviewImportConfig | None = None,
) -> dict:
    resolved_state_file = state_file or (tmp_path / "state.json")
    state = (
        state_mod.load_state(resolved_state_file)
        if resolved_state_file.exists()
        else state_mod.empty_state()
    )
    do_import(
        str(payload_path),
        state,
        _LANG,
        resolved_state_file,
        import_config=config,
    )
    return state_mod.load_state(resolved_state_file)


def test_import_persists_expected_evidence_from_packet(set_project_root, tmp_path):
    packet_sha = _write_retained_packet(
        tmp_path,
        [
            {
                "name": "Naming",
                "dimensions": ["naming_quality"],
                "evidence_files": ["a.py", "b.py"],
                "evidence_files_truncated": 3,
            },
            {
                "name": "Logic",
                "dimensions": ["logic_clarity"],
                "evidence_files": ["c.py"],
                "evidence_collector_error": "RuntimeError: boom",
            },
            {"name": "Types", "dimensions": ["type_safety"]},
        ],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={
            "naming_quality": {"files_read": ["src/a.py"]},
            "logic_clarity": {"files_read": ["src/b.py"]},
            "type_safety": {"files_read": ["src/c.py"]},
        },
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_read"] == ["src/a.py"]
    assert naming["expected_evidence_files"] == ["a.py", "b.py"]
    assert naming["files_expected"] == 5
    assert naming["files_expected"] == len(naming["expected_evidence_files"]) + 3
    assert naming["self_reported"] is True
    assert isinstance(naming["imported_at"], str)
    assert naming["reviewed_scan_count"] == 0
    assert persisted["dimension_coverage"]["logic_clarity"]["files_expected"] is None
    assert persisted["dimension_coverage"]["type_safety"]["files_expected"] is None

    logic = persisted["dimension_coverage"]["logic_clarity"]
    types = persisted["dimension_coverage"]["type_safety"]
    assert logic["expected_evidence_files"] == []
    assert types["expected_evidence_files"] == []


def test_retained_packet_without_reviewed_packet_identity_records_unknown(
    set_project_root, tmp_path
):
    _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py"]}],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_expected"] is None
    assert naming["expected_evidence_files"] == []


def test_unmatched_reviewed_packet_identity_never_joins(
    set_project_root, tmp_path, capsys
):
    _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py"]}],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256="b" * 64,
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_expected"] is None
    assert naming["expected_evidence_files"] == []
    assert "does not match any retained prepared packet" in capsys.readouterr().err


def test_query_json_content_is_never_consulted_for_the_join(
    set_project_root, tmp_path
):
    """A newer/mutated query.json must not redirect the join to its own batches.

    The query artifact is a render target every command rewrites; the join is
    content-addressed against the retained packet the reviewer actually read.
    """
    packet_sha = _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py"]}],
    )
    # Whatever query.json now holds -- a newer prepare's batches, a status
    # document, anything -- must be irrelevant to the join.
    (tmp_path / ".amussis" / "query.json").write_text(
        json.dumps(
            {
                "command": "status",
                "investigation_batches": [
                    {
                        "dimensions": ["naming_quality"],
                        "evidence_files": ["different.py"],
                    }
                ],
            }
        )
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["expected_evidence_files"] == ["a.py"]
    assert naming["files_expected"] == 1


def test_deleted_retained_packet_degrades_to_unknown(set_project_root, tmp_path, capsys):
    packet_sha = _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py"]}],
    )
    for snapshot in (tmp_path / ".amussis" / "review_packets").glob(
        "review_packet_blind_*.json"
    ):
        snapshot.unlink()
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_expected"] is None
    assert naming["expected_evidence_files"] == []
    assert "does not match any retained prepared packet" in capsys.readouterr().err


def test_reimport_is_idempotent_across_the_outcome_query_write(
    set_project_root, tmp_path
):
    """The first import rewrites query.json with its outcome; the second must
    still join, because the binding never depended on that artifact."""
    packet_sha = _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py", "b.py"]}],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["a.py"]}},
        packet_sha256=packet_sha,
    )
    state_file = tmp_path / "state.json"

    first = _import_file(tmp_path, payload, state_file=state_file)
    second = _import_file(tmp_path, payload, state_file=state_file)

    for persisted in (first, second):
        naming = persisted["dimension_coverage"]["naming_quality"]
        assert naming["expected_evidence_files"] == ["a.py", "b.py"]
        assert naming["files_expected"] == 2
    # ``imported_at`` is the honest last-import wall clock and is restamped
    # by every import; the join itself is what must be idempotent. Comparing
    # the whole record made this pin fail whenever the two imports straddled
    # a second boundary (reproduced 5/20 on main itself).
    for persisted in (first, second):
        persisted["dimension_coverage"]["naming_quality"].pop("imported_at", None)
    assert first["dimension_coverage"] == second["dimension_coverage"]


def test_unsafe_packet_expected_list_degrades_without_touching_valid_dimensions(
    set_project_root, tmp_path, capsys
):
    packet_sha = _write_retained_packet(
        tmp_path,
        [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["../outside.py", "a.py"],
            },
            {"dimensions": ["logic_clarity"], "evidence_files": ["b.py"]},
        ],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={
            "naming_quality": {"files_read": ["src/a.py"]},
            "logic_clarity": {"files_read": ["src/b.py"]},
        },
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    naming = persisted["dimension_coverage"]["naming_quality"]
    logic = persisted["dimension_coverage"]["logic_clarity"]
    assert naming["files_expected"] is None
    assert naming["expected_evidence_files"] == []
    assert logic["files_expected"] == 1
    assert logic["expected_evidence_files"] == ["b.py"]
    stderr = capsys.readouterr().err
    assert "expected evidence for dimension 'naming_quality' was dropped" in stderr


def test_import_without_retained_packet_records_unknown_expected(set_project_root, tmp_path):
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256="c" * 64,
    )

    persisted = _import_file(tmp_path, payload)

    assert (
        persisted["dimension_coverage"]["naming_quality"]["files_expected"] is None
    )

    assert (
        persisted["dimension_coverage"]["naming_quality"]["expected_evidence_files"]
        == []
    )


@pytest.mark.parametrize("packet_bytes", [b"{not json", b"[]"])
def test_corrupt_retained_packet_degrades_to_unknown_expected(
    set_project_root, tmp_path, packet_bytes
):
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    (packet_dir / "review_packet_blind_20261209_000000_abcd1234.json").write_bytes(
        packet_bytes
    )
    packet_sha = hashlib.sha256(packet_bytes).hexdigest()
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    assert (
        persisted["dimension_coverage"]["naming_quality"]["files_expected"] is None
    )

    assert (
        persisted["dimension_coverage"]["naming_quality"]["expected_evidence_files"]
        == []
    )


def test_packet_batch_without_evidence_keys_records_unknown_expected(
    set_project_root, tmp_path
):
    packet_sha = _write_retained_packet(
        tmp_path, [{"name": "Legacy", "dimensions": ["naming_quality"]}]
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256=packet_sha,
    )

    persisted = _import_file(tmp_path, payload)

    assert (
        persisted["dimension_coverage"]["naming_quality"]["files_expected"] is None
    )


def test_payload_without_evidence_keys_creates_no_state_keys(set_project_root, tmp_path):
    payload = _write_payload(tmp_path)

    persisted = _import_file(tmp_path, payload)

    assert "dimension_coverage" not in persisted
    assert "runner_usage" not in persisted


def test_runner_usage_persists_with_import_timestamp(set_project_root, tmp_path):
    payload = _write_payload(
        tmp_path,
        runner_usage={
            "Naming batch": {
                "model": "claude",
                "tokens_in": 10,
                "tokens_out": 20,
                "wall_seconds": 1.5,
            }
        },
    )

    persisted = _import_file(tmp_path, payload)

    entry = persisted["runner_usage"]["Naming batch"]
    assert entry["model"] == "claude"
    assert entry["tokens_in"] == 10
    assert entry["tokens_out"] == 20
    assert entry["wall_seconds"] == 1.5
    assert isinstance(entry["imported_at"], str)


def test_second_import_overwrites_only_its_dimensions_and_keys(
    set_project_root, tmp_path
):
    packet_sha = _write_retained_packet(
        tmp_path,
        [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["a.py"],
            },
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": ["b.py"],
            },
        ],
    )
    first = _write_payload(
        tmp_path,
        name="first.json",
        dimension_coverage={
            "naming_quality": {"files_read": ["src/old.py"]},
            "logic_clarity": {"files_read": ["src/keep.py"]},
        },
        runner_usage={"keep-batch": {"model": "old"}},
        packet_sha256=packet_sha,
    )
    _import_file(tmp_path, first)

    second = _write_payload(
        tmp_path,
        name="second.json",
        dimension_coverage={"naming_quality": {"files_read": ["src/new.py"]}},
        runner_usage={"new-batch": {"model": "new"}},
        packet_sha256=packet_sha,
    )
    persisted = _import_file(tmp_path, second)

    assert persisted["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/new.py"
    ]
    assert persisted["dimension_coverage"]["logic_clarity"]["files_read"] == [
        "src/keep.py"
    ]
    assert persisted["runner_usage"]["keep-batch"]["model"] == "old"
    assert persisted["runner_usage"]["new-batch"]["model"] == "new"


def test_strict_mode_refuses_unsafe_path_and_writes_nothing(set_project_root, tmp_path):
    payload = _write_payload(
        tmp_path,
        dimension_coverage={
            "naming_quality": {"files_read": ["../outside.py", "src/ok.py"]},
        },
    )
    state_file = tmp_path / "state.json"

    with pytest.raises(PacketValidationError):
        do_import(
            str(payload),
            state_mod.empty_state(),
            _LANG,
            state_file,
        )

    assert not state_file.exists()


def test_refused_import_does_not_persist_coverage(set_project_root, tmp_path):
    """Coverage rides the import transaction; a refused import writes nothing."""
    payload = _write_payload(
        tmp_path,
        issues=[
            {
                "dimension": "cross_module_architecture",
                "identifier": "positive_observation",
                "kind": "positive",
                "summary": "Good module boundaries across the codebase",
                "related_files": ["src/a.py"],
                "evidence": ["Boundary modules align with feature folders"],
                "suggestion": "No change needed",
                "confidence": "high",
            }
        ],
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )
    state_file = tmp_path / "state.json"

    with pytest.raises(CommandError):
        do_import(
            str(payload),
            state_mod.empty_state(),
            _LANG,
            state_file,
        )

    assert not state_file.exists()


def test_partial_mode_drops_unsafe_path_and_prints_warning(
    set_project_root, tmp_path, capsys
):
    payload = _write_payload(
        tmp_path,
        dimension_coverage={
            "naming_quality": {"files_read": ["../outside.py", "src/ok.py"]},
        },
    )

    persisted = _import_file(
        tmp_path,
        payload,
        config=ReviewImportConfig(allow_partial=True),
    )

    assert persisted["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/ok.py"
    ]
    stderr = capsys.readouterr().err
    assert "Warning:" in stderr
    assert "../outside.py" in stderr


def test_validate_import_prints_partial_coverage_warning(
    set_project_root, tmp_path, capsys
):
    payload = _write_payload(
        tmp_path,
        dimension_coverage={
            "naming_quality": {"files_read": ["../outside.py", "src/ok.py"]},
        },
    )

    do_validate_import(
        str(payload),
        _LANG,
        import_config=ReviewImportConfig(allow_partial=True),
    )

    stderr = capsys.readouterr().err
    assert "Warning:" in stderr
    assert "../outside.py" in stderr
    assert not (tmp_path / "state.json").exists()


def test_runner_usage_never_enters_scoring_state(set_project_root, tmp_path):
    common = {
        "issues": [],
        "assessments": {"naming_quality": 90.0},
        "dimension_notes": {
            "naming_quality": {
                "evidence": ["names read as what they do"],
                "issues_preventing_higher_score": "residual generic names",
            }
        },
        "dimension_judgment": {
            "naming_quality": {"dimension_character": "mixed", "score_rationale": "evidence based fixture"}
        },
    }
    without_usage = _write_payload(tmp_path, name="without.json", **common)
    with_usage = _write_payload(
        tmp_path,
        name="with.json",
        runner_usage={"batch": {"model": "claude", "tokens_in": 100}},
        **common,
    )
    config = ReviewImportConfig(
        trusted_assessment_source=True,
        trusted_assessment_label="test",
    )

    without_state = _import_file(
        tmp_path,
        without_usage,
        state_file=tmp_path / "without-state.json",
        config=config,
    )
    with_state = _import_file(
        tmp_path,
        with_usage,
        state_file=tmp_path / "with-state.json",
        config=config,
    )

    def _scores(state: dict) -> dict:
        assessments = state["subjective_assessments"]
        return {
            dimension: entry.get("score")
            for dimension, entry in assessments.items()
        }

    assert _scores(with_state) == _scores(without_state)
    assert with_state["overall_score"] == without_state["overall_score"]
    assert with_state["strict_score"] == without_state["strict_score"]
    assert "runner_usage" in with_state
    assert "runner_usage" not in without_state


def test_validate_import_fails_loud_on_bogus_packet_sha(set_project_root, tmp_path, capsys):
    """E2E-D2: pre-flight must not bless a SHA naming no retained packet."""
    _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py"]}],
    )
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
        packet_sha256="0" * 64,
    )

    with pytest.raises(PacketValidationError):
        do_validate_import(str(payload), _LANG)

    out = capsys.readouterr().out
    assert "validation passed" not in out
    assert not (tmp_path / "state.json").exists()


def test_validate_import_without_packet_identity_still_passes(set_project_root, tmp_path):
    """Genuinely absent identity stays silent honest-unknown, not a failure."""
    payload = _write_payload(
        tmp_path,
        dimension_coverage={"naming_quality": {"files_read": ["src/a.py"]}},
    )

    assert do_validate_import(str(payload), _LANG) is None


def test_bogus_sha_import_preserves_known_coverage_expectations(
    set_project_root, tmp_path
):
    """E2E-D2 repro: good import, then a stray bogus-SHA import must not
    clobber the measured expectations to unknown."""
    packet_sha = _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py", "b.py"]}],
    )
    state_file = tmp_path / "state.json"
    good = _write_payload(
        tmp_path,
        name="good.json",
        dimension_coverage={"naming_quality": {"files_read": ["a.py"]}},
        packet_sha256=packet_sha,
    )
    _import_file(tmp_path, good, state_file=state_file)

    bogus = _write_payload(
        tmp_path,
        name="bogus.json",
        dimension_coverage={"naming_quality": {"files_read": ["src/other.py"]}},
        packet_sha256="0" * 64,
    )
    persisted = _import_file(tmp_path, bogus, state_file=state_file)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_read"] == ["src/other.py"]
    assert naming["expected_evidence_files"] == ["a.py", "b.py"]
    assert naming["files_expected"] == 2


def test_absent_sha_import_preserves_known_coverage_expectations(
    set_project_root, tmp_path
):
    """The absent-identity path is the remaining clobber route: unknown over
    known-good preserves the expectation while updating files_read."""
    packet_sha = _write_retained_packet(
        tmp_path,
        [{"dimensions": ["naming_quality"], "evidence_files": ["a.py", "b.py"]}],
    )
    state_file = tmp_path / "state.json"
    good = _write_payload(
        tmp_path,
        name="good.json",
        dimension_coverage={"naming_quality": {"files_read": ["a.py"]}},
        packet_sha256=packet_sha,
    )
    _import_file(tmp_path, good, state_file=state_file)

    anonymous = _write_payload(
        tmp_path,
        name="anonymous.json",
        dimension_coverage={"naming_quality": {"files_read": ["src/other.py"]}},
    )
    persisted = _import_file(tmp_path, anonymous, state_file=state_file)

    naming = persisted["dimension_coverage"]["naming_quality"]
    assert naming["files_read"] == ["src/other.py"]
    assert naming["expected_evidence_files"] == ["a.py", "b.py"]
    assert naming["files_expected"] == 2
