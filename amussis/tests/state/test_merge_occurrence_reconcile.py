"""Occurrence reconciliation at the merge door (identity contract §4).

Hand-built issue/state dicts only — no scans. The mint side (which ids a
scan emits) is owned elsewhere; here the incoming ids are given and the
merge door must pair old occurrences to new ones deterministically,
re-key survivors in place, and leave unpaired remainders to the existing
absence path (``verify_disappeared`` / suspect guard) untouched.
"""

from __future__ import annotations

from collections.abc import Mapping

from amussis.engine._state.filtering import _reconcile_occurrences
from amussis.engine._state.merge_issues import upsert_issues, verify_disappeared
from amussis.state import MergeScanOptions, empty_state, merge_scan

NOW = "2026-01-02T00:00:00+00:00"
FIRST = "2025-01-01T00:00:00+00:00"


def _issue(fid: str, *, line: int = 1, summary: str = "Unused import: os") -> dict:
    return {
        "id": fid,
        "detector": "unused",
        "file": "a.py",
        "tier": 1,
        "confidence": "high",
        "summary": summary,
        "detail": {"line": line},
        "status": "open",
        "lang": "python",
    }


def _record(fid: str, *, line: int = 1, note: str | None = None, status: str = "open") -> dict:
    rec = _issue(fid, line=line)
    rec.update(
        {
            "note": note,
            "first_seen": FIRST,
            "last_seen": FIRST,
            "resolved_at": None,
            "reopen_count": 0,
            "suppressed": False,
        }
    )
    rec["status"] = status
    return rec


def _state(records: dict[str, dict]) -> dict:
    state = empty_state()
    state["work_items"] = records
    return state


def _scan(state: dict, issues: list[dict], **opts) -> dict:
    return merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="python",
            potentials={"unused": len(issues)},
            record_scan=False,
            **opts,
        ),
    )


# --- §8.1 line-shift survival -------------------------------------------------


def test_line_shift_survival_ids_history_intact_zero_resolutions() -> None:
    bare = "unused::a.py::os"
    other = "unused::a.py::sys"
    existing = {
        bare: _record(bare, line=3, note="triaged: keep"),
        other: _record(other, line=4),
    }
    # Same semantic ids, shifted lines (detail.line moved up one row).
    diff = _scan(_state(existing), [_issue(bare, line=2), _issue(other, line=3, summary="Unused import: sys")])

    assert set(existing) == {bare, other}
    assert existing[bare]["first_seen"] == FIRST
    assert existing[bare]["note"] == "triaged: keep"
    assert existing[bare]["status"] == "open"
    assert diff["auto_resolved"] == 0
    assert diff["new"] == 0


# --- §8.2 fix resolution (count honesty) --------------------------------------


def test_fix_resolution_exactly_the_fixed_records_resolve() -> None:
    a = "unused::a.py::os"
    b = "unused::a.py::sys"
    existing = {a: _record(a), b: _record(b)}
    # `os` fixed: absent from the scan; `sys` still reported.
    diff = _scan(_state(existing), [_issue(b, summary="Unused import: sys")])

    assert existing[a]["status"] == "auto_resolved"
    assert existing[a]["resolution_kind"] == "scan_absent"
    assert existing[b]["status"] == "open"
    assert diff["auto_resolved"] == 1


# --- §8.3 same-slot different defect ------------------------------------------


def test_same_slot_different_defect_old_resolves_new_opens() -> None:
    old = "unused::a.py::os"
    new = "unused::a.py::sys"
    existing = {old: _record(old)}
    diff = _scan(_state(existing), [_issue(new, summary="Unused import: sys")])

    assert existing[old]["status"] == "auto_resolved"
    assert existing[new]["status"] == "open"
    assert existing[new]["first_seen"] != FIRST or "first_seen" in existing[new]
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 1


# --- §8.4 occurrence reconcile --------------------------------------------------


def test_occurrence_reconcile_fix_one_survivor_rekeys_with_history() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {
        bare: _record(bare, line=1, note="first taken"),
        second: _record(second, line=9, note="second taken"),
    }
    # One of the two identical imports fixed: the scan now holds ONE
    # occurrence (bare). Old index 1 pairs to new index 1; the #2 record
    # is the unpaired remainder and resolves absent exactly once.
    diff = _scan(_state(existing), [_issue(bare, line=9)])

    assert set(existing) == {bare, second}
    assert existing[bare]["status"] == "open"
    assert existing[bare]["note"] == "first taken"
    assert existing[bare]["first_seen"] == FIRST
    assert existing[second]["status"] == "auto_resolved"
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 0


