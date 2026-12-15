"""Import-boundary contract for reviewer-reported coverage and runner usage.

The reviewer payload is untrusted: ``files_read`` paths are kept only when
they are project-relative and resolve inside the project root. There is no
existence check and no file read -- the reviewer self-reports what it read, so
containment is the safety property and a contained typo is accepted (refusing
"a file that does not exist" would turn an honest self-report into a guessing
game about the scanning language's file inventory).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import pytest

from amussis.intelligence.review.importing.coverage import (
    bind_expected_evidence_to_reviewed_packet,
    expected_evidence_from_packet,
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

_TEST_ANCHOR_KEY = b"test-anchor-key-that-is-long-enough-32"


def _write_retained_packet(
    root: Path,
    packet: dict,
    *,
    stamp: str = "20261209_000000_abcd1234",
) -> str:
    """Write *packet* as a retained blind snapshot; return its SHA-256 hex.

    Uses the exact serialization the prepare pipeline persists, because the
    supplied identity is a content address over those bytes: the test harness
    hashes the file it just wrote, the same way prepare hashes what it wrote.
    """
    packet_dir = root / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(packet, indent=2) + "\n").encode("utf-8")
    (packet_dir / f"review_packet_blind_{stamp}.json").write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _naming_batch_packet(*files: str) -> dict:
    return {
        "investigation_batches": [
            {"dimensions": ["naming_quality"], "evidence_files": list(files)}
        ]
    }


def _packet_hmac(data_sha_packet_root: Path, sha_hex: str) -> str:
    """Recompute the operator HMAC over the retained packet named by hash."""
    packet_dir = data_sha_packet_root / ".amussis" / "review_packets"
    for candidate in sorted(packet_dir.glob("review_packet_blind_*.json")):
        data = candidate.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha_hex:
            return hmac.new(_TEST_ANCHOR_KEY, data, hashlib.sha256).hexdigest()
    raise AssertionError("test fixture packet missing")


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


def test_in_project_symlink_alias_canonicalizes_to_the_target_identity(tmp_path):
    """``src/link.py`` naming ``src/real.py`` is one read of one physical file."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "real.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "src" / "link.py").symlink_to(project / "src" / "real.py")

    parsed = _load(
        tmp_path,
        _coverage_payload(["src/link.py", "src/real.py"]),
        project_root=project,
    )

    assert parsed["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/real.py"
    ]


def test_double_slash_and_exact_spelling_dedupe_to_one_read(tmp_path):
    """``src//real.py`` is the same file as ``src/real.py`` -- counted once."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "real.py").write_text("VALUE = 1\n", encoding="utf-8")

    parsed = _load(
        tmp_path,
        _coverage_payload(["src//real.py", "src/real.py"]),
        project_root=project,
    )

    assert parsed["dimension_coverage"]["naming_quality"]["files_read"] == [
        "src/real.py"
    ]


def test_alias_files_read_matches_frozen_packet_evidence(tmp_path):
    """The reviewer spelling the symlink still measures as reading the real file."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "real.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "src" / "link.py").symlink_to(project / "src" / "real.py")
    packet_sha = _write_retained_packet(project, _naming_batch_packet("src/real.py"))

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )
    parsed = _load(
        tmp_path,
        _coverage_payload(["src/link.py"]),
        project_root=project,
    )

    expected_files, _extra = extraction.evidence["naming_quality"]
    reported = parsed["dimension_coverage"]["naming_quality"]["files_read"]
    assert expected_files == ["src/real.py"]
    assert reported == ["src/real.py"]
    assert set(reported) & set(expected_files) == {"src/real.py"}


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

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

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

    files, truncated = expected_evidence_from_packet(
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

    files, _truncated = expected_evidence_from_packet(
        packet, project_root=tmp_path
    ).evidence["naming_quality"]
    packet_files.append("later.py")

    assert files == ["a.py"]


@pytest.mark.parametrize(
    "packet",
    [None, {}, {"investigation_batches": {}}, {"investigation_batches": [5]}],
)
def test_expected_evidence_from_query_degrades_to_empty(packet, tmp_path):
    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)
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

    extraction = expected_evidence_from_packet(packet, project_root=project)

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

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

    assert extraction.evidence == {}
    assert len(extraction.warnings) == 2
    assert any(".." in warning for warning in extraction.warnings)
    assert any("truncated" in warning for warning in extraction.warnings)


