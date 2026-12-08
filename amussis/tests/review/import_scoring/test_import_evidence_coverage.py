"""Import-boundary contract for reviewer-reported coverage and runner usage.

The reviewer payload is untrusted: ``files_read`` paths are kept only when
they are project-relative and resolve inside the project root. There is no
existence check and no file read -- the reviewer self-reports what it read, so
containment is the safety property and a contained typo is accepted (refusing
"a file that does not exist" would turn an honest self-report into a guessing
game about the scanning language's file inventory).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.intelligence.review.importing.coverage import (
    bind_expected_evidence_to_reviewed_packet,
    expected_evidence_from_query,
    persist_coverage_and_usage,
    validate_runner_usage,
)
from amussis.intelligence.review.importing.parse import (
    ImportParseOptions,
    ImportPayloadLoadError,
    load_import_issues_data,
)


def _load(
    tmp_path: Path,
    payload: dict,
    *,
    allow_partial: bool = False,
    lang_name: str | None = "python",
    project_root: Path | None = None,
) -> dict:
    payload_path = tmp_path / "payload.json"
    payload_path.write_text(json.dumps(payload))
    return load_import_issues_data(
        str(payload_path),
        options=ImportParseOptions(
            lang_name=lang_name,
            allow_partial=allow_partial,
            project_root=project_root or tmp_path,
        ),
    )


def _coverage_payload(files_read: list) -> dict:
    return {
        "issues": [],
        "dimension_coverage": {"naming_quality": {"files_read": files_read}},
    }


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "../outside.py",
        "/etc/passwd",
        "C:/Windows/system.ini",
        "C:relative-drive.py",
        "pkg/./module.py",
        "pkg/../module.py",
        "",
        "   ",
    ],
)
def test_unsafe_file_path_is_fatal_in_strict_mode(tmp_path, unsafe_path):
    """Every escape spelling refuses the whole payload without --allow-partial."""
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, _coverage_payload([unsafe_path, "src/ok.py"]))

    message = str(exc_info.value)
    assert "dimension_coverage/runner_usage validation failed" in message
    assert "files_read[0]" in message


@pytest.mark.parametrize(
    "unsafe_path",
    ["../outside.py", "/etc/passwd", "pkg/./module.py", "", "   "],
)
def test_partial_mode_drops_only_the_unsafe_file_entry(tmp_path, unsafe_path):
    """Valid paths survive; each unsafe entry is dropped with a warning."""
    parsed = _load(
        tmp_path,
        _coverage_payload([unsafe_path, "src/ok.py"]),
        allow_partial=True,
    )

    assert parsed["dimension_coverage"] == {
        "naming_quality": {"files_read": ["src/ok.py"]}
    }
    assert any("files_read[0]" in warning for warning in parsed["_coverage_warnings"])


def test_symlink_escape_is_refused(tmp_path):
    """A contained path that resolves outside the root is an escape."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("secret\n")
    (project / "src" / "link.py").symlink_to(outside)

    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            _coverage_payload(["src/link.py"]),
            project_root=project,
        )

    assert "resolves outside the project root" in str(exc_info.value)

    parsed = _load(
        tmp_path,
        _coverage_payload(["src/link.py"]),
        allow_partial=True,
        project_root=project,
    )
    assert parsed["dimension_coverage"] == {"naming_quality": {"files_read": []}}


def test_non_existent_but_contained_paths_are_accepted(tmp_path):
    """Containment is the safety property; existence is not.

    The engine never reads these paths, and the reviewer may legitimately report
    a file that was renamed or unavailable on this machine. A contained typo is
    therefore indistinguishable from an honest self-report and is accepted.
    """
    files = ["src/does_not_exist.py", "totally made up thing.py"]

    parsed = _load(tmp_path, _coverage_payload(files))

    assert parsed["dimension_coverage"]["naming_quality"]["files_read"] == files


def test_backslashes_are_normalized_and_duplicates_deduped(tmp_path):
    parsed = _load(
        tmp_path,
        _coverage_payload(
            ["src/a.py", "src/a.py", " src\\nested\\a.py ", "src\\a.py"]
        ),
    )

    assert parsed["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/a.py",
        "src/nested/a.py",
    ]