def test_occurrence_survivor_rekeys_when_first_occurrence_fixed() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {
        bare: _record(bare, line=1, note="first taken"),
        second: _record(second, line=9, note="second taken"),
    }
    # The scan holds two occurrences again but the survivor that used to
    # be #2 is now reported bare?? No: pairing is by index order, so the
    # incoming bare pairs to old bare and incoming #2 pairs to old #2.
    # The re-key case is: state holds only #2 (first fixed in an earlier
    # scan but the record lingered), scan holds bare -> bare takes over
    # the #2 record's history under the bare key.
    existing2 = {second: _record(second, line=9, note="survivor history")}
    diff = _scan(_state(existing2), [_issue(bare, line=9)])

    assert set(existing2) == {bare}
    assert existing2[bare]["note"] == "survivor history"
    assert existing2[bare]["first_seen"] == FIRST
    assert existing2[bare]["id"] == bare
    assert diff["auto_resolved"] == 0
    assert diff["new"] == 0


def test_occurrence_fix_both_both_resolve() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {bare: _record(bare), second: _record(second, line=9)}
    diff = _scan(_state(existing), [])

    assert existing[bare]["status"] == "auto_resolved"
    assert existing[second]["status"] == "auto_resolved"
    assert diff["auto_resolved"] == 2


def test_reconcile_tolerates_unhashable_disposition_status() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    weird = _record(bare, line=1, note="weird")
    weird["status"] = ["wontfix"]
    existing = {
        bare: weird,
        second: _record(second, line=9, note="keep", status="wontfix"),
    }
    mapping = _reconcile_occurrences(existing, [bare, second])

    assert mapping == {}
    assert existing[bare] is weird
    assert existing[second]["status"] == "wontfix"


def test_reconcile_does_not_rank_non_dict_mapping_carrier() -> None:
    class _Record(Mapping[str, object]):
        def __init__(self, data: dict):
            self._data = data

        def __getitem__(self, key: str) -> object:
            return self._data[key]

        def __iter__(self):
            return iter(self._data)

        def __len__(self) -> int:
            return len(self._data)

    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    carrier = _Record(_record(second, line=9, status="wontfix"))
    existing = {bare: _record(bare, line=1, note="open"), second: carrier}
    mapping = _reconcile_occurrences(existing, [bare])

    assert mapping == {}
    assert existing[bare]["status"] == "open"
    assert existing[second] is carrier


def test_occurrence_extras_open_new() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {bare: _record(bare, note="original")}
    diff = _scan(_state(existing), [_issue(bare), _issue(second, line=9)])

    assert existing[bare]["note"] == "original"
    assert existing[bare]["status"] == "open"
    assert existing[second]["status"] == "open"
    assert diff["new"] == 1
    assert diff["auto_resolved"] == 0


def test_upsert_rekeys_in_place_and_returns_new_current_ids() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {second: _record(second, line=9, note="history")}
    current_ids, new_count, reopened, _by, _ignored, _changed = upsert_issues(
        existing, [_issue(bare, line=9)], [], NOW, lang="python"
    )

    assert current_ids == {bare}
    assert second not in existing
    assert existing[bare]["id"] == bare
    assert existing[bare]["note"] == "history"
    assert existing[bare]["first_seen"] == FIRST
    assert new_count == 0
    assert reopened == 0


def test_upsert_pairing_is_index_order_not_dict_order() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    third = "unused::a.py::os#3"
    # State dict order is deliberately reversed; pairing must follow the
    # #N index order (bare=1, #2=2, #3=3), not insertion order.
    existing = {
        third: _record(third, line=30, note="third"),
        bare: _record(bare, line=10, note="first"),
        second: _record(second, line=20, note="second"),
    }
    # Scan holds two occurrences: bare + #2. Old 1->new 1, old 2->new 2;
    # old #3 is unpaired and stays out of current_ids (absence door).
    current_ids, new_count, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare, line=11), _issue(second, line=21)], [], NOW, lang="python"
    )

    assert current_ids == {bare, second}
    assert existing[bare]["note"] == "first"
    assert existing[second]["note"] == "second"
    assert third in existing  # unresolved here; verify_disappeared owns it
    assert new_count == 0


def test_survivor_keeps_disposition_fields_through_rekey() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    rec = _record(second, line=9)
    rec["reopen_count"] = 3
    existing = {second: rec}
    _scan(_state(existing), [_issue(bare, line=9)])

    assert existing[bare]["reopen_count"] == 3
    assert existing[bare]["first_seen"] == FIRST