def test_reviewed_packet_sha_binds_evidence_to_the_matching_retained_packet(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    payload = {"reviewed_packet": {"packet_sha256": packet_sha}}

    bound = bind_expected_evidence_to_reviewed_packet(
        payload,
        project_root=tmp_path,
    )
    stale = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": "b" * 64}},
        project_root=tmp_path,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)
    assert bound.warnings == []
    assert stale.evidence == {}
    assert "does not match any retained prepared packet" in stale.warnings[0]


def test_superseded_packet_still_joins_its_own_retained_snapshot(tmp_path):
    """Binding is to the exact packet, not the latest: two in-flight packets coexist.

    A reviewer honestly naming packet A must be measured against packet A's
    reading list even when packet B was prepared afterwards -- anything else
    would silently measure against a packet the reviewer never saw.
    """
    sha_a = _write_retained_packet(
        tmp_path, _naming_batch_packet("src/a.py"), stamp="20261209_000000_aaaa0001"
    )
    sha_b = _write_retained_packet(
        tmp_path, _naming_batch_packet("src/b.py"), stamp="20261209_000001_bbbb0002"
    )

    bound_a = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": sha_a}},
        project_root=tmp_path,
    )
    bound_b = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": sha_b}},
        project_root=tmp_path,
    )

    assert sha_a != sha_b
    assert bound_a.evidence["naming_quality"] == (["src/a.py"], 0)
    assert bound_b.evidence["naming_quality"] == (["src/b.py"], 0)


def test_lookup_ignores_packet_bytes_outside_the_retained_packet_dir(tmp_path):
    """A payload-supplied path is never consulted: only the packet dir is scanned."""
    packet = _naming_batch_packet("src/a.py")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    data = (json.dumps(packet, indent=2) + "\n").encode("utf-8")
    smuggled = outside / "review_packet_blind_smuggled.json"
    smuggled.write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()

    extraction = bind_expected_evidence_to_reviewed_packet(
        {
            "reviewed_packet": {"packet_sha256": sha},
            "provenance": {"packet_sha256": sha, "packet_path": str(smuggled)},
        },
        project_root=tmp_path,
    )

    assert extraction.evidence == {}
    assert "does not match any retained prepared packet" in extraction.warnings[0]


def test_matched_but_unparseable_packet_bytes_degrade_to_unknown(tmp_path):
    corrupt = b"{not valid json at all\n"
    packet_dir = tmp_path / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True)
    (packet_dir / "review_packet_blind_20261209_000000_deadbeef.json").write_bytes(
        corrupt
    )
    sha = hashlib.sha256(corrupt).hexdigest()

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": sha}},
        project_root=tmp_path,
    )

    assert extraction.evidence == {}
    assert "not readable packet JSON" in extraction.warnings[0]


def test_provenance_packet_sha_is_reused_for_coverage_binding(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    payload = {"provenance": {"packet_sha256": packet_sha}}

    bound = bind_expected_evidence_to_reviewed_packet(
        payload,
        project_root=tmp_path,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)


def test_correct_sha_and_correct_hmac_join(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    correct_hmac = _packet_hmac(tmp_path, packet_sha)

    for block_name in ("reviewed_packet", "provenance"):
        bound = bind_expected_evidence_to_reviewed_packet(
            {block_name: {"packet_sha256": packet_sha, "packet_hmac": correct_hmac}},
            project_root=tmp_path,
            anchor_key=_TEST_ANCHOR_KEY,
        )
        assert bound.evidence["naming_quality"] == (["src/a.py"], 0), block_name
        assert bound.warnings == []


def test_wrong_valid_format_hmac_never_joins(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))

    mismatched = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha, "packet_hmac": "c" * 64}},
        project_root=tmp_path,
        anchor_key=_TEST_ANCHOR_KEY,
    )

    assert mismatched.evidence == {}
    assert "HMAC does not match" in mismatched.warnings[0]


