"""Reduced detector coverage must not corroborate absence.

Each guard test names the wrong implementation it rejects so the block cannot
be re-introduced by a plausible shortcut: putting reduced ids back into the
confirmed inventory, applying the union only when ``force_resolve`` is off, or
letting a detector that only partially reported coverage verify a resolution.
"""

from __future__ import annotations

from amussis.state import MergeScanOptions, empty_state, merge_scan
from amussis.tests.state.test_state import _make_raw_issue


def _add(
    state,
    issue_id: str,
    detector: str,
    *,
    file: str = "src/a.py",
    lang: str = "python",
    status: str = "open",
):
    issue = _make_raw_issue(
        issue_id,
        detector=detector,
        file=file,
        lang=lang,
        status=status,
    )
    state["work_items"][issue["id"]] = issue
    return issue


def _current(
    issue_id: str,
    detector: str,
    *,
    file: str = "src/b.py",
    lang: str = "python",
):
    return _make_raw_issue(issue_id, detector=detector, file=file, lang=lang)


def test_reduced_detector_cannot_auto_resolve_when_it_emitted_another_finding():
    """Kills: treating one current finding as confirmation of the whole detector."""
    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")
    current = _current("unused::src/b.py::new", "unused")

    diff = merge_scan(
        state,
        [current],
        MergeScanOptions(
            lang="python",
            potentials={"unused": 10},
            unconfirmed_detectors=frozenset({"unused"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "open"
    assert state["work_items"]["unused::src/b.py::new"]["status"] == "open"
    assert diff["suspect_detectors"] == []


def test_reduced_detector_cannot_auto_resolve_with_no_current_findings():
    """Kills: letting a published reduced denominator confirm an absence."""
    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials={"unused": 10},
            unconfirmed_detectors=frozenset({"unused"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "open"
    assert diff["suspect_detectors"] == []


def test_reduced_detector_still_resolves_a_deleted_file(tmp_path):
    """Reduced coverage blocks absence inference, not direct deletion evidence."""
    state = empty_state()
    _add(state, "unused::gone.py::old", "unused", file="gone.py")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials={"unused": 10},
            project_root=str(tmp_path),
            unconfirmed_detectors=frozenset({"unused"}),
        ),
    )

    record = state["work_items"]["unused::gone.py::old"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"


def test_reduced_detector_absence_stays_blocked_when_the_file_exists(tmp_path):
    """The deletion exemption must not leak into confirmed-inventory absence."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("")
    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials={"unused": 10},
            project_root=str(tmp_path),
            unconfirmed_detectors=frozenset({"unused"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "open"
    assert diff["suspect_detectors"] == []


def test_reduced_detector_cannot_verify_a_manual_resolution():
    """Kills: stamping ``scan_verified`` from a reduced detector's silence."""
    state = empty_state()
    issue = _add(
        state,
        "smells::a.py::item",
        "smells",
        file="a.py",
        status="fixed",
    )
    issue["note"] = "Manual disposition"
    issue["resolution_attestation"] = {
        "kind": "manual",
        "text": "reviewed",
        "scan_verified": False,
    }

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials={"smells": 10},
            unconfirmed_detectors=frozenset({"smells"}),
        ),
    )

    record = state["work_items"]["smells::a.py::item"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "fixed"
    assert record["resolution_attestation"]["scan_verified"] is False
    assert record.get("resolution_kind") is None


def test_reduced_detector_cannot_apply_a_semantic_correction():
    """Kills: correction from a detector that is not a confirmed runner."""
    issue_id = "dict_keys::schemas.py::schema_drift::analyzer_id::12"
    state = empty_state()
    issue = _add(
        state,
        issue_id,
        "dict_keys",
        file="schemas.py",
    )
    issue["detail"] = {"kind": "schema_drift", "key": "analyzer_id", "line": 12}
    corrections = {
        issue_id: {
            "detector": "dict_keys",
            "kind": "schema_drift",
            "file": "schemas.py",
            "key": "analyzer_id",
            "line": "12",
            "rule": "python.dict_keys.schema_drift.schema_constructor_scope.v1",
            "evidence": "schemas.py:12 is schema-constructor:ValidationSchema",
        }
    }

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials={"dict_keys": 20},
            semantic_corrections=corrections,
            unconfirmed_detectors=frozenset({"dict_keys"}),
        ),
    )

    record = state["work_items"][issue_id]
    assert record["status"] == "open"
    attestation = record.get("resolution_attestation")
    assert not isinstance(attestation, dict) or (
        attestation.get("kind") != "detector_semantic_correction"
    )


def test_force_resolve_does_not_override_reduced_coverage():
    """Kills: unioning reduced ids before find_suspect's force short-circuit."""
    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            force_resolve=True,
            potentials={"unused": 10},
            unconfirmed_detectors=frozenset({"unused"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "open"
    assert diff["suspect_detectors"] == []


def test_full_coverage_still_auto_resolves_absent_findings():
    """Control: the guard engages only for ids the caller lists as reduced."""
    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")
    current = _current("unused::src/b.py::new", "unused")

    diff = merge_scan(
        state,
        [current],
        MergeScanOptions(
            lang="python",
            potentials={"unused": 10},
            unconfirmed_detectors=frozenset(),
        ),
    )

    assert diff["auto_resolved"] == 1
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "auto_resolved"
    assert diff["suspect_detectors"] == []


def test_default_options_keep_the_guard_off():
    """Control: default/review callers cannot accidentally block every detector."""
    assert MergeScanOptions().unconfirmed_detectors == frozenset()

    state = empty_state()
    _add(state, "unused::src/a.py::old", "unused")
    current = _current("unused::src/b.py::new", "unused")

    diff = merge_scan(
        state,
        [current],
        MergeScanOptions(lang="python", potentials={"unused": 10}),
    )

    assert diff["auto_resolved"] == 1
    assert state["work_items"]["unused::src/a.py::old"]["status"] == "auto_resolved"


def _complete(value: int) -> dict:
    """A complete v6 headline record (eligible measured evidence)."""
    return {
        "value": value,
        "unit": "check",
        "scope": "project",
        "scan": "2026-01-01T00:00:00+00:00",
        "complete": True,
        "scoped": None,
    }


def test_crashed_detector_keeps_its_complete_headline():
    """Kills: replace mode dropping an unexecuted detector's persisted headline.

    The crashed phase published no potential this scan, so the wholesale
    replace has no fresh record to write; dropping the old one lets
    ``_synthesize_denominators`` invent a pessimistic denominator from the
    open finding (10 checks + one high finding must stay 90%, not 0%).
    """
    state = empty_state()
    issue = _make_raw_issue(
        "cargo_error::src/lib.rs::boom",
        detector="cargo_error",
        file="src/lib.rs",
        lang="rust",
        confidence="high",
    )
    state["work_items"][issue["id"]] = issue
    state["potentials"] = {"rust": {"cargo_error": _complete(10)}}

    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={},
            include_slow=True,
            declared_detectors=frozenset({"cargo_error"}),
            unexecuted_detectors=frozenset({"cargo_error"}),
        ),
    )

    record = state["potentials"]["rust"]["cargo_error"]
    assert record["value"] == 10
    assert record["complete"] is True
    assert state["dimension_scores"]["Code quality"]["score"] == 90.0


def test_review_import_merge_behavior_is_unchanged():
    """Control: the import-only review merge path is untouched by the guard."""
    state = empty_state()
    _add(
        state,
        "review::a.py::naming_quality::fn",
        "review",
        file="a.py",
        lang="typescript",
    )

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="typescript",
            scan_path=".",
            potentials={"review": 3},
            merge_potentials=True,
        ),
    )

    assert diff["auto_resolved"] == 0
    assert state["work_items"]["review::a.py::naming_quality::fn"]["status"] == "open"
    assert "review" in diff["suspect_detectors"]
