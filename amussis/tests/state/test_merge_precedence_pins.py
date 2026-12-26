"""State-merge precedence regression pins.

Contract under test: operator disposition > tree evidence > absence
inference. Each test names the defective implementation it rejects so the
block cannot be re-introduced by a plausible shortcut.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.policy.core import is_failure
from amussis.engine._state.merge_issues import apply_semantic_corrections, verify_disappeared
from amussis.engine._state.resolution import resolve_issue_ids, resolve_issues
from amussis.engine._state.schema import empty_state
from amussis.state import MergeScanOptions, merge_scan
from amussis.tests.state.test_state import _make_raw_issue

NOW = "2026-03-14T00:00:00+00:00"


def _add(state, issue_id, detector, *, file="src/a.py", lang="python", status="open", **extra):
    issue = _make_raw_issue(issue_id, detector=detector, file=file, lang=lang, status=status)
    issue.update(extra)
    state["work_items"][issue["id"]] = issue
    return issue


# --- Attested FIXED must not downgrade a verified auto_resolved record ---
def test_attested_fixed_reattribution_preserves_verified_evidence():
    """Kills: dead ``reattribute_auto_resolved`` writing scan_verified=False."""
    state = empty_state()
    issue = _make_raw_issue(
        "unused::src/a.py::x", detector="unused", file="src/a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = "scan_absent"
    state["work_items"][issue["id"]] = issue

    resolved = resolve_issues(
        state,
        issue["id"],
        "fixed",
        note="Removed the dead helper and verified call sites.",
        attestation="I removed it and reviewed every caller manually.",
        reattribute_auto_resolved=True,
    )

    assert resolved == [issue["id"]]
    assert issue["status"] == "fixed"
    # Sentinel trap: scoring gates `fixed` on scan_verified, not kind.
    assert issue["resolution_attestation"]["scan_verified"] is True
    assert issue.get("resolution_kind") == "scan_absent"
    assert is_failure(issue, "verified_strict") is False


def test_unverified_kind_reattribution_stays_unverified():
    """Guard: only VERIFIED kinds carry evidence across reattribution."""
    state = empty_state()
    issue = _make_raw_issue(
        "unused::src/a.py::x", detector="unused", file="src/a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = "scan_excluded"
    state["work_items"][issue["id"]] = issue

    resolve_issues(
        state,
        issue["id"],
        "fixed",
        note="Removed it.",
        attestation="I did this by hand honestly.",
        reattribute_auto_resolved=True,
    )

    assert issue["resolution_attestation"]["scan_verified"] is False
    assert is_failure(issue, "verified_strict") is True


def test_attested_fixed_without_reattribute_flag_is_unverified():
    """Guard: flag off means the ordinary manual-resolution semantics."""
    state = empty_state()
    issue = _make_raw_issue(
        "unused::src/a.py::x", detector="unused", file="src/a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = "file_deleted"
    state["work_items"][issue["id"]] = issue

    resolve_issues(
        state,
        issue["id"],
        "fixed",
        note="Removed it.",
        attestation="I did this by hand honestly.",
        reattribute_auto_resolved=False,
    )

    assert issue["resolution_attestation"]["scan_verified"] is False
    assert is_failure(issue, "verified_strict") is True


def test_batch_resolve_ids_reattributes_verified_auto_resolved():
    """``resolve_issue_ids`` threads the same transfer (autofix/plan doors)."""
    state = empty_state()
    issue = _make_raw_issue(
        "unused::src/a.py::x", detector="unused", file="src/a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = "zone_policy"
    state["work_items"][issue["id"]] = issue

    resolve_issue_ids(
        state,
        [issue["id"]],
        "fixed",
        note="Confirmed the zone move.",
        attestation="I checked the zone policy manually.",
        reattribute_auto_resolved=True,
    )

    assert issue["status"] == "fixed"
    assert issue["resolution_attestation"]["scan_verified"] is True
    assert issue.get("resolution_kind") == "zone_policy"
    assert is_failure(issue, "verified_strict") is False


# --- Clean-zero carryover intersected with current-scan evidence ---
def test_deregistered_detector_auto_resolves_as_absent():
    """A detector no language registers any more cannot report again, so
    its open records resolve as scan-absent instead of stranding forever.
    Liveness within one language's phase set remains the declared gate.
    """
    state = empty_state()
    _add(state, "gone_detector::src/a.py::x", "gone_detector_xyz", lang="rust")
    state["potentials"] = {"rust": {"gone_detector_xyz": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(lang="rust", potentials={"clippy_warning": 3}, include_slow=True),
    )

    record = state["work_items"]["gone_detector::src/a.py::x"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "scan_absent"
    assert "no longer registered" in record["note"]
    assert diff["suspect_detectors"] == []


def test_deregistered_detector_stays_open_on_import_merge():
    """Review imports carry no scan-absence evidence, so a retired detector's
    open record must not resolve through the import door."""
    state = empty_state()
    _add(state, "scalac_warning::src/a.scala::x", "scalac_warning", lang="scala")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="scala",
            potentials={"smells": 1},
            import_merge=True,
        ),
    )

    record = state["work_items"]["scalac_warning::src/a.scala::x"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"


def test_declared_detectors_gate_blocks_carryover_for_absent_detector():
    """Kills: carryover confirming a detector this scan's phase set lacks.

    When the caller declares the current phase set, carryover is the
    intersection previous ∩ declared; ``cargo_error`` absent from the
    declared set must stay open even though it was in last scan's inventory.
    """
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            declared_detectors=frozenset({"clippy_warning"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


def test_declared_detectors_including_detector_preserves_carryover():
    """Control: declared set containing the detector keeps clean-zero."""
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            declared_detectors=frozenset({"clippy_warning", "cargo_error"}),
        ),
    )

    assert diff["auto_resolved"] == 1
    assert issue["status"] == "auto_resolved"
    assert issue.get("resolution_kind") == "scan_absent"


def test_omitted_declared_detectors_falls_back_to_recorded_boundary_set():
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}
    state["scan_metadata"] = {
        "source": "scan",
        "rust": {"declared_detectors": ["clippy_warning", "cargo_error"]},
    }

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    assert diff["auto_resolved"] == 1
    assert issue["status"] == "auto_resolved"
    assert issue["resolution_kind"] == "scan_absent"


def test_recorded_declared_set_still_gates_omitted_option():
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}
    state["scan_metadata"] = {
        "source": "scan",
        "rust": {"declared_detectors": ["clippy_warning"]},
    }

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


def test_explicit_empty_declared_set_disables_recorded_fallback():
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}
    state["scan_metadata"] = {
        "source": "scan",
        "rust": {"declared_detectors": ["clippy_warning", "cargo_error"]},
    }

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            declared_detectors=frozenset(),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


def test_crashed_declared_detector_does_not_carry_over():
    """A declared-but-crashed detector stays open: declaring a phase's
    ids does not prove a crashed run executed. The scan workflow
    supplies crashed ids as ``unexecuted_detectors`` by real id, so
    carryover excludes them even though the declared set includes them.
    """
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            declared_detectors=frozenset({"clippy_warning", "cargo_error"}),
            unexecuted_detectors=frozenset({"cargo_error"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


def test_label_keyed_unconfirmed_does_not_confirm_carryover():
    """The label-fallback arm is closed scan-side: a phase that crashed
    without declaring ids records reduced coverage under its label, so
    ``unconfirmed_detectors`` names the label, never the real id. With
    the declared set supplied (which omits the undeclared detector),
    carryover intersects out — merge never maps label to id.
    """
    state = empty_state()
    issue = _add(state, "cargo_error::src/lib.rs::boom", "cargo_error", file="src/lib.rs", lang="rust")
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            unconfirmed_detectors=frozenset({"Rust build"}),
            declared_detectors=frozenset({"clippy_warning"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


def test_label_only_unconfirmed_does_not_confirm_carryover_without_declared_set():
    """Kills: legacy declared-None carryover confirming a crashed detector.

    Without a declared phase set, carryover cannot tell a clean zero from a
    crashed phase, and a label-only reduced-coverage entry names no real id.
    The previous inventory entry must therefore not confirm the detector:
    its findings stay open instead of resolving as ``scan_absent``.
    """
    state = empty_state()
    issue = _add(
        state, "cargo_error::src/lib.rs::boom", "cargo_error",
        file="src/lib.rs", lang="rust",
    )
    state["potentials"] = {"rust": {"cargo_error": 1, "clippy_warning": 2}}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            potentials={"clippy_warning": 3},
            include_slow=True,
            unconfirmed_detectors=frozenset({"Rust build"}),
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"


# --- --force-resolve help names the confirmed-only semantics ---
def test_scan_force_resolve_help_is_confirmed_only():
    from amussis.app.cli_support.parser import create_parser
    from amussis.languages.framework import available_langs

    parser = create_parser(langs=sorted(available_langs()), detector_names=["unused"])
    scan_action = None
    for action in parser._subparsers._group_actions[0].choices["scan"]._actions:
        if "--force-resolve" in getattr(action, "option_strings", []):
            scan_action = action
            break
    assert scan_action is not None
    help_text = scan_action.help or ""
    assert "legitimately went to 0" not in help_text
    assert "confirmed" in help_text


# --- Exclusion stamps clear suppression; second guard exempts import-only ---
def test_scan_excluded_stamp_clears_suppression():
    """Kills: suppressed OPEN record keeping suppressed=True forever."""
    state = empty_state()
    _add(
        state, "smells::billing/ledger.py::x", "smells", file="billing/ledger.py",
        suppressed=True, suppressed_at=NOW, suppression_pattern="billing/*",
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            exclude=("billing/*",), potentials={"smells": 1},
        ),
    )

    record = state["work_items"]["smells::billing/ledger.py::x"]
    assert diff["auto_resolved"] == 1
    assert record["resolution_kind"] == "scan_excluded"
    assert record.get("suppressed") is False
    assert record.get("suppressed_at") is None
    assert record.get("suppression_pattern") is None


def test_attested_scan_exclusion_promotion_clears_suppression():
    state = empty_state()
    issue = _add(
        state, "smells::billing/ledger.py::x", "smells", file="billing/ledger.py",
        status="auto_resolved", resolution_kind="scan_excluded",
        suppressed=True, suppressed_at=NOW, suppression_pattern="billing/*",
    )

    merge_scan(
        state, [],
        MergeScanOptions(
            exclude=("billing/*",), attested_excludes=("billing/*",),
            potentials={"smells": 1},
        ),
    )

    assert issue["resolution_kind"] == "excluded"
    assert issue.get("suppressed") is False


def test_force_resolve_second_guard_exempts_import_only_open():
    """Kills: force clearing the wall then the second guard stamping an
    import-only OPEN record the early guard deliberately exempted."""
    state = empty_state()
    issue = _add(
        state, "review::a.py::naming", "review", file="billing/ledger.py", lang="python",
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="python",
            force_resolve=True,
            exclude=("billing/*",),
            potentials={"review": 1},
        ),
    )

    assert diff["auto_resolved"] == 0
    assert issue["status"] == "open"
    assert issue.get("resolution_kind") is None


# --- Scope predicate + lang-less records ---
def test_root_file_out_of_scope_agrees_with_scoring_scope():
    """Kills: ``file="."`` scored in-scope but merge-stamped out-of-scope."""
    state = empty_state()
    issue = _add(
        state, "smells::.::item", "smells", file=".", status="fixed",
        note="Manual fix.",
        resolution_attestation={"kind": "manual", "text": "done", "scan_verified": False},
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(lang="python", scan_path="src", potentials={"smells": 1}),
    )

    assert diff["resolved_out_of_scope"] == 0
    assert issue.get("resolution_kind") != "scan_out_of_scope"
    # In-scope path corroborates instead of out-of-scope stamping.
    assert issue["resolution_attestation"]["scan_verified"] is True


def test_langless_record_skipped_by_foreign_lang_scan():
    """Kills: regex ``previous.get("lang")`` truthiness letting a lang-less
    record be exclusion-stamped by every language's scan."""
    state = empty_state()
    issue = _make_raw_issue(
        "smells::billing/ledger.py::item", detector="smells", file="billing/ledger.py"
    )
    issue.pop("lang", None)
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="typescript", exclude=("billing/*",), potentials={"smells": 1},
        ),
    )

    assert diff["auto_resolved"] == 0
    assert diff["skipped_other_lang"] >= 1
    assert issue["status"] == "open"
    assert issue.get("resolution_kind") is None


