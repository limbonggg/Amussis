"""Behaviour-equivalence pins for the merge-time precomputation.

The merge pass compiles exclusion patterns once per pass, memoises file
existence probes per pass, and looks legacy merge links up in an incremental
index instead of scanning every primary. Every test here pins an observable
outcome the precomputation must not change; none asserts on timing.
"""

from __future__ import annotations

import pytest

from amussis.base.discovery.file_paths import matches_exclusion
from amussis.engine._state.merge_issues import (
    _ExclusionSet,
    upsert_issues,
    verify_disappeared,
)

NOW = "2026-01-01T00:00:00Z"

_PATTERNS = [
    "vendor",
    "vendor/",
    "./vendor",
    "/vendor",
    "src/vendor",
    "build/**",
    "*.pyc",
    "src/*.py",
    "node_modules",
    "",
    "./",
    "deep/**/x",
]

_PATHS = [
    "vendor/lib.py",
    "src/vendor/lib.py",
    "src/main.py",
    "vendor",
    "src/a.py",
    "build/out/app.js",
    "./vendor/x.py",
    "",
    "deep/x",
    "deep/a/b/x",
    "lib/src/vendor/x.py",
    "cache/mod.pyc",
]


def _mechanical(issue_id: str, file: str, status: str = "open", **extra) -> dict:
    payload = {
        "id": issue_id,
        "detector": "ruff",
        "file": file,
        "status": status,
        "tier": 1,
        "confidence": 1.0,
        "summary": f"summary for {issue_id}",
        "detail": {},
        "kind": "mechanical_defect",
        "origin": "scan",
    }
    payload.update(extra)
    return payload


@pytest.mark.parametrize("pattern", _PATTERNS)
@pytest.mark.parametrize("path", _PATHS)
def test_exclusion_set_matches_reference_per_pattern(pattern, path):
    """The precompiled matcher agrees with ``matches_exclusion`` for one pattern."""
    assert _ExclusionSet((pattern,)).matches(path) is matches_exclusion(path, pattern)


@pytest.mark.parametrize("path", _PATHS)
def test_exclusion_set_matches_reference_for_pattern_tuple(path):
    """The tuple form agrees with the per-pattern ``any`` chain the merge used."""
    reference = any(matches_exclusion(path, pattern) for pattern in _PATTERNS)
    assert _ExclusionSet(tuple(_PATTERNS)).matches(path) is reference


def test_exclusion_set_empty_and_unusable_patterns_never_match():
    assert _ExclusionSet(()).matches("vendor/lib.py") is False
    assert _ExclusionSet(("", "./")).matches("vendor/lib.py") is False


def test_verify_disappeared_excluded_open_issue_resolves_scan_excluded():
    existing = {
        "i1": _mechanical("i1", "vendor/lib.py"),
        "i2": _mechanical("i2", "src/main.py"),
    }
    resolved, _, _, changed = verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
    )
    assert resolved == 1
    assert existing["i1"]["status"] == "auto_resolved"
    assert existing["i1"]["resolution_kind"] == "scan_excluded"
    assert existing["i2"]["status"] == "open"
    assert changed == {"ruff"}


def test_verify_disappeared_attested_exclusion_promotes_kind():
    existing = {"i1": _mechanical("i1", "vendor/lib.py")}
    verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
        attested_excludes=("vendor",),
    )
    assert existing["i1"]["resolution_kind"] == "excluded"


def test_verify_disappeared_fixed_record_in_excluded_file_gains_no_verification():
    """The second exclusion guard must still block scan_verified for non-open rows."""
    existing = {
        "i1": _mechanical("i1", "vendor/lib.py", status="fixed"),
    }
    verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
        confirmed_detectors={"ruff"},
    )
    attestation = existing["i1"].get("resolution_attestation") or {}
    assert attestation.get("scan_verified") is not True


def test_verify_disappeared_import_only_open_issue_is_exempt_from_second_guard():
    """Contract (updated pin): import-origin OPEN rows are exempt at
    BOTH exclusion guards — a scan-time exclusion must not auto-resolve
    user-held review work. This test previously pinned the defective
    second-guard stamp; the mechanical control below still stamps.
    """
    existing = {
        "i1": _mechanical("i1", "vendor/lib.py", origin="review_import"),
    }
    verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
    )
    assert existing["i1"]["status"] == "open"
    assert existing["i1"].get("resolution_kind") is None

    mechanical = {"i2": _mechanical("i2", "vendor/lib.py")}
    verify_disappeared(
        mechanical,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
    )
    assert mechanical["i2"]["status"] == "auto_resolved"
    assert mechanical["i2"]["resolution_kind"] == "scan_excluded"