def test_no_implicit_completion_of_wontfix_on_rekey() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    rec = _record(second, line=9, status="wontfix")
    rec["resolved_at"] = FIRST
    existing = {second: rec}
    _scan(_state(existing), [_issue(bare, line=9)])

    # The pairing moves the record; it must not resolve/complete it or
    # strip its operator disposition (completion authority untouched).
    assert existing[bare]["status"] == "wontfix"
    assert existing[bare]["resolved_at"] == FIRST


# --- disposition-carrying twins (issue #59) -------------------------------------
#
# Twins are position-free slots: deleting the open twin re-mints the
# wontfix survivor as bare. Index pairing alone would pair the open bare
# record to that survivor (laundering the wontfix into open debt) and
# strand the wontfix #2 unpaired forever. A shrinking unit therefore
# keeps disposition-carrying records ahead of open ones; an evicted
# open record takes a vacated slot and still resolves through absence.


def test_open_twin_deleted_wontfix_survivor_keeps_disposition() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    wontfix = _record(second, line=9, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    open_twin = _record(bare, line=1, note="open twin")
    open_twin["first_seen"] = "2024-06-01T00:00:00+00:00"
    existing = {bare: open_twin, second: wontfix}
    # The physical bare (open) occurrence is deleted; the survivor
    # (formerly #2, line 9) re-mints as bare on rescan.
    diff = _scan(_state(existing), [_issue(bare, line=9)])

    assert set(existing) == {bare, second}
    assert existing[bare]["status"] == "wontfix"
    assert existing[bare]["note"] == "keep: wontfix twin"
    assert existing[bare]["resolved_at"] == FIRST
    assert existing[bare]["first_seen"] == FIRST
    assert existing[second]["status"] == "auto_resolved"
    assert existing[second]["resolution_kind"] == "scan_absent"
    assert existing[second]["first_seen"] == "2024-06-01T00:00:00+00:00"
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 0


def test_open_twin_deleted_wontfix_bare_survivor_keeps_disposition() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    wontfix = _record(bare, line=1, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    open_twin = _record(second, line=9, note="open twin")
    open_twin["first_seen"] = "2024-06-01T00:00:00+00:00"
    existing = {bare: wontfix, second: open_twin}
    # Symmetric placement: the physical #2 (open) occurrence is deleted;
    # the wontfix bare survivor re-mints as bare on rescan.
    diff = _scan(_state(existing), [_issue(bare, line=1)])

    assert set(existing) == {bare, second}
    assert existing[bare]["status"] == "wontfix"
    assert existing[bare]["note"] == "keep: wontfix twin"
    assert existing[bare]["resolved_at"] == FIRST
    assert existing[second]["status"] == "auto_resolved"
    assert existing[second]["resolution_kind"] == "scan_absent"
    assert existing[second]["first_seen"] == "2024-06-01T00:00:00+00:00"
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 0


def test_false_positive_twin_wins_pairing_over_open() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    attested = _record(second, line=9, note="attested twin", status="false_positive")
    attested["resolved_at"] = FIRST
    existing = {bare: _record(bare, line=1, note="open twin"), second: attested}
    # The open twin is deleted; the false-positive survivor re-mints bare.
    # The attested record wins the slot (and reopens on reappearance when
    # not canonical, the standard semantics); the evicted open record
    # auto-resolves absent, leaving one open record for one defect.
    diff = _scan(_state(existing), [_issue(bare, line=9)])

    assert set(existing) == {bare, second}
    assert existing[bare]["status"] == "open"
    assert existing[bare]["reopen_count"] == 1
    assert existing[bare]["first_seen"] == FIRST
    assert existing[second]["status"] == "auto_resolved"
    assert existing[second]["resolution_kind"] == "scan_absent"
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 0


def test_three_twins_wontfix_takes_bare_slot_on_shrink() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    third = "unused::a.py::os#3"
    open_one = _record(bare, line=1, note="open one")
    open_one["first_seen"] = "2023-01-01T00:00:00+00:00"
    wontfix = _record(second, line=9, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    existing = {
        bare: open_one,
        second: wontfix,
        third: _record(third, line=20, note="open three"),
    }
    # The unit shrinks 3 -> 2 (the earliest open twin deleted): the
    # disposition record must take the earliest incoming slot itself,
    # not merely survive on its old #2 slot while the open record
    # keeps bare.
    diff = _scan(_state(existing), [_issue(bare, line=9), _issue(second, line=20)])

    assert set(existing) == {bare, second, third}
    assert existing[bare]["status"] == "wontfix"
    assert existing[bare]["note"] == "keep: wontfix twin"
    assert existing[bare]["resolved_at"] == FIRST
    assert existing[second]["status"] == "open"
    assert existing[second]["first_seen"] == "2023-01-01T00:00:00+00:00"
    assert existing[third]["status"] == "auto_resolved"
    assert existing[third]["resolution_kind"] == "scan_absent"
    assert diff["auto_resolved"] == 1
    assert diff["new"] == 0


def test_triple_shrink_parks_evicted_without_overwriting_sibling() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    third = "unused::a.py::os#3"
    open_one = _record(bare, line=1, note="open one")
    open_one["first_seen"] = "2023-01-01T00:00:00+00:00"
    open_two = _record(second, line=9, note="open two")
    open_two["first_seen"] = "2024-06-01T00:00:00+00:00"
    wontfix = _record(third, line=20, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    existing = {bare: open_one, second: open_two, third: wontfix}
    # 3 -> 1 shrink: the wontfix record takes the bare slot. The evicted
    # bare record must park on a slot vacated by a kept record (#3), not
    # on a still-occupied sibling slot (#2) — all three records survive,
    # both opens resolving absent.
    diff = _scan(_state(existing), [_issue(bare, line=20)])

    assert set(existing) == {bare, second, third}
    assert existing[bare]["status"] == "wontfix"
    assert existing[bare]["note"] == "keep: wontfix twin"
    assert existing[second]["status"] == "auto_resolved"
    assert existing[second]["resolution_kind"] == "scan_absent"
    assert existing[second]["first_seen"] == "2024-06-01T00:00:00+00:00"
    assert existing[third]["status"] == "auto_resolved"
    assert existing[third]["resolution_kind"] == "scan_absent"
    assert existing[third]["first_seen"] == "2023-01-01T00:00:00+00:00"
    assert diff["auto_resolved"] == 2
    assert diff["new"] == 0


def test_equal_count_scan_does_not_reorder_disposition_twin() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    wontfix = _record(second, line=9, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    existing = {bare: _record(bare, line=1, note="open one"), second: wontfix}
    # Nothing deleted (both occurrences still reported): pairing must not
    # churn slots just because a disposition exists — index order stands.
    diff = _scan(_state(existing), [_issue(bare, line=1), _issue(second, line=9)])

    assert set(existing) == {bare, second}
    assert existing[bare]["status"] == "open"
    assert existing[bare]["note"] == "open one"
    assert existing[second]["status"] == "wontfix"
    assert existing[second]["note"] == "keep: wontfix twin"
    assert diff["auto_resolved"] == 0
    assert diff["new"] == 0


def test_evicted_open_twin_held_when_detector_suspect() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    wontfix = _record(second, line=9, note="keep: wontfix twin", status="wontfix")
    wontfix["resolved_at"] = FIRST
    existing = {bare: _record(bare, line=1, note="open twin"), second: wontfix}
    current_ids, _n, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare, line=9)], [], NOW, lang="python"
    )
    resolved, _lang, _oos, _det = verify_disappeared(
        existing,
        current_ids,
        {"unused"},
        NOW,
        lang="python",
        scan_path=None,
        confirmed_detectors=set(),
    )

    # The wontfix record took the survivor slot; the evicted open record
    # survives on the vacated slot and the suspect guard holds it open
    # (absence inference must not resolve it on an unconfirmed scan).
    assert resolved == 0
    assert existing[bare]["status"] == "wontfix"
    assert existing[second]["status"] == "open"


# --- suspect guard interaction (§5: absence path not weakened) -----------------


def test_unpaired_remainder_held_when_detector_suspect() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {bare: _record(bare), second: _record(second, line=9)}
    # Scan reports one occurrence, but the detector is suspect (did not
    # demonstrably run clean): the unpaired #2 must NOT resolve.
    current_ids, _n, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare)], [], NOW, lang="python"
    )
    resolved, _lang, _oos, _det = verify_disappeared(
        existing,
        current_ids,
        {"unused"},
        NOW,
        lang="python",
        scan_path=None,
        confirmed_detectors=set(),
    )

    assert resolved == 0
    assert existing[second]["status"] == "open"
    assert existing[bare]["status"] == "open"