def test_langless_record_is_skipped_by_every_lang_scan():
    """``DetectorMeta`` carries no lang, so no owning
    language can be derived for a lang-less record. A lang-scoped scan
    therefore skips it entirely (counted in ``skipped_other_lang``) instead
    of disappearance-processing it under whichever language ran first.
    """
    state = empty_state()
    issue = _make_raw_issue(
        "smells::billing/ledger.py::item", detector="smells", file="billing/ledger.py"
    )
    issue.pop("lang", None)
    state["work_items"][issue["id"]] = issue

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="python", exclude=("billing/*",), potentials={"smells": 1},
        ),
    )

    assert diff["auto_resolved"] == 0
    assert diff["skipped_other_lang"] >= 1
    assert issue["status"] == "open"
    assert issue.get("resolution_kind") is None


def test_explicit_lang_record_processed_by_own_lang_scan():
    """Control: an explicit owning lang is processed normally."""
    state = empty_state()
    issue = _add(state, "smells::billing/ledger.py::item", "smells", file="billing/ledger.py", lang="python")

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="python", exclude=("billing/*",), potentials={"smells": 1},
        ),
    )

    assert diff["auto_resolved"] == 1
    assert issue["status"] == "auto_resolved"
    assert issue.get("resolution_kind") == "scan_excluded"