def test_existence_probe_resolves_each_issue_sharing_a_deleted_file(tmp_path):
    """Several findings in one gone file all resolve, memoisation or not."""
    existing = {
        "i1": _mechanical("i1", "gone.py"),
        "i2": _mechanical("i2", "gone.py"),
    }
    resolved, _, _, _ = verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        project_root=str(tmp_path),
    )
    assert resolved == 2
    assert all(
        existing[issue_id]["resolution_kind"] == "file_deleted"
        for issue_id in ("i1", "i2")
    )


def test_existence_probe_is_repeated_for_the_next_pass(tmp_path):
    """The probe cache must not leak across passes: a file deleted after the
    first pass is still detected by the second."""
    target = tmp_path / "a.py"
    target.write_text("x = 1\n", encoding="utf-8")
    existing = {"i1": _mechanical("i1", "a.py")}
    kwargs = dict(lang=None, scan_path=".", project_root=str(tmp_path))
    first, _, _, _ = verify_disappeared(existing, set(), {"ruff"}, NOW, **kwargs)
    assert first == 0
    assert existing["i1"]["status"] == "open"

    target.unlink()
    second, _, _, _ = verify_disappeared(existing, set(), {"ruff"}, NOW, **kwargs)
    assert second == 1
    assert existing["i1"]["resolution_kind"] == "file_deleted"


def test_verify_disappeared_exclusion_precedes_narrowed_scope_for_open_issue():
    existing = {"i1": _mechanical("i1", "vendor/lib.py")}
    resolved, _, out_of_scope, changed = verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path="src",
        exclude=("vendor",),
    )
    record = existing["i1"]
    assert resolved == 1
    assert out_of_scope == 0
    assert changed == {"ruff"}
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_excluded"


def test_verify_disappeared_scoped_files_gate_precedes_every_branch(tmp_path):
    existing = {
        "i1": _mechanical("i1", "vendor/lib.py"),
        "i2": _mechanical("i2", "gone.py"),
        "i3": _mechanical("i3", "src/a.py", status="fixed"),
    }
    original = {key: dict(record) for key, record in existing.items()}
    resolved, skipped, out_of_scope, changed = verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        exclude=("vendor",),
        project_root=str(tmp_path),
        confirmed_detectors={"ruff"},
        scoped_files=frozenset({"other.py"}),
    )
    assert (resolved, skipped, out_of_scope, changed) == (0, 0, 0, set())
    assert existing == original


def test_verify_disappeared_keeps_blank_detector_out_of_scan_absent():
    blank_open = {"i1": _mechanical("i1", "src/a.py", detector="")}
    resolved, _, _, changed = verify_disappeared(
        blank_open,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        confirmed_detectors={"unknown"},
    )
    assert (resolved, changed) == (0, set())
    assert blank_open["i1"]["status"] == "open"

    blank_fixed = {"i2": _mechanical("i2", "src/a.py", detector="", status="fixed")}
    resolved, _, _, changed = verify_disappeared(
        blank_fixed,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        confirmed_detectors={"unknown"},
    )
    assert (resolved, changed) == (1, {"unknown"})
    assert blank_fixed["i2"]["resolution_kind"] == "scan_corroborated"

    literal_unknown = {
        "i3": _mechanical("i3", "src/a.py", detector="unknown"),
    }
    resolved, _, _, changed = verify_disappeared(
        literal_unknown,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path=".",
        confirmed_detectors={"unknown"},
    )
    assert (resolved, changed) == (1, {"unknown"})
    assert literal_unknown["i3"]["resolution_kind"] == "scan_absent"


def test_upsert_honours_legacy_merged_from_link():
    existing = {
        "dup1": _mechanical(
            "dup1",
            "src/a.py",
            status="auto_resolved",
            resolution_attestation={"kind": "issue_merge"},
        ),
        "pri1": _mechanical("pri1", "src/a.py", detail={"merged_from": ["dup1"]}),
    }
    current = [_mechanical("dup1", "src/a.py")]
    _, _, reopened, _, _, _ = upsert_issues(existing, current, [], NOW, lang=None)
    assert reopened == 0
    assert existing["dup1"]["status"] == "auto_resolved"