def test_supplied_hmac_is_unverifiable_without_the_anchor_key(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    correct_hmac = _packet_hmac(tmp_path, packet_sha)

    unverifiable = bind_expected_evidence_to_reviewed_packet(
        {
            "reviewed_packet": {
                "packet_sha256": packet_sha,
                "packet_hmac": correct_hmac,
            }
        },
        project_root=tmp_path,
        anchor_key=None,
    )

    assert unverifiable.evidence == {}
    assert "cannot be verified" in unverifiable.warnings[0]


def test_conflicting_valid_hmacs_degrade_despite_valid_sha(tmp_path):
    """The exact laundering repro: one correct HMAC plus one conflicting valid one.

    Two valid-format HMACs that disagree must never cancel the check into a
    silent pass: the ambiguity degrades to unknown *before* any join, even
    though the SHA-256 is correct and one of the two HMACs verifies.
    """
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    correct_hmac = _packet_hmac(tmp_path, packet_sha)
    other_valid_hmac = "d" * 64

    for first, second in (
        (
            {"packet_sha256": packet_sha, "packet_hmac": correct_hmac},
            {"packet_sha256": packet_sha, "packet_hmac": other_valid_hmac},
        ),
        (
            {"packet_sha256": packet_sha, "packet_hmac": other_valid_hmac},
            {"packet_sha256": packet_sha, "packet_hmac": correct_hmac},
        ),
    ):
        extraction = bind_expected_evidence_to_reviewed_packet(
            {"reviewed_packet": first, "provenance": second},
            project_root=tmp_path,
            anchor_key=_TEST_ANCHOR_KEY,
        )
        assert extraction.evidence == {}
        assert "malformed or ambiguous" in extraction.warnings[0]


def test_agreeing_identity_blocks_join(tmp_path):
    """Both blocks may be present when they agree exactly; nothing is ambiguous."""
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))
    correct_hmac = _packet_hmac(tmp_path, packet_sha)
    identity = {"packet_sha256": packet_sha, "packet_hmac": correct_hmac}

    bound = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": dict(identity), "provenance": dict(identity)},
        project_root=tmp_path,
        anchor_key=_TEST_ANCHOR_KEY,
    )

    assert bound.evidence["naming_quality"] == (["src/a.py"], 0)
    assert bound.warnings == []


def test_malformed_identity_value_degrades_even_with_valid_sha(tmp_path):
    """One malformed optional value must not be ignored when the SHA is valid."""
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))

    malformed_sha = bind_expected_evidence_to_reviewed_packet(
        {
            "reviewed_packet": {"packet_sha256": packet_sha},
            "provenance": {"packet_sha256": "not-a-sha"},
        },
        project_root=tmp_path,
    )
    malformed_hmac = bind_expected_evidence_to_reviewed_packet(
        {
            "reviewed_packet": {"packet_sha256": packet_sha, "packet_hmac": "zz"},
        },
        project_root=tmp_path,
        anchor_key=_TEST_ANCHOR_KEY,
    )

    assert malformed_sha.evidence == {}
    assert "malformed or ambiguous" in malformed_sha.warnings[0]
    assert malformed_hmac.evidence == {}
    assert "malformed or ambiguous" in malformed_hmac.warnings[0]


def test_unbound_or_conflicting_packet_identity_is_unknown_not_false_join(tmp_path):
    packet_sha = _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))

    absent = bind_expected_evidence_to_reviewed_packet(
        {},
        project_root=tmp_path,
    )
    conflicting = bind_expected_evidence_to_reviewed_packet(
        {
            "reviewed_packet": {"packet_sha256": packet_sha},
            "provenance": {"packet_sha256": "e" * 64},
        },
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


def test_packet_evidence_keeps_frozen_spelling_when_file_is_retargeted(tmp_path):
    """The frozen expectation must not follow a post-prepare symlink retarget.

    The packet named ``src/real.py`` while it was a plain file; the file is
    then replaced by a symlink to ``src/other.py``. Re-resolving the
    expectation at import time would move it onto ``other.py`` -- exactly what
    the reviewer who read through the retargeted path then trivially matches,
    fabricating coverage of a file they never read.
    """
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    real = project / "src" / "real.py"
    other = project / "src" / "other.py"
    other.write_text("OTHER = 1\n", encoding="utf-8")
    real.write_text("VALUE = 1\n", encoding="utf-8")
    packet_sha = _write_retained_packet(project, _naming_batch_packet("src/real.py"))
    real.unlink()
    real.symlink_to(other)

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )

    assert extraction.evidence["naming_quality"] == (["src/real.py"], 0)