# --- Wontfix note preservation + visible corroboration ---
def test_wontfix_operator_note_preserved_on_corroboration():
    """Kills: boilerplate overwriting the operator's wontfix rationale."""
    state = empty_state()
    issue = _add(
        state, "smells::a.py::item", "smells", file="a.py", status="wontfix",
        note="Legacy module kept until the migration ships.",
        resolution_attestation={"kind": "manual", "text": "keep", "scan_verified": False},
    )

    merge_scan(state, [], MergeScanOptions(potentials={"smells": 10}))

    assert "Legacy module kept" in (issue.get("note") or "")
    assert issue["resolution_attestation"]["scan_verified"] is True
    # No kind is stamped for wontfix: scoring charges wontfix in every
    # mode and no consumer reads a verified kind for it.
    assert issue.get("resolution_kind") is None
    # Wontfix still charges every mode: corroboration is evidence, not exemption.
    assert is_failure(issue, "verified_strict") is True
    assert is_failure(issue, "strict") is True


def test_wontfix_reappearance_clears_scan_verified():
    """Upsert's two strip sites collapse to one helper; reappearance clears."""
    state = empty_state()
    issue = _add(
        state, "smells::a.py::item", "smells", file="a.py", status="wontfix",
        note="Keep.",
        resolution_attestation={
            "kind": "manual", "scan_verified": True,
            "scan_verified_at": NOW, "scan_verification_text": "Absent",
        },
    )
    current = _make_raw_issue("smells::a.py::item", detector="smells", file="a.py")

    merge_scan(state, [current], MergeScanOptions(potentials={"smells": 10}))

    assert issue["status"] == "wontfix"
    assert issue["resolution_attestation"]["scan_verified"] is False