def test_upsert_reopens_merged_duplicate_without_claimant():
    existing = {
        "dup1": _mechanical(
            "dup1",
            "src/a.py",
            status="auto_resolved",
            resolution_attestation={"kind": "issue_merge"},
        ),
    }
    current = [_mechanical("dup1", "src/a.py")]
    _, _, reopened, _, _, _ = upsert_issues(existing, current, [], NOW, lang=None)
    assert reopened == 1
    assert existing["dup1"]["status"] == "open"


def test_upsert_merged_into_attestation_still_wins():
    existing = {
        "dup1": _mechanical(
            "dup1",
            "src/a.py",
            status="auto_resolved",
            resolution_attestation={"kind": "issue_merge", "merged_into": "pri1"},
        ),
        "pri1": _mechanical("pri1", "src/a.py"),
    }
    current = [_mechanical("dup1", "src/a.py")]
    _, _, reopened, _, _, _ = upsert_issues(existing, current, [], NOW, lang=None)
    assert reopened == 0


def test_upsert_merged_into_unknown_primary_reopens():
    existing = {
        "dup1": _mechanical(
            "dup1",
            "src/a.py",
            status="auto_resolved",
            resolution_attestation={"kind": "issue_merge", "merged_into": "ghost"},
        ),
    }
    current = [_mechanical("dup1", "src/a.py")]
    _, _, reopened, _, _, _ = upsert_issues(existing, current, [], NOW, lang=None)
    assert reopened == 1


def test_upsert_reopened_row_output_shape_unchanged():
    """The reopen bookkeeping (note, counters, cleared resolution) is unchanged."""
    existing = {
        "dup1": _mechanical(
            "dup1",
            "src/a.py",
            status="auto_resolved",
            resolution_attestation={"kind": "issue_merge"},
        ),
    }
    current = [_mechanical("dup1", "src/a.py")]
    upsert_issues(existing, current, [], NOW, lang=None)
    row = existing["dup1"]
    assert row["status"] == "open"
    assert row["resolved_at"] is None
    assert row["resolution_kind"] is None
    assert row["reopen_count"] == 1
    assert "resolution_attestation" not in row
    assert row["note"] == "Reopened (×1) — reappeared in scan (was auto_resolved)"


# --- Ignore-pattern precompute (P-5b): IgnoreSet and its upsert integration ---

from amussis.engine._state.filtering import (  # noqa: E402
    IgnoreSet,
    issue_suppression_fingerprint,
)


def test_ignore_set_glob_file_pattern_matches_basename_glob():
    matcher = IgnoreSet(["*.pyc"])
    assert matcher.match("ruff::cache/m.pyc::X1", "cache/m.pyc") == "*.pyc"
    assert matcher.match("ruff::src/a.py::X1", "src/a.py") is None


def test_ignore_set_glob_with_separator_targets_issue_id():
    # a glob containing "::" matches against the issue id, not the file
    assert IgnoreSet(["*::E501"]).match("ruff::src/mod.py::E501", "src/mod.py") == "*::E501"
    # a glob without "::" matches the file only — never the id suffix
    assert IgnoreSet(["*E501"]).match("ruff::src/mod.py::E501", "src/mod.py") is None
    assert IgnoreSet(["*mod.py"]).match("ruff::src/mod.py::E501", "src/mod.py") == "*mod.py"


def test_ignore_set_prefix_pattern_matches_id_prefix():
    matcher = IgnoreSet(["ruff::src/"])
    assert matcher.match("ruff::src/a.py::E501", "src/a.py") == "ruff::src/"
    assert matcher.match("bandit::src/a.py::B101", "src/a.py") is None


def test_ignore_set_prefix_matches_via_metadata_fingerprint():
    issue = {
        "id": "zzz-no-prefix-match",
        "detector": "ruff",
        "file": "src/a.py",
        "summary": "s",
        "detail": {},
    }
    fingerprint = issue_suppression_fingerprint(issue)
    metadata = {"ruff::src/": {"fingerprints": [fingerprint]}}
    matcher = IgnoreSet(["ruff::src/"], metadata)
    assert matcher.match(issue["id"], issue["file"], issue=issue) == "ruff::src/"
    # without the issue payload there is no fingerprint to compare
    assert matcher.match(issue["id"], issue["file"]) is None


def test_suppression_fingerprint_ignores_bandit_column():
    issue = {
        "id": "security::src/a.py::security::B602::abc",
        "detector": "security",
        "file": "src/a.py",
        "summary": "bandit",
        "detail": {
            "kind": "B602",
            "source": "bandit",
            "line": 10,
            "col": 2,
            "content": "token = 'x'",
            "severity": "high",
        },
    }
    shifted = {
        **issue,
        "detail": {**issue["detail"], "col": 40},
    }
    assert issue_suppression_fingerprint(issue) == issue_suppression_fingerprint(
        shifted
    )