def test_unknown_dimension_is_fatal_in_strict_mode(tmp_path):
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {
                "issues": [],
                "dimension_coverage": {
                    "not_a_dimension": {"files_read": ["src/a.py"]},
                },
            },
        )

    message = str(exc_info.value)
    assert "'not_a_dimension'" in message
    assert "naming_quality" in message


def test_unknown_dimension_is_dropped_in_partial_mode(tmp_path):
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "dimension_coverage": {
                "not_a_dimension": {"files_read": ["src/a.py"]},
            },
        },
        allow_partial=True,
    )

    assert parsed["dimension_coverage"] == {}
    assert any("not_a_dimension" in warning for warning in parsed["_coverage_warnings"])


def test_dimension_whitelist_is_skipped_without_a_language(tmp_path):
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "dimension_coverage": {
                "not_a_dimension": {"files_read": ["src/a.py"]},
            },
        },
        lang_name=None,
    )

    assert parsed["dimension_coverage"] == {
        "not_a_dimension": {"files_read": ["src/a.py"]}
    }


def test_colliding_dimension_spellings_are_fatal_in_strict_mode(tmp_path):
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(
            tmp_path,
            {
                "issues": [],
                "dimension_coverage": {
                    "naming-quality": {"files_read": ["src/a.py"]},
                    "naming_quality": {"files_read": ["src/b.py"]},
                },
            },
        )

    assert "multiple spellings" in str(exc_info.value)


def test_collision_partial_mode_keeps_first_spelling(tmp_path):
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "dimension_coverage": {
                "naming-quality": {"files_read": ["src/a.py"]},
                "naming_quality": {"files_read": ["src/b.py"]},
            },
        },
        allow_partial=True,
    )

    assert parsed["dimension_coverage"] == {
        "naming_quality": {"files_read": ["src/a.py"]}
    }
    assert any("multiple spellings" in warning for warning in parsed["_coverage_warnings"])


@pytest.mark.parametrize("entry", [5, "text", ["src/a.py"], None])
def test_dimension_entry_must_be_an_object(tmp_path, entry):
    with pytest.raises(ImportPayloadLoadError):
        _load(
            tmp_path,
            {"issues": [], "dimension_coverage": {"naming_quality": entry}},
        )

    parsed = _load(
        tmp_path,
        {"issues": [], "dimension_coverage": {"naming_quality": entry}},
        allow_partial=True,
    )
    assert parsed["dimension_coverage"] == {}
    assert parsed["_coverage_warnings"]


@pytest.mark.parametrize("files_read", ["src/a.py", {}, 5, None])
def test_files_read_must_be_a_list(tmp_path, files_read):
    with pytest.raises(ImportPayloadLoadError):
        _load(
            tmp_path,
            {
                "issues": [],
                "dimension_coverage": {
                    "naming_quality": {"files_read": files_read},
                },
            },
        )

    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "dimension_coverage": {
                "naming_quality": {"files_read": files_read},
            },
        },
        allow_partial=True,
    )
    assert parsed["dimension_coverage"] == {}


def test_non_string_file_entry_is_dropped_in_partial_mode(tmp_path):
    parsed = _load(
        tmp_path,
        _coverage_payload([123, "src/ok.py"]),
        allow_partial=True,
    )

    assert parsed["dimension_coverage"] == {
        "naming_quality": {"files_read": ["src/ok.py"]}
    }
    assert any("must be a string" in warning for warning in parsed["_coverage_warnings"])


@pytest.mark.parametrize("top_level", [[], "text", 5, True])
def test_evidence_mapping_wrong_top_level_shape_is_hard_error_in_both_modes(
    tmp_path, top_level
):
    payload = {"issues": [], "dimension_coverage": top_level}
    with pytest.raises(ImportPayloadLoadError) as strict_exc:
        _load(tmp_path, payload)
    assert "dimension_coverage must be an object" in str(strict_exc.value)

    with pytest.raises(ImportPayloadLoadError) as partial_exc:
        _load(tmp_path, payload, allow_partial=True)
    assert "dimension_coverage must be an object" in str(partial_exc.value)


def test_runner_usage_known_keys_are_typed_and_unknown_keys_dropped(tmp_path):
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "runner_usage": {
                "Naming batch": {
                    "model": "claude",
                    "tokens_in": 10,
                    "tokens_out": 20,
                    "wall_seconds": 1.5,
                    "unknown_metric": "drop me",
                }
            },
        },
    )

    assert parsed["runner_usage"] == {
        "Naming batch": {
            "model": "claude",
            "tokens_in": 10,
            "tokens_out": 20,
            "wall_seconds": 1.5,
        }
    }


