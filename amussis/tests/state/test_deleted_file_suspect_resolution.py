"""Deletion evidence outranks the suspect guard for open findings.

The suspect wall in ``verify_disappeared`` exists to stop absence inference:
a detector that did not run proves nothing by staying silent. A
``os.path.exists`` probe is not absence inference — it is a tree fact the
merge can check without reading any code, and a file that no longer exists
cannot yield its finding again. So an open record on a deleted file must
resolve as ``file_deleted`` even when its detector is suspect (slow phase
skipped via ``--skip-slow``, a phase that crashed without a coverage record,
or a reduced-coverage detector absent from ``potentials``).

Regression for triage weakness #5's residual: deleted files persisting as
unmarked open findings whenever their detector did not run.
"""

from __future__ import annotations

from amussis.state import MergeScanOptions, empty_state, merge_scan
from amussis.tests.state.test_state import _make_raw_issue

def _add(
    state,
    issue_id: str,
    detector: str,
    *,
    file: str = "gone.py",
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

def _suspect_merge_options(tmp_path, *, import_merge: bool = False) -> MergeScanOptions:
    """``dupes`` ran neither (absent from potentials) nor reported -> suspect."""
    return MergeScanOptions(
        lang="python",
        potentials={"smells": 3},
        project_root=str(tmp_path),
        import_merge=import_merge,
    )

def test_suspect_detector_still_resolves_a_deleted_file(tmp_path):
    """A skipped phase's open finding on a deleted file must not linger unmarked."""
    state = empty_state()
    _add(state, "dupes::gone.py::old", "dupes")

    diff = merge_scan(state, [], _suspect_merge_options(tmp_path))

    record = state["work_items"]["dupes::gone.py::old"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"
    assert "no longer exists" in record["note"]

def test_suspect_detector_absence_stays_blocked_when_file_exists(tmp_path):
    """The guard holds for existing files: no absence claim from a silent detector."""
    (tmp_path / "gone.py").write_text("", encoding="utf-8")
    state = empty_state()
    _add(state, "dupes::gone.py::old", "dupes")

    diff = merge_scan(state, [], _suspect_merge_options(tmp_path))

    record = state["work_items"]["dupes::gone.py::old"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert record.get("resolution_kind") is None

def test_suspect_detector_deletion_resolves_outside_narrowed_scope(tmp_path):
    """Deletion is a project-tree fact, so it wins over the narrowed-scope skip."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "src").mkdir()
    state = empty_state()
    _add(state, "dupes::docs/gone.py::old", "dupes", file="docs/gone.py")

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials={"smells": 3},
            project_root=str(tmp_path),
            scan_path="src",
        ),
    )

    record = state["work_items"]["dupes::docs/gone.py::old"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"

def test_manual_disposition_on_deleted_file_stays_put(tmp_path):
    """Deletion never corroborates or flips a manual disposition."""
    state = empty_state()
    _add(state, "dupes::gone.py::old", "dupes", status="wontfix")

    merge_scan(state, [], _suspect_merge_options(tmp_path))

    record = state["work_items"]["dupes::gone.py::old"]
    assert record["status"] == "wontfix"
    assert record.get("resolution_kind") is None
    attestation = record.get("resolution_attestation") or {}
    assert attestation.get("scan_verified") is not True

def test_review_import_records_are_immune_to_deletion(tmp_path):
    """Project-level review records (file ".") never resolve as file_deleted."""
    state = empty_state()
    _add(state, "review::.::naming", "review", file=".")

    diff = merge_scan(state, [], _suspect_merge_options(tmp_path))

    record = state["work_items"]["review::.::naming"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"

def test_import_merge_leaves_review_records_to_the_import_gate(tmp_path):
    """An import merge must not resolve user-held review work via the probe.

    The import door keeps its own disposition machinery
    (``preserve_open_issue_ids``, ``auto_resolve_review_issues``,
    stale-holistic bookkeeping). If an import claimed review records through
    this probe, it would silently resolve user-held work and the queue would
    unblock without the user's hand.
    """
    state = empty_state()
    issue = _add(state, "review::gone.py::naming", "review", file="gone.py")
    issue["origin"] = "review_import"

    diff = merge_scan(
        state, [], _suspect_merge_options(tmp_path, import_merge=True)
    )

    record = state["work_items"]["review::gone.py::naming"]
    assert diff["auto_resolved"] == 0
    assert record["status"] == "open"
    assert record.get("resolution_kind") is None

def test_scan_merge_resolves_deleted_review_finding(tmp_path):
    """A scan is the only door that can prove a reviewed file is gone.

    Per-file re-imports only dispose files they re-imported, and stale
    holistic bookkeeping only touches holistic records, so a review finding
    whose file vanished would otherwise persist forever — the weakness this
    wave fixes. The scan's tree probe resolves it as ``file_deleted``.
    """
    state = empty_state()
    issue = _add(state, "review::gone.py::naming", "review", file="gone.py")
    issue["origin"] = "review_import"

    diff = merge_scan(state, [], _suspect_merge_options(tmp_path))

    record = state["work_items"]["review::gone.py::naming"]
    assert diff["auto_resolved"] == 1
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"