def test_ignore_set_path_pattern_respects_segment_boundary():
    matcher = IgnoreSet(["vendor"])
    assert matcher.match("x", "vendor/lib.py") == "vendor"
    assert matcher.match("x", "vendor") == "vendor"
    # "vendor2" is not beneath "vendor": the slash boundary is part of the grammar
    assert matcher.match("x", "vendor2/lib.py") is None
    assert matcher.match("x", "src/vendor/lib.py") is None


def test_ignore_set_trailing_slash_pattern_matches_directory_contents():
    # the raw leg strips the trailing slash, so both the directory and its
    # contents match — the exact original pattern spelling is what is returned
    assert IgnoreSet(["vendor/"]).match("x", "vendor/lib.py") == "vendor/"
    assert IgnoreSet(["vendor/"]).match("x", "vendor") == "vendor/"
    assert IgnoreSet(["vendor/"]).match("x", "src/vendor/lib.py") is None


def test_ignore_set_first_matching_pattern_in_order_wins():
    matcher = IgnoreSet(["vendor", "*.py"])
    # both patterns match; the earlier one in the list is reported
    assert matcher.match("x", "vendor/lib.py") == "vendor"
    matcher = IgnoreSet(["*.py", "vendor"])
    assert matcher.match("x", "vendor/lib.py") == "*.py"


def test_ignore_set_empty_and_root_only_patterns():
    assert IgnoreSet([]).match("x", "vendor/lib.py") is None
    # "/" strips to an empty base on both legs and can never match
    assert IgnoreSet(["/"]).match("x", "vendor/lib.py") is None


def test_ignore_set_returns_original_pattern_spelling():
    # "vendor//" strips to "vendor" on the raw leg; the recorded pattern is
    # the original spelling, not the normalized base
    matcher = IgnoreSet(["vendor//"])
    assert matcher.match("x", "vendor/lib.py") == "vendor//"


def test_upsert_suppression_uses_compiled_ignore_set():
    current = [
        _mechanical("ruff::vendor/lib.py::E501", "vendor/lib.py"),
        _mechanical("ruff::src/main.py::E501", "src/main.py"),
    ]
    existing: dict = {}
    _, new_count, _, _, ignored_count, _ = upsert_issues(
        existing, current, ["vendor"], NOW, lang=None
    )
    assert new_count == 1
    assert ignored_count == 1
    suppressed = existing["ruff::vendor/lib.py::E501"]
    assert suppressed["suppressed"] is True
    assert suppressed["suppression_pattern"] == "vendor"
    assert suppressed["suppressed_at"] == NOW
    assert existing["ruff::src/main.py::E501"].get("suppressed") is not True


def test_upsert_ignore_glob_id_pattern_suppresses_matching_id():
    current = [_mechanical("ruff::src/a.py::E501", "src/a.py")]
    existing: dict = {}
    _, _, _, _, ignored_count, _ = upsert_issues(
        existing, current, ["*::E501"], NOW, lang=None
    )
    assert ignored_count == 1
    assert existing["ruff::src/a.py::E501"]["suppression_pattern"] == "*::E501"


def test_upsert_reappearing_suppressed_issue_keeps_suppression():
    existing: dict = {}
    current = [_mechanical("ruff::vendor/lib.py::E501", "vendor/lib.py")]
    upsert_issues(existing, current, ["vendor"], NOW, lang=None)
    again = [_mechanical("ruff::vendor/lib.py::E501", "vendor/lib.py")]
    upsert_issues(existing, again, ["vendor"], NOW, lang=None)
    row = existing["ruff::vendor/lib.py::E501"]
    assert row["suppressed"] is True
    assert row["suppression_pattern"] == "vendor"
    # and unsuppressed once the pattern is gone
    upsert_issues(existing, [_mechanical("ruff::vendor/lib.py::E501", "vendor/lib.py")], [], NOW, lang=None)
    assert row["suppressed"] is False
    assert row["suppression_pattern"] is None


# --- Suppression fingerprints: hashed once per issue, deduped with a set ---

import amussis.engine._state.filtering as filtering_mod  # noqa: E402
import amussis.engine._state.merge_issues as merge_issues_mod  # noqa: E402