# --- Backfill must not manufacture VERIFIED kinds from free text ---
def test_free_text_note_does_not_backfill_verified_kind():
    """Kills: operator prose merely containing a fragment exempting forever."""
    issue = _make_raw_issue(
        "smells::a.py::item", detector="smells", file="a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = None
    issue["note"] = "Operator note: zone policy now skips this whole area, see ticket."
    existing = {issue["id"]: issue}

    verify_disappeared(existing, set(), set(), NOW, lang=None, scan_path=None, confirmed_detectors={"smells"})

    assert issue.get("resolution_kind") is None
    assert is_failure(issue, "strict") is True


def test_evidence_backed_backfill_still_recovers_kind():
    """Control: a record carrying corroboration evidence recovers its kind."""
    issue = _make_raw_issue(
        "smells::a.py::item", detector="smells", file="a.py", status="auto_resolved"
    )
    issue["resolution_kind"] = None
    issue["note"] = "Auto-resolved: absent from latest detector output"
    issue["resolution_attestation"] = {
        "scan_verified": True,
        "scan_verified_at": "2026-01-01T00:00:00+00:00",
        "scan_verification_text": "Absent from detector output in latest scan",
    }
    existing = {issue["id"]: issue}

    verify_disappeared(existing, set(), set(), NOW, lang=None, scan_path=None, confirmed_detectors={"smells"})

    assert issue.get("resolution_kind") == "scan_absent"
    assert is_failure(issue, "verified_strict") is False


# --- Semantic corrections scope test ---
@pytest.mark.parametrize("scan_path", [None, "", "."])
def test_semantic_corrections_treat_none_empty_dot_as_full_scan(scan_path):
    """Kills: ``scan_path != "."`` treating None/"" as narrowed."""
    issue_id = "smells::a.py::item"
    issue = _make_raw_issue(issue_id, detector="smells", file="a.py", lang="python")
    issue["detail"] = {"kind": "complex", "key": "k", "line": 12}
    existing = {issue_id: issue}
    corrections = {
        issue_id: {
            "detector": "smells", "kind": "complex", "file": "a.py",
            "key": "k", "line": "12", "rule": "r.v1", "evidence": "proof",
        }
    }

    corrected = apply_semantic_corrections(
        existing, set(), corrections, NOW,
        lang="python", scan_path=scan_path,
        confirmed_detectors={"smells"}, suspect_detectors=set(),
    )

    assert corrected == {issue_id}
    assert issue["status"] == "false_positive"


def test_semantic_corrections_skip_langless_records_under_lang_scan():
    """One lang predicate everywhere: corrections must not
    process a lang-less record a lang-scoped scan would skip."""
    issue_id = "smells::a.py::item"
    issue = _make_raw_issue(issue_id, detector="smells", file="a.py")
    issue["detail"] = {"kind": "complex", "key": "k", "line": 12}
    existing = {issue_id: issue}
    corrections = {
        issue_id: {
            "detector": "smells", "kind": "complex", "file": "a.py",
            "key": "k", "line": "12", "rule": "r.v1", "evidence": "proof",
        }
    }

    corrected = apply_semantic_corrections(
        existing, set(), corrections, NOW,
        lang="python", scan_path=".",
        confirmed_detectors={"smells"}, suspect_detectors=set(),
    )

    assert corrected == set()
    assert issue["status"] == "open"


# --- Mixed-origin detector wall is record-granular ---
def test_mixed_origin_detector_scan_record_resolves_while_import_record_held():
    """Kills: detector-granular wall stranding scan-origin concern records."""
    state = empty_state()
    confirmed = _add(
        state, "concerns::a.py::confirmed", "concerns", file="a.py",
        detail={"concern_verdict": "confirmed"},
    )
    unconfirmed = _add(
        state, "concerns::a.py::scan", "concerns", file="a.py",
        detail={"concern_verdict": "unconfirmed"},
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(lang="python", potentials={"concerns": 2}),
    )

    assert unconfirmed["status"] == "auto_resolved"
    assert unconfirmed.get("resolution_kind") == "scan_absent"
    assert confirmed["status"] == "open"
    assert diff["auto_resolved"] == 1


def test_mixed_origin_wall_exemption_never_applies_on_import_merge():
    """Guard: holistic imports publish ``concerns`` potentials, but an
    import merge must not absence-resolve scan-origin concern records.

    The confirmed-verdict sibling seeds ``concerns`` suspect (detector-
    granular seeding); without the ``not import_merge`` clause the
    record-granular exemption would still stamp the scan-origin record.
    """
    state = empty_state()
    _add(
        state, "concerns::a.py::confirmed", "concerns", file="a.py",
        detail={"concern_verdict": "confirmed"},
    )
    unconfirmed = _add(
        state, "concerns::a.py::scan", "concerns", file="a.py",
        detail={"concern_verdict": "unconfirmed"},
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(lang="python", potentials={"concerns": 2}, import_merge=True),
    )

    assert unconfirmed["status"] == "open"
    assert diff["auto_resolved"] == 0


# --- Suppressed != scan_absent / zone_policy ---
def test_suppressed_record_stays_suppressed_on_confirmed_absence():
    """Kills: scan_absent branch clearing suppression on a suppressed record.

    Operator disposition outranks absence inference: a suppressed OPEN
    record whose detector confirmedly stops reporting it stays suppressed
    (open, suppression fields intact); it resolves only after
    unsuppression, on a later scan.
    """
    state = empty_state()
    _add(
        state, "smells::src/a.py::x", "smells", file="src/a.py",
        suppressed=True, suppressed_at=NOW, suppression_pattern="src/*",
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(lang="python", potentials={"smells": 1}),
    )

    record = state["work_items"]["smells::src/a.py::x"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert record.get("suppressed") is True
    assert record.get("suppressed_at") == NOW
    assert record.get("suppression_pattern") == "src/*"
    assert record.get("resolution_kind") is None


def test_suppressed_record_stays_suppressed_on_zone_policy(tmp_path):
    """Kills: zone_policy branch clearing suppression on a suppressed record."""
    from amussis.engine.contracts.zones import FileZoneMap

    (tmp_path / "live.py").write_text("x = 1\n", encoding="utf-8")
    zone_map = FileZoneMap(["live.py"], [], overrides={"live.py": "config"})
    state = empty_state()
    _add(
        state, "smells::live.py::x", "smells", file="live.py",
        suppressed=True, suppressed_at=NOW, suppression_pattern="live.py",
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="python",
            potentials={"smells": 1},
            project_root=str(tmp_path),
            zone_map=zone_map,
        ),
    )

    record = state["work_items"]["smells::live.py::x"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert record.get("suppressed") is True
    assert record.get("suppression_pattern") == "live.py"
    assert record.get("resolution_kind") is None


# --- Stranded scan_excluded recovery ---
_STRANDED_AT = "2026-01-01T00:00:00+00:00"


def _stranded(issue_id="i1", detector="smells", *, file="src/app.py", lang="python", **extra):
    record = {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "status": "auto_resolved",
        "resolution_kind": "scan_excluded",
        "tier": 1,
        "confidence": 1.0,
        "summary": "s",
        "detail": {},
        "lang": lang,
        "origin": "scan",
        "kind": "mechanical_defect",
        "resolved_at": _STRANDED_AT,
        "note": "Auto-resolved: file excluded from scan scope (scan-time exclude, not attested)",
    }
    record.update(extra)
    return {issue_id: record}


def _verify_stranded(existing, tmp_path, **overrides):
    kwargs = {
        "lang": "python",
        "scan_path": None,
        "project_root": str(tmp_path),
        "confirmed_detectors": {"smells"},
    }
    kwargs.update(overrides)
    suspects = kwargs.pop("suspects", set())
    return verify_disappeared(existing, set(), set(suspects), NOW, **kwargs)


def test_stranded_attested_promotion_is_uncounted_and_filter_free(tmp_path):
    existing = _stranded()
    resolved, skipped, out_of_scope, changed = _verify_stranded(
        existing,
        tmp_path,
        attested_excludes=("src/*",),
        scoped_files=frozenset({"other.py"}),
    )
    record = existing["i1"]
    assert (resolved, skipped, out_of_scope, changed) == (0, 0, 0, set())
    assert record["resolution_kind"] == "excluded"
    assert record["note"] == "Auto-resolved: file excluded from scan scope"


def test_stranded_promotes_scan_absent_when_unexcluded_and_confirmed(tmp_path):
    """Kills: AUTO_RESOLVED excluded forever even after the fix lands and a
    confirmed detector observes the absence on the now-included file."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded()

    resolved, _, _, _ = _verify_stranded(existing, tmp_path)

    record = existing["i1"]
    assert resolved == 1
    assert record["resolution_kind"] == "scan_absent"
    assert record["resolved_at"] == NOW
    assert is_failure(record, "strict") is False


def test_stranded_promotes_file_deleted_on_import_merge(tmp_path):
    """Kills: blanket import-merge block on the deletion probe -- tree
    evidence promotes on import merges too (non-import-only records)."""
    existing = _stranded(detector="dupes", file="gone.py")

    resolved, _, _, _ = _verify_stranded(
        existing, tmp_path, suspects={"dupes"}, confirmed_detectors=set(), import_merge=True
    )

    assert resolved == 1
    assert existing["i1"]["resolution_kind"] == "file_deleted"


def test_stranded_import_merge_never_promotes_scan_absent(tmp_path):
    """Kills: scan absence claimed by an import merge -- that evidence is
    the scan door's to give, even with a confirmed detector."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded()

    resolved, _, _, _ = _verify_stranded(existing, tmp_path, import_merge=True)

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_stranded_stays_charged_when_coverage_unconfirmed(tmp_path):
    """Kills: absence inferred from a suspect/unconfirmed detector --
    coverage that never ran proves nothing, debt survives."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded()

    resolved, _, _, _ = _verify_stranded(
        existing, tmp_path, suspects={"smells"}, confirmed_detectors=set()
    )

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_stranded_stays_while_still_excluded(tmp_path):
    """Kills: promotion while the current scan still excludes the file --
    no un-exclusion, no recovery (attestation remains the operator door)."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded()

    resolved, _, _, _ = _verify_stranded(existing, tmp_path, exclude=("src/*",))

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_stranded_zone_policy_flips_kind_without_counting(tmp_path):
    """Kills: zone arm demanding detector confirmation or counting the flip
    as newly resolved -- operator policy reclassifies in place."""
    from amussis.engine.contracts.zones import FileZoneMap

    (tmp_path / "live.py").write_text("x = 1\n", encoding="utf-8")
    zone_map = FileZoneMap(["live.py"], [], overrides={"live.py": "config"})
    existing = _stranded(file="live.py")

    resolved, _, _, changed = _verify_stranded(
        existing, tmp_path, zone_map=zone_map, confirmed_detectors=set()
    )

    record = existing["i1"]
    assert resolved == 0
    assert changed == set()
    assert record["resolution_kind"] == "zone_policy"
    assert record["resolved_at"] == _STRANDED_AT
    assert "zone policy now skips" in record["note"]


def test_stranded_zone_policy_blocked_when_suppressed(tmp_path):
    """Kills: zone flip clearing a suppression it must respect."""
    from amussis.engine.contracts.zones import FileZoneMap

    (tmp_path / "live.py").write_text("x = 1\n", encoding="utf-8")
    zone_map = FileZoneMap(["live.py"], [], overrides={"live.py": "config"})
    existing = _stranded(
        file="live.py", suppressed=True, suppressed_at=NOW, suppression_pattern="live.py"
    )

    resolved, _, _, _ = _verify_stranded(
        existing, tmp_path, zone_map=zone_map, confirmed_detectors=set()
    )

    record = existing["i1"]
    assert resolved == 0
    assert record["resolution_kind"] == "scan_excluded"
    assert record.get("suppressed") is True


def test_stranded_zone_policy_blocked_while_still_excluded(tmp_path):
    """Kills: zone flip on a file the current scan still excludes."""
    from amussis.engine.contracts.zones import FileZoneMap

    (tmp_path / "live.py").write_text("x = 1\n", encoding="utf-8")
    zone_map = FileZoneMap(["live.py"], [], overrides={"live.py": "config"})
    existing = _stranded(file="live.py")

    resolved, _, _, _ = _verify_stranded(
        existing,
        tmp_path,
        zone_map=zone_map,
        confirmed_detectors=set(),
        exclude=("live.py",),
    )

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_stranded_deletion_outranks_zone_policy(tmp_path):
    """Kills: zone arm running before the deletion probe -- a gone file
    resolves as file_deleted even when zone policy would also skip it."""
    from amussis.engine.contracts.zones import FileZoneMap

    zone_map = FileZoneMap(["gone.py"], [], overrides={"gone.py": "config"})
    existing = _stranded(detector="dupes", file="gone.py")

    resolved, _, _, _ = _verify_stranded(
        existing, tmp_path, zone_map=zone_map, confirmed_detectors=set()
    )

    assert resolved == 1
    assert existing["i1"]["resolution_kind"] == "file_deleted"


def test_stranded_other_lang_record_not_promoted(tmp_path):
    """Kills: lang gate bypassed by the recovery arm -- another language's
    record is not this scan's to promote."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded(lang="rust")

    resolved, skipped, _, _ = _verify_stranded(existing, tmp_path)

    assert resolved == 0
    assert skipped == 1
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_stranded_import_only_record_not_promoted(tmp_path):
    """Kills: import-only records promoted by scan evidence -- their door
    owns the disposition even when the file is gone."""
    existing = _stranded(detector="dupes", file="gone.py", origin="review_import")

    resolved, _, _, _ = _verify_stranded(existing, tmp_path, confirmed_detectors=set())

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_excluded"


def test_other_auto_resolved_kinds_not_admitted(tmp_path):
    """Kills: carve-out widened to every AUTO_RESOLVED kind -- only
    scan_excluded re-enters the pass; verified kinds stay untouched."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded(resolution_kind="scan_absent")

    resolved, _, _, _ = _verify_stranded(existing, tmp_path)

    assert resolved == 0
    assert existing["i1"]["resolution_kind"] == "scan_absent"
    assert existing["i1"]["resolved_at"] == _STRANDED_AT


def test_stranded_recovers_via_merge_scan(tmp_path):
    """End to end: a stranded record fixed while excluded leaves strict
    debt on the next ordinary merge once unexcluded and confirmed."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    state = empty_state()
    _add(
        state, "smells::src/app.py::x", "smells", file="src/app.py",
        status="auto_resolved", resolution_kind="scan_excluded",
        resolved_at=_STRANDED_AT,
    )

    diff = merge_scan(
        state, [],
        MergeScanOptions(
            lang="python", potentials={"smells": 1}, project_root=str(tmp_path)
        ),
    )

    record = state["work_items"]["smells::src/app.py::x"]
    assert diff["auto_resolved"] == 1
    assert record["resolution_kind"] == "scan_absent"
    assert is_failure(record, "strict") is False


def test_stranded_stays_when_suppressed_despite_confirmed(tmp_path):
    """Kills: scan_absent clearing a live suppression on a stranded record."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    existing = _stranded(
        suppressed=True, suppressed_at=NOW, suppression_pattern="src/*"
    )

    resolved, _, _, _ = _verify_stranded(existing, tmp_path)

    record = existing["i1"]
    assert resolved == 0
    assert record["resolution_kind"] == "scan_excluded"
    assert record.get("suppressed") is True
    assert not (record.get("resolution_attestation") or {}).get("scan_verified")


def test_stranded_stays_outside_narrowed_scan_path(tmp_path):
    """Kills: absence inferred from a scan that never covered the file --
    the narrowed-scope guard holds the record stranded, unverified."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "other").mkdir()
    existing = _stranded()

    resolved, _, out_of_scope, _ = _verify_stranded(
        existing, tmp_path, scan_path="other"
    )

    record = existing["i1"]
    assert resolved == 0
    assert out_of_scope == 0
    assert record["resolution_kind"] == "scan_excluded"
    assert not (record.get("resolution_attestation") or {}).get("scan_verified")