def test_retargeted_read_and_frozen_expectation_do_not_overlap(tmp_path):
    """End of the chain: the retargeted read measures as zero coverage."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    real = project / "src" / "real.py"
    other = project / "src" / "other.py"
    other.write_text("OTHER = 1\n", encoding="utf-8")
    real.write_text("VALUE = 1\n", encoding="utf-8")
    packet_sha = _write_retained_packet(project, _naming_batch_packet("src/real.py"))
    real.unlink()
    real.symlink_to(other)

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )
    parsed = _load(
        tmp_path,
        _coverage_payload(["src/real.py"]),
        project_root=project,
    )

    expected_files, _extra = extraction.evidence["naming_quality"]
    reported = parsed["dimension_coverage"]["naming_quality"]["files_read"]
    assert expected_files == ["src/real.py"]
    assert reported == ["src/other.py"]
    assert not set(reported) & set(expected_files)


def test_packet_evidence_retargeted_outside_project_still_degrades(tmp_path):
    """Containment is still resolved: an escape-retargeted entry fails closed."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    real = project / "src" / "real.py"
    real.write_text("VALUE = 1\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 1\n", encoding="utf-8")
    packet_sha = _write_retained_packet(project, _naming_batch_packet("src/real.py"))
    real.unlink()
    real.symlink_to(outside)

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )

    assert extraction.evidence == {}
    assert any("naming_quality" in warning for warning in extraction.warnings)


def test_packet_evidence_survives_source_deletion_with_same_contract(tmp_path):
    """A deleted source keeps the frozen lexical identity -- no existence check."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    real = project / "src" / "real.py"
    real.write_text("VALUE = 1\n", encoding="utf-8")
    packet_sha = _write_retained_packet(project, _naming_batch_packet("src/real.py"))
    real.unlink()

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )

    assert extraction.evidence["naming_quality"] == (["src/real.py"], 0)


def test_packet_evidence_double_slash_collapses_without_following_aliases(tmp_path):
    """Lexical normalization covers separators only, never symlink targets."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    real = project / "src" / "real.py"
    link = project / "src" / "link.py"
    real.write_text("VALUE = 1\n", encoding="utf-8")
    link.symlink_to(real)
    packet_sha = _write_retained_packet(
        project, _naming_batch_packet("src//real.py", "src/link.py")
    )

    extraction = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": packet_sha}},
        project_root=project,
    )

    files, _extra = extraction.evidence["naming_quality"]
    # ``src//real.py`` collapses to ``src/real.py``; the packet's own
    # ``src/link.py`` spelling persists verbatim -- a packet that names the
    # symlink means the symlink, and dedupe applies per lexical identity.
    assert files == ["src/real.py", "src/link.py"]


def test_bind_bogus_sha_is_identity_failed_but_absent_sha_is_not(tmp_path):
    """A supplied SHA naming no retained packet is a binding failure, while a
    genuinely absent identity stays silent honest-unknown."""
    _write_retained_packet(tmp_path, _naming_batch_packet("src/a.py"))

    bogus = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": "0" * 64}},
        project_root=tmp_path,
    )
    assert bogus.evidence == {}
    assert bogus.identity_failed is True
    assert "does not match any retained prepared packet" in bogus.warnings[0]

    absent = bind_expected_evidence_to_reviewed_packet({}, project_root=tmp_path)
    assert absent.evidence == {}
    assert absent.warnings == []
    assert absent.identity_failed is False


def test_bind_malformed_sha_is_identity_failed(tmp_path):
    malformed = bind_expected_evidence_to_reviewed_packet(
        {"reviewed_packet": {"packet_sha256": "not-a-sha"}},
        project_root=tmp_path,
    )
    assert malformed.evidence == {}
    assert malformed.identity_failed is True
    assert "malformed or ambiguous" in malformed.warnings[0]


def test_persist_unknown_expected_preserves_known_expectation():
    """Additive-unknown must not clobber known-good: an import whose
    join failed still updates files_read/timestamps, but the previously
    measured expectation survives."""
    state: dict = {
        "scan_count": 3,
        "dimension_coverage": {
            "naming_quality": {
                "files_read": ["src/old.py"],
                "expected_evidence_files": ["a.py", "b.py"],
                "files_expected": 5,
                "self_reported": True,
                "imported_at": "earlier",
                "reviewed_scan_count": 3,
            }
        },
    }

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["src/new.py"]}},
        {},
        {},
        utc_now_fn=lambda: "now",
    )

    entry = state["dimension_coverage"]["naming_quality"]
    assert entry["files_read"] == ["src/new.py"]
    assert entry["imported_at"] == "now"
    assert entry["expected_evidence_files"] == ["a.py", "b.py"]
    assert entry["files_expected"] == 5