def _suppressed_rows(count: int, pattern: str) -> dict[str, dict]:
    """``count`` suppressed issues that all share one suppression fingerprint.

    The ids differ only in the file segment, which the fingerprint strips, so
    every row hashes to the same value: the per-pattern dedupe must collapse
    them to one recorded fingerprint instead of scanning a growing list.
    """
    rows: dict[str, dict] = {}
    for index in range(count):
        issue_id = f"ruff::src/f{index}.py::same"
        rows[issue_id] = {
            "id": issue_id,
            "detector": "ruff",
            "file": f"src/f{index}.py",
            "status": "open",
            "tier": 1,
            "confidence": "high",
            "summary": "same",
            "detail": {},
            "suppressed": True,
            "suppression_pattern": pattern,
        }
    return rows


def test_suppression_metadata_hashes_each_issue_once_and_dedupes(monkeypatch):
    pattern = "ruff::src/original.py::"
    rows = _suppressed_rows(200, pattern)
    calls = {"n": 0}
    real = filtering_mod.issue_suppression_fingerprint

    def counting(issue):
        calls["n"] += 1
        return real(issue)

    monkeypatch.setattr(merge_issues_mod, "issue_suppression_fingerprint", counting)

    metadata, fingerprints = merge_issues_mod._suppression_metadata_from_state(
        rows, None
    )

    assert calls["n"] == len(rows)
    assert len(fingerprints) == len(rows)
    recorded = metadata[pattern]["fingerprints"]
    assert len(recorded) == 1
    assert recorded[0] == real(rows["ruff::src/f0.py::same"])


def test_ignore_set_reuses_hashes_handed_in_by_the_merge(monkeypatch):
    pattern = "ruff::src/original.py::"
    rows = _suppressed_rows(25, pattern)
    calls = {"n": 0}
    real = filtering_mod.issue_suppression_fingerprint

    def counting(issue):
        calls["n"] += 1
        return real(issue)

    monkeypatch.setattr(
        merge_issues_mod, "issue_suppression_fingerprint", counting
    )
    monkeypatch.setattr(filtering_mod, "issue_suppression_fingerprint", counting)

    metadata, fingerprints = merge_issues_mod._suppression_metadata_from_state(
        rows, None
    )

    calls["n"] = 0
    cached = IgnoreSet([pattern], metadata, fingerprints=fingerprints)
    for issue_id, issue in rows.items():
        assert cached.match(issue_id, issue["file"], issue=dict(issue)) == pattern
    assert calls["n"] == 0

    uncached = IgnoreSet([pattern], metadata)
    for issue_id, issue in rows.items():
        uncached.match(issue_id, issue["file"], issue=dict(issue))
    assert calls["n"] == len(rows)


def test_upsert_reuses_the_fingerprint_it_just_computed(monkeypatch):
    """A reappearing suppressed issue is hashed once, not once per consumer."""
    pattern = "ruff::src/original.py::"
    rows = _suppressed_rows(10, pattern)
    row = rows["ruff::src/f3.py::same"]
    current = [
        {
            key: value
            for key, value in row.items()
            if key not in {"suppressed", "suppression_pattern"}
        }
    ]
    calls = {"n": 0}
    real = filtering_mod.issue_suppression_fingerprint

    def counting(issue):
        calls["n"] += 1
        return real(issue)

    monkeypatch.setattr(
        merge_issues_mod, "issue_suppression_fingerprint", counting
    )
    monkeypatch.setattr(filtering_mod, "issue_suppression_fingerprint", counting)

    _, _, _, _, ignored_count, _ = upsert_issues(
        rows, current, [pattern], NOW, lang=None
    )

    assert ignored_count == 1
    assert rows["ruff::src/f3.py::same"]["suppression_pattern"] == pattern
    assert calls["n"] == len(rows)


def test_ignore_set_hashes_only_when_a_fingerprint_pattern_is_reached(monkeypatch):
    """Glob/path patterns never pay for the suppression fingerprint."""
    calls = {"n": 0}
    real = filtering_mod.issue_suppression_fingerprint

    def counting(issue):
        calls["n"] += 1
        return real(issue)

    monkeypatch.setattr(filtering_mod, "issue_suppression_fingerprint", counting)
    issue = {
        "id": "ruff::src/a.py::E501",
        "detector": "ruff",
        "file": "src/a.py",
        "summary": "s",
        "detail": {},
    }

    assert IgnoreSet(["*.pyc", "vendor"]).match(
        issue["id"], issue["file"], issue=issue
    ) is None
    assert calls["n"] == 0

    # A ``::`` pattern that the id prefix misses falls through to the
    # fingerprint comparison and hashes exactly once.
    IgnoreSet(["ruff::src/other.py::"]).match(issue["id"], issue["file"], issue=issue)
    assert calls["n"] == 1