def test_unpaired_remainder_resolves_when_detector_confirmed() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    existing = {bare: _record(bare), second: _record(second, line=9)}
    current_ids, _n, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare)], [], NOW, lang="python"
    )
    resolved, _lang, _oos, _det = verify_disappeared(
        existing,
        current_ids,
        set(),
        NOW,
        lang="python",
        scan_path=None,
        confirmed_detectors={"unused"},
    )

    assert resolved == 1
    assert existing[second]["status"] == "auto_resolved"
    assert existing[second]["resolution_kind"] == "scan_absent"
    assert existing[bare]["status"] == "open"


# --- fingerprint suppression across a re-key -----------------------------------
#
# A record suppressed under an exact ``#2`` pattern must stay suppressed
# when it re-keys to bare: the fingerprint rebuild and the legacy-merge
# snapshot read the records BEFORE the upsert loop, so occurrence
# reconciliation must run before both, or the rebuilt fingerprint map
# stays keyed by the old id and the incoming bare id misses it.


def test_fingerprint_suppressed_record_stays_suppressed_through_rekey() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    rec = _record(second, line=9)
    rec["suppressed"] = True
    rec["suppressed_at"] = FIRST
    rec["suppression_pattern"] = second
    existing = {second: rec}
    _current, _n, _r, _b, ignored, _c = upsert_issues(
        existing, [_issue(bare, line=9)], [second], NOW, lang="python"
    )

    assert set(existing) == {bare}
    assert existing[bare]["suppressed"] is True
    assert existing[bare]["suppression_pattern"] == second
    assert ignored == 1