def test_empty_runner_usage_object_is_legal(tmp_path):
    parsed = _load(
        tmp_path,
        {"issues": [], "runner_usage": {"Full Codebase Sweep": {}}},
    )

    assert parsed["runner_usage"] == {"Full Codebase Sweep": {}}


@pytest.mark.parametrize(
    "entry",
    [
        {"model": 5},
        {"tokens_in": "10"},
        {"tokens_in": True},
        {"tokens_in": -1},
        {"tokens_out": 1.5},
        {"wall_seconds": "1.5"},
        {"wall_seconds": -0.1},
        {"wall_seconds": float("nan")},
        {"wall_seconds": float("inf")},
    ],
)
def test_runner_usage_wrong_known_key_is_fatal_in_strict_mode(tmp_path, entry):
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, {"issues": [], "runner_usage": {"batch": entry}})

    parsed = _load(
        tmp_path,
        {"issues": [], "runner_usage": {"batch": entry}},
        allow_partial=True,
    )
    assert parsed["runner_usage"] == {}
    assert parsed["_coverage_warnings"]


def test_runner_usage_entry_must_be_an_object(tmp_path):
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, {"issues": [], "runner_usage": {"batch": [1]}})

    parsed = _load(
        tmp_path,
        {"issues": [], "runner_usage": {"batch": [1]}},
        allow_partial=True,
    )
    assert parsed["runner_usage"] == {}


def test_runner_usage_wrong_top_level_shape_is_hard_error_in_both_modes(tmp_path):
    payload = {"issues": [], "runner_usage": []}
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, payload)
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, payload, allow_partial=True)


def test_validate_runner_usage_rejects_non_finite_numbers_directly():
    cleaned, problems = validate_runner_usage(
        {"batch": {"wall_seconds": float("nan")}}
    )

    assert cleaned == {}
    assert any("finite" in problem for problem in problems)


def test_expected_evidence_from_query_joins_single_dimension_batches(tmp_path):
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["a.py", "b.py"],
                "evidence_files_truncated": 3,
            },
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": [],
                "evidence_collector_error": "RuntimeError: boom",
            },
            {"dimensions": ["type_safety"]},
            {
                "dimensions": ["design_coherence", "naming_quality"],
                "evidence_files": ["sweep.py"],
            },
            {"dimensions": ["Logic Clarity"], "evidence_files": ["c.py"]},
        ]
    }

    extraction = expected_evidence_from_query(packet, project_root=tmp_path)

    assert extraction.warnings == []
    evidence = extraction.evidence

    assert evidence["naming_quality"] == (["a.py", "b.py"], 3)
    assert evidence["logic_clarity"] == (["c.py"], 0)
    assert "design_coherence" not in evidence
    assert "type_safety" not in evidence


def test_expected_evidence_count_invariant_holds(tmp_path):
    """Ratio inputs stay consistent: listed + truncated == expected total."""
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["a.py", "b.py"],
                "evidence_files_truncated": 3,
            }
        ]
    }

    files, truncated = expected_evidence_from_query(
        packet, project_root=tmp_path
    ).evidence["naming_quality"]

    assert len(files) + truncated == 5


def test_expected_evidence_from_query_copies_the_packet_list(tmp_path):
    packet_files = ["a.py"]
    packet = {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": packet_files}
        ]
    }

    files, _truncated = expected_evidence_from_query(
        packet, project_root=tmp_path
    ).evidence["naming_quality"]
    packet_files.append("later.py")

    assert files == ["a.py"]


@pytest.mark.parametrize(
    "packet",
    [None, {}, {"investigation_batches": {}}, {"investigation_batches": [5]}],
)
def test_expected_evidence_from_query_degrades_to_empty(packet, tmp_path):
    extraction = expected_evidence_from_query(packet, project_root=tmp_path)
    assert extraction.evidence == {}
    assert extraction.warnings == []