def test_persist_unknown_expected_preserves_legacy_known_count_without_list():
    """Legacy entries may carry a known count with no persisted list; an
    unknown join must not downgrade that count to null either."""
    state: dict = {
        "scan_count": 0,
        "dimension_coverage": {
            "naming_quality": {"files_read": ["old.py"], "files_expected": 3}
        },
    }

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["new.py"]}},
        {},
        {},
        utc_now_fn=lambda: "now",
    )

    entry = state["dimension_coverage"]["naming_quality"]
    assert entry["files_expected"] == 3
    assert entry["expected_evidence_files"] == []


def test_persist_known_zero_expected_replaces_known_expectation():
    """A joined zero is knowledge, not unknown: it replaces a prior count."""
    state: dict = {
        "scan_count": 0,
        "dimension_coverage": {
            "naming_quality": {
                "files_read": ["old.py"],
                "expected_evidence_files": ["a.py"],
                "files_expected": 1,
            }
        },
    }

    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["new.py"]}},
        {},
        {"naming_quality": ([], 0)},
        utc_now_fn=lambda: "now",
    )

    entry = state["dimension_coverage"]["naming_quality"]
    assert entry["files_expected"] == 0
    assert entry["expected_evidence_files"] == []


def test_merged_family_batch_fans_out_by_dimension_not_family(tmp_path):
    """Per-dimension evidence joins by dimension, never by family/first dim."""
    packet = {
        "investigation_batches": [
            {
                "name": "abstractions",
                "dimensions": [
                    "type_safety",
                    "logic_clarity",
                    "dependency_health",
                    "contract_coherence",
                ],
                "evidence_collector": "abstractions",
                "evidence_by_dimension": {
                    "type_safety": ["src/a.py"],
                    "logic_clarity": ["src/a.py", "src/b.py"],
                    "dependency_health": ["src/d.py"],
                    "contract_coherence": ["../escape.py"],
                },
                "evidence_truncated_by_dimension": {"type_safety": 2},
                "evidence_error_by_dimension": {
                    "dependency_health": "RuntimeError: boom"
                },
            }
        ]
    }

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

    assert extraction.evidence == {
        "type_safety": (["src/a.py"], 2),
        "logic_clarity": (["src/a.py", "src/b.py"], 0),
    }
    assert "abstractions" not in extraction.evidence
    assert "dependency_health" not in extraction.evidence
    assert "contract_coherence" not in extraction.evidence
    assert len(extraction.warnings) == 1
    assert "contract_coherence" in extraction.warnings[0]


def test_merged_batch_bad_truncation_drops_only_that_dimension(tmp_path):
    packet = {
        "investigation_batches": [
            {
                "name": "abstractions",
                "dimensions": ["type_safety", "logic_clarity"],
                "evidence_by_dimension": {
                    "type_safety": ["src/a.py"],
                    "logic_clarity": ["src/b.py"],
                },
                "evidence_truncated_by_dimension": {
                    "type_safety": -1,
                    "logic_clarity": 3,
                },
            }
        ]
    }

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

    assert extraction.evidence == {"logic_clarity": (["src/b.py"], 3)}
    assert len(extraction.warnings) == 1
    assert "type_safety" in extraction.warnings[0]
    assert "truncated" in extraction.warnings[0]


def test_repeated_dimension_batches_union_without_collapsing(tmp_path):
    """Chunk batches for one dimension join as a union, never overwritten."""
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["type_safety"],
                "evidence_files": ["src/a.py"],
                "evidence_files_truncated": 1,
            },
            {
                "dimensions": ["type_safety"],
                "evidence_files": ["src/b.py"],
                "evidence_files_truncated": 2,
            },
        ]
    }

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

    assert extraction.evidence == {"type_safety": (["src/a.py", "src/b.py"], 3)}
    assert extraction.warnings == []


def test_invalid_later_chunk_keeps_previously_joined_expectation(tmp_path):
    """A bad chunk drops its own join; the earlier good chunk still counts."""
    packet = {
        "investigation_batches": [
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": ["src/a.py"],
            },
            {
                "dimensions": ["logic_clarity"],
                "evidence_files": ["src/b.py"],
                "evidence_files_truncated": -1,
            },
        ]
    }

    extraction = expected_evidence_from_packet(packet, project_root=tmp_path)

    assert extraction.evidence == {"logic_clarity": (["src/a.py"], 0)}
    assert len(extraction.warnings) == 1
    assert "logic_clarity" in extraction.warnings[0]
    assert "keeping the previously joined expectation" in extraction.warnings[0]