def test_bare_baseline_fingerprint_suppression_unchanged() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    rec = _record(bare)
    rec["suppressed"] = True
    rec["suppressed_at"] = FIRST
    rec["suppression_pattern"] = second
    existing = {bare: rec}
    _current, _n, _r, _b, ignored, _c = upsert_issues(
        existing, [_issue(bare)], [second], NOW, lang="python"
    )

    assert existing[bare]["suppressed"] is True
    assert ignored == 1


# --- numeric occurrence order + gap + duplicate payload -------------------------


def test_occurrence_pairing_is_numeric_not_lexical() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    tenth = "unused::a.py::os#10"
    # #10 lex-sorts before #2 ("os#10" < "os#2"); pairing must use the
    # integer index so old #2 pairs to the incoming bare survivor.
    existing = {
        tenth: _record(tenth, line=10, note="tenth"),
        second: _record(second, line=2, note="second"),
    }
    current_ids, new_count, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare, line=2)], [], NOW, lang="python"
    )

    assert current_ids == {bare}
    assert existing[bare]["note"] == "second"
    assert existing[tenth]["note"] == "tenth"  # unpaired: absence door owns it
    assert new_count == 0


def test_occurrence_gap_pairs_by_position() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    third = "unused::a.py::os#3"
    # Contract §4 pairs by position within the unit, not by equal index:
    # old {bare, #3} against new {bare, #2} pairs #3 -> #2 (second
    # survivor keeps its history under the new suffix).
    existing = {
        bare: _record(bare, line=1, note="first"),
        third: _record(third, line=3, note="third"),
    }
    current_ids, new_count, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare, line=1), _issue(second, line=3)], [], NOW, lang="python"
    )

    assert current_ids == {bare, second}
    assert existing[bare]["note"] == "first"
    assert existing[second]["note"] == "third"
    assert third not in existing
    assert new_count == 0


def test_duplicate_incoming_ids_do_not_evict_records() -> None:
    bare = "unused::a.py::os"
    second = "unused::a.py::os#2"
    # A malformed payload repeating the bare id must not pair old #2
    # onto the second bare copy and silently drop old bare's record:
    # the second copy is an exact-id refresh, not a new occurrence.
    existing = {
        bare: _record(bare, line=1, note="first"),
        second: _record(second, line=9, note="second"),
    }
    current_ids, new_count, _r, _b, _i, _c = upsert_issues(
        existing, [_issue(bare, line=1), _issue(bare, line=1)], [], NOW, lang="python"
    )

    assert current_ids == {bare}
    assert existing[bare]["note"] == "first"
    assert existing[second]["note"] == "second"
    assert new_count == 0


def test_rekey_remaps_merge_links_on_other_records() -> None:
    bare_os = "unused::a.py::os"
    second_os = "unused::a.py::os#2"
    bare_sys = "unused::a.py::sys"
    second_sys = "unused::a.py::sys#2"
    primary = _record(second_sys, line=2)
    primary["detail"] = {"merged_from": [second_os]}
    duplicate = _record(second_os, line=9)
    duplicate["status"] = "auto_resolved"
    duplicate["resolution_attestation"] = {"kind": "issue_merge", "merged_into": second_sys}
    existing = {second_sys: primary, second_os: duplicate}
    _scan(
        _state(existing),
        [_issue(bare_os, line=9), _issue(bare_sys, line=2, summary="Unused import: sys")],
    )

    # Both records re-keyed; cross-references must follow them or the
    # deferred-merge pass can no longer find the group edges.
    assert set(existing) == {bare_os, bare_sys}
    assert existing[bare_sys]["detail"]["merged_from"] == [bare_os]
    assert existing[bare_os]["resolution_attestation"]["merged_into"] == bare_sys