def test_expected_evidence_unsafe_packet_paths_degrade_only_that_dimension(tmp_path):
    """A broken trusted-packet list is unknown for its dimension, never persisted."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("secret\n", encoding="utf-8")
    (project / "src" / "link.py").symlink_to(outside)
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["src/link.py", "src/valid.py"],
            },
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": ["src/valid.py"],
            },
        ]
    }

    extraction = expected_evidence_from_query(packet, project_root=project)

    assert "naming_quality" not in extraction.evidence
    assert extraction.evidence["logic_clarity"] == (["src/valid.py"], 0)
    assert len(extraction.warnings) == 1
    assert "naming_quality" in extraction.warnings[0]
    assert "resolves outside the project root" in extraction.warnings[0]


def test_expected_evidence_traversal_and_bad_truncation_are_not_persisted(tmp_path):
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["naming_quality"],
                "evidence_files": ["../outside.py"],
            },
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": ["src/a.py"],
                "evidence_files_truncated": -1,
            },
        ]
    }

    extraction = expected_evidence_from_query(packet, project_root=tmp_path)

    assert extraction.evidence == {}
    assert len(extraction.warnings) == 2
    assert any(".." in warning for warning in extraction.warnings)
    assert any("truncated" in warning for warning in extraction.warnings)


def test_reviewed_packet_sha_binds_expected_evidence_to_current_query(tmp_path):
    packet = {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": ["src/a.py"]}
        ]
    }
    packet_sha = "a" * 64
    payload = {"reviewed_packet": {"packet_sha256": packet_sha}}

    bound = bind_expected_evidence_to_reviewed_packet(
        packet,
        payload,
        current_packet_sha256=packet_sha,
        project_root=tmp_path,
    )
    stale = bind_expected_evidence_to_reviewed_packet(
        packet,
        payload,
        current_packet_sha256="b" * 64,
        project_root=tmp_path,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)
    assert bound.warnings == []
    assert stale.evidence == {}
    assert "does not match" in stale.warnings[0]


def test_provenance_packet_sha_is_reused_for_coverage_binding(tmp_path):
    packet_sha = "c" * 64
    packet = {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": ["src/a.py"]}
        ]
    }
    payload = {"provenance": {"packet_sha256": packet_sha}}

    bound = bind_expected_evidence_to_reviewed_packet(
        packet,
        payload,
        current_packet_sha256=packet_sha,
        project_root=tmp_path,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)

def test_supplied_packet_hmac_must_match_current_packet_when_present(tmp_path):
    packet = {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": ["src/a.py"]}
        ]
    }
    packet_sha = "a" * 64
    packet_hmac = "b" * 64
    payload = {
        "reviewed_packet": {
            "packet_sha256": packet_sha,
            "packet_hmac": packet_hmac,
        }
    }

    bound = bind_expected_evidence_to_reviewed_packet(
        packet,
        payload,
        current_packet_sha256=packet_sha,
        current_packet_hmac=packet_hmac,
        project_root=tmp_path,
    )
    mismatched = bind_expected_evidence_to_reviewed_packet(
        packet,
        payload,
        current_packet_sha256=packet_sha,
        current_packet_hmac="c" * 64,
        project_root=tmp_path,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)
    assert mismatched.evidence == {}
    assert "HMAC does not match" in mismatched.warnings[0]


def test_unbound_or_conflicting_packet_identity_is_unknown_not_false_join(tmp_path):
    packet = {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": ["src/a.py"]}
        ]
    }
    current_sha = "d" * 64

    absent = bind_expected_evidence_to_reviewed_packet(
        packet,
        {},
        current_packet_sha256=current_sha,
        project_root=tmp_path,
    )
    conflicting = bind_expected_evidence_to_reviewed_packet(
        packet,
        {
            "reviewed_packet": {"packet_sha256": current_sha},
            "provenance": {"packet_sha256": "e" * 64},
        },
        current_packet_sha256=current_sha,
        project_root=tmp_path,
    )

    assert absent.evidence == {}
    assert absent.warnings == []
    assert conflicting.evidence == {}
    assert "malformed or ambiguous" in conflicting.warnings[0]


def test_partial_duplicate_canonical_dimension_can_use_later_valid_entry(tmp_path):
    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "dimension_coverage": {
                "naming-quality": "not-an-object",
                "naming_quality": {"files_read": ["src/b.py"]},
            },
        },
        allow_partial=True,
    )

    assert parsed["dimension_coverage"] == {
        "naming_quality": {"files_read": ["src/b.py"]}
    }
    assert any(
        "entry must be an object" in warning
        for warning in parsed["_coverage_warnings"]
    )


def test_reviewed_packet_object_is_part_of_normalized_payload(tmp_path):
    packet_sha = "f" * 64

    parsed = _load(
        tmp_path,
        {
            "issues": [],
            "reviewed_packet": {"packet_sha256": packet_sha},
        },
    )

    assert parsed["reviewed_packet"] == {"packet_sha256": packet_sha}


def test_persist_writes_declared_shape_and_unknown_expected_is_null():
    state: dict = {"scan_count": 4}

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["src/a.py"]}},
        {"batch": {"model": "m", "tokens_in": 1}},
        {},
        utc_now_fn=lambda: "2026-12-08T00:00:00+00:00",
    )

    assert state["dimension_coverage"] == {
        "naming_quality": {
            "files_read": ["src/a.py"],
            "expected_evidence_files": [],
            "files_expected": None,
            "self_reported": True,
            "imported_at": "2026-12-08T00:00:00+00:00",
            "reviewed_scan_count": 4,
        }
    }
    assert state["runner_usage"] == {
        "batch": {
            "model": "m",
            "tokens_in": 1,
            "imported_at": "2026-12-08T00:00:00+00:00",
        }
    }


def test_persist_overwrites_only_imported_dimensions_and_keys():
    state: dict = {
        "scan_count": 2,
        "dimension_coverage": {
            "naming_quality": {"files_read": ["old.py"], "files_expected": 1},
            "logic_clarity": {"files_read": ["keep.py"], "files_expected": 9},
        },
        "runner_usage": {"keep-batch": {"model": "old"}},
    }

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["new.py"]}},
        {"new-batch": {"model": "new"}},
        {"naming_quality": (["new.py"], 6)},
        utc_now_fn=lambda: "now",
    )

    assert state["dimension_coverage"]["naming_quality"] == {
        "files_read": ["new.py"],
        "expected_evidence_files": ["new.py"],
        "files_expected": 7,
        "self_reported": True,
        "imported_at": "now",
        "reviewed_scan_count": 2,
    }
    assert state["dimension_coverage"]["logic_clarity"]["files_read"] == ["keep.py"]
    assert state["runner_usage"]["keep-batch"] == {"model": "old"}
    assert state["runner_usage"]["new-batch"]["model"] == "new"


def test_persist_empty_import_creates_no_state_keys():
    state: dict = {"scan_count": 0}

    persist_coverage_and_usage(
        state,
        {},
        {},
        {},
        utc_now_fn=lambda: "now",
    )

    assert "dimension_coverage" not in state
    assert "runner_usage" not in state


def test_persist_replaces_wrong_shaped_store():
    state: dict = {"scan_count": 0, "dimension_coverage": [], "runner_usage": 5}

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": []}},
        {"batch": {}},
        {"naming_quality": ([], 0)},
        utc_now_fn=lambda: "now",
    )

    assert state["dimension_coverage"]["naming_quality"]["files_expected"] == 0
    assert state["runner_usage"] == {"batch": {"imported_at": "now"}}


def test_persist_copies_expected_evidence_and_keeps_count_invariant():
    """Coverage display is self-contained: list copied, count consistent."""
    state: dict = {"scan_count": 1}
    packet_list = ["a.py", "b.py"]

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["a.py"]}},
        {},
        {"naming_quality": (packet_list, 3)},
        utc_now_fn=lambda: "now",
    )

    entry = state["dimension_coverage"]["naming_quality"]
    assert entry["expected_evidence_files"] == ["a.py", "b.py"]
    assert entry["files_expected"] == 5
    assert len(entry["expected_evidence_files"]) + 3 == entry["files_expected"]
    packet_list.append("later.py")
    assert entry["expected_evidence_files"] == ["a.py", "b.py"]


def test_persist_unknown_expected_records_empty_list_and_null():
    state: dict = {"scan_count": 0}

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["src/a.py"]}},
        {},
        {"logic_clarity": (["other.py"], 0)},
        utc_now_fn=lambda: "now",
    )

    entry = state["dimension_coverage"]["naming_quality"]
    assert entry["expected_evidence_files"] == []
    assert entry["files_expected"] is None
