"""Absent-language state reconciliation (deleted-file sweep).

When every source file of a language is deleted, the language is never
detected again, its ``state-<lang>.json`` stops being merged, and its
file-anchored findings persist as unmarked open records. The scan command's
absent-language sweep verifies those recorded files against the tree: open
findings on files that no longer exist resolve as ``file_deleted``, and
nothing else is claimed — no absence, no scan metadata, no manual
dispositions, no review-import records.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.scan import absent_language_reconcile as mod
from amussis.app.commands.scan.cmd import _reconcile_absent_languages
from amussis.engine._plan.schema import empty_plan
from amussis.engine._scoring.policy.core import is_failure
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_state import load_plan, save_plan
from amussis.state_io import save_state
from amussis.tests.state.test_state import _make_raw_issue

def _open_issue(fid: str, file: str, *, lang: str = "python") -> dict:
    return _make_raw_issue(fid, detector="smells", file=file, lang=lang)

_SCANNED_AT = "2025-06-01T00:00:00+00:00"

def _write_state(root: Path, lang: str, issues: list[dict]) -> Path:
    """Persist a scanned-looking state (a real one always has last_scan).

    Without scan metadata, ``load_state`` treats the document as never-scanned
    and lets a saved plan reconstruct over it — a recovery path, not what a
    scan-written state file looks like.
    """
    state = empty_state()
    state["last_scan"] = _SCANNED_AT
    for issue in issues:
        state["work_items"][issue["id"]] = issue
    state_path = root / ".amussis" / f"state-{lang}.json"
    save_state(state, state_path)
    return state_path

def _record(state_path: Path, issue_id: str) -> dict:
    document = json.loads(state_path.read_text(encoding="utf-8"))
    return document["work_items"][issue_id]

def test_absent_language_state_resolves_deleted_file_findings(
    tmp_path, set_project_root
):
    """No <lang> sources left + gone file -> open finding marked file_deleted."""
    root = set_project_root
    state_path = _write_state(
        root, "python", [_open_issue("smells::gone.py::dead", "gone.py")]
    )
    before = json.loads(state_path.read_text(encoding="utf-8"))

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert len(summaries) == 1
    assert "state-python.json" in summaries[0]
    document = json.loads(state_path.read_text(encoding="utf-8"))
    record = document["work_items"]["smells::gone.py::dead"]
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"
    assert "no longer exists" in record["note"]
    assert document["scan_count"] == before["scan_count"]
    assert document.get("scan_history") == before.get("scan_history")
    assert document.get("potentials") == before.get("potentials")

def test_review_import_records_survive_the_sweep(tmp_path, set_project_root):
    """Project-level review records (file ".") are not deletion-resolvable."""
    root = set_project_root
    state_path = _write_state(
        root,
        "python",
        [
            _open_issue("smells::gone.py::dead", "gone.py"),
            _make_raw_issue(
                "review::.::naming", detector="review", file=".", lang="python"
            ),
        ],
    )

    mod.reconcile_absent_language_states(root, ".")

    document = json.loads(state_path.read_text(encoding="utf-8"))
    assert document["work_items"]["smells::gone.py::dead"]["status"] == "auto_resolved"
    assert document["work_items"]["review::.::naming"]["status"] == "open"

def test_present_language_state_is_left_alone(tmp_path, set_project_root):
    """A language with sources under the path is never swept."""
    root = set_project_root
    (root / "keep.py").write_text("x = 1\n", encoding="utf-8")
    state_path = _write_state(
        root, "python", [_open_issue("smells::keep.py::x", "keep.py")]
    )

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert summaries == []
    assert _record(state_path, "smells::keep.py::x")["status"] == "open"

def test_root_sweep_covers_a_narrower_state_scope(tmp_path, set_project_root):
    """A root scan proves absence under every narrower scope it contains."""
    root = set_project_root
    state = empty_state()
    state["last_scan"] = _SCANNED_AT
    state["scan_path"] = "src"
    state["work_items"]["smells::src/gone.py::dead"] = _open_issue(
        "smells::src/gone.py::dead", "src/gone.py"
    )
    state_path = root / ".amussis" / "state-python.json"
    save_state(state, state_path)

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert len(summaries) == 1
    record = _record(state_path, "smells::src/gone.py::dead")
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"


def test_narrow_sweep_does_not_cover_a_broader_state_scope(tmp_path, set_project_root):
    """A scan of one subtree says nothing about files outside it."""
    root = set_project_root
    state_path = _write_state(
        root, "python", [_open_issue("smells::gone.py::dead", "gone.py")]
    )

    summaries = mod.reconcile_absent_language_states(root, "src")

    assert summaries == []
    assert _record(state_path, "smells::gone.py::dead")["status"] == "open"

def test_unknown_language_state_file_is_left_alone(tmp_path, set_project_root):
    """A state file naming an unregistered language is skipped, not deleted."""
    root = set_project_root
    state_path = root / ".amussis" / "state-klingon.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "work_items": {
                    "smells::gone.py::dead": _open_issue(
                        "smells::gone.py::dead", "gone.py"
                    )
                }
            }
        ),
        encoding="utf-8",
    )

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert summaries == []
    assert _record(state_path, "smells::gone.py::dead")["status"] == "open"

def test_finderless_language_state_is_left_alone(
    tmp_path, set_project_root, monkeypatch
):
    """Emptiness cannot be proved without a file finder, so no sweep."""
    root = set_project_root
    monkeypatch.setattr(mod, "available_langs", lambda: ["fakelang"])
    monkeypatch.setattr(
        mod, "get_lang", lambda name: SimpleNamespace(name=name, file_finder=None)
    )
    monkeypatch.setattr(mod, "detect_present_languages", lambda path: [])
    state_path = root / ".amussis" / "state-fakelang.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "work_items": {
                    "smells::gone.py::dead": _open_issue(
                        "smells::gone.py::dead", "gone.py"
                    )
                }
            }
        ),
        encoding="utf-8",
    )

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert summaries == []
    assert _record(state_path, "smells::gone.py::dead")["status"] == "open"

def test_unparsable_state_is_left_untouched(tmp_path, set_project_root):
    """A corrupt document is never the sweep's to replace."""
    root = set_project_root
    state_path = root / ".amussis" / "state-python.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{not json", encoding="utf-8")

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert summaries == []
    assert state_path.read_text(encoding="utf-8") == "{not json"

def test_plan_references_to_swept_findings_are_superseded(
    tmp_path, set_project_root
):
    """Queue references to swept findings supersede; sibling-language ids keep."""
    root = set_project_root
    _write_state(
        root, "python", [_open_issue("smells::gone.py::dead", "gone.py")]
    )
    (root / "keep.js").write_text("export const x = 1;\n", encoding="utf-8")
    _write_state(
        root,
        "javascript",
        [_open_issue("smells::keep.js::x", "keep.js", lang="javascript")],
    )
    plan_path = root / ".amussis" / "plan.json"
    plan = empty_plan()
    plan["queue_order"] = ["smells::gone.py::dead", "smells::keep.js::x"]
    plan["overrides"] = {
        "smells::gone.py::dead": {"issue_id": "smells::gone.py::dead"},
        "smells::keep.js::x": {"issue_id": "smells::keep.js::x"},
    }
    save_plan(plan, plan_path)

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert len(summaries) == 1
    reloaded = load_plan(plan_path)
    assert "smells::gone.py::dead" in reloaded["superseded"]
    assert "smells::gone.py::dead" not in reloaded["queue_order"]
    assert "smells::keep.js::x" in reloaded["queue_order"]

def test_manual_disposition_in_absent_language_stays_put(tmp_path, set_project_root):
    """Deletion never flips a wontfix, with or without a scan behind it."""
    root = set_project_root
    wontfix = _open_issue("smells::gone.py::dead", "gone.py")
    wontfix["status"] = "wontfix"
    state_path = _write_state(root, "python", [wontfix])

    mod.reconcile_absent_language_states(root, ".")

    record = _record(state_path, "smells::gone.py::dead")
    assert record["status"] == "wontfix"
    attestation = record.get("resolution_attestation") or {}
    assert attestation.get("scan_verified") is not True

def test_surviving_file_records_resolve_lang_absent(
    tmp_path, set_project_root, monkeypatch
):
    """Finder-empty language: surviving-file OPEN records resolve lang_absent.

    The python finder finds nothing, so no detector will ever run for the
    language again: finder-emptiness is direct tree evidence (same class
    as file_deleted). Manual dispositions and project-level review records
    stay untouched.
    """
    root = set_project_root
    (root / "keep.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(mod, "detect_present_languages", lambda path: [])
    wontfix = _open_issue("smells::keep.py::y", "keep.py")
    wontfix["status"] = "wontfix"
    state_path = _write_state(
        root,
        "python",
        [
            _open_issue("smells::keep.py::x", "keep.py"),
            wontfix,
            _make_raw_issue(
                "review::.::naming", detector="review", file=".", lang="python"
            ),
        ],
    )

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert len(summaries) == 1
    assert "state-python.json" in summaries[0]
    assert "no sources left" in summaries[0]
    assert "language absent" in summaries[0]
    record = _record(state_path, "smells::keep.py::x")
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "lang_absent"
    assert is_failure(record, "strict") is False
    assert _record(state_path, "smells::keep.py::y")["status"] == "wontfix"
    assert _record(state_path, "review::.::naming")["status"] == "open"

def _sweep_args(**overrides) -> SimpleNamespace:
    defaults = {"state": None, "_by_language_child": False, "path": "."}
    defaults.update(overrides)
    return SimpleNamespace(**defaults)

def test_reconcile_helper_skips_explicit_state(monkeypatch, tmp_path):
    """An explicit --state pins this invocation to one file; no sibling sweep."""
    calls: list[tuple] = []
    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd.reconcile_absent_language_states",
        lambda *a: calls.append(a) or [],
    )
    _reconcile_absent_languages(_sweep_args(state="custom.json"), tmp_path, ".")
    assert calls == []

def test_reconcile_helper_skips_by_language_children(monkeypatch, tmp_path):
    """--by-language children do not sweep; the wrapper reconciles once."""
    calls: list[tuple] = []
    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd.reconcile_absent_language_states",
        lambda *a: calls.append(a) or [],
    )
    _reconcile_absent_languages(
        _sweep_args(_by_language_child=True), tmp_path, "."
    )
    assert calls == []

def test_reconcile_helper_prints_summaries(monkeypatch, capsys, tmp_path):
    """Sweep summaries surface in scan output."""
    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd.reconcile_absent_language_states",
        lambda *a: ["reconciled state-python.json: 1 finding(s)"],
    )
    _reconcile_absent_languages(_sweep_args(), tmp_path, ".")
    out = capsys.readouterr().out
    assert "state-python.json" in out

def test_reconcile_helper_swallows_sweep_failures(monkeypatch, tmp_path):
    """A broken sweep must not fail the scan that invoked it."""
    def _boom(*_a):
        raise RuntimeError("sweep exploded")

    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd.reconcile_absent_language_states", _boom
    )
    assert _reconcile_absent_languages(_sweep_args(), tmp_path, ".") is None  # must not raise

def test_state_is_persisted_before_plan_references_are_superseded(
    monkeypatch, tmp_path, set_project_root
):
    """The scan's own order: state first, then the plan that describes it.

    If the plan committed first and the state write failed, queue_order would
    be pruned while the findings were still open on disk.
    """
    root = set_project_root
    _write_state(
        root, "python", [_open_issue("smells::gone.py::dead", "gone.py")]
    )
    plan_path = root / ".amussis" / "plan.json"
    plan = empty_plan()
    plan["queue_order"] = ["smells::gone.py::dead"]
    plan["overrides"] = {
        "smells::gone.py::dead": {"issue_id": "smells::gone.py::dead"}
    }
    save_plan(plan, plan_path)

    order: list[str] = []
    real_save_state = mod.save_state
    real_save_plan = mod.save_plan

    def _save_state(*args, **kwargs):
        order.append("state")
        return real_save_state(*args, **kwargs)

    def _save_plan(*args, **kwargs):
        order.append("plan")
        return real_save_plan(*args, **kwargs)

    monkeypatch.setattr(mod, "save_state", _save_state)
    monkeypatch.setattr(mod, "save_plan", _save_plan)

    summaries = mod.reconcile_absent_language_states(root, ".")

    assert len(summaries) == 1
    assert order == ["state", "plan"]

def test_by_language_all_absent_sweeps_before_refusing(
    monkeypatch, tmp_path, set_project_root
):
    """``scan --by-language`` with no languages left still sweeps stale states."""
    from amussis.app.commands.scan import cmd as scan_cmd

    root = set_project_root
    state_path = _write_state(
        root, "python", [_open_issue("smells::gone.py::dead", "gone.py")]
    )
    monkeypatch.setattr(scan_cmd, "detect_present_languages", lambda _path: [])
    args = SimpleNamespace(
        path=str(root), state=None, _by_language_child=False
    )

    with pytest.raises(scan_cmd.CommandError):
        scan_cmd._cmd_scan_by_language(args)

    record = _record(state_path, "smells::gone.py::dead")
    assert record["status"] == "auto_resolved"
    assert record["resolution_kind"] == "file_deleted"


def test_deeply_nested_sibling_is_unreadable_and_left_untouched(
    tmp_path: Path,
) -> None:
    """``RecursionError`` on a sibling must fail closed, not abort the sweep."""
    sibling = tmp_path / "state-rust.json"
    sibling.write_text("[" * 200_000 + "]" * 200_000)
    before = sibling.read_bytes()

    assert mod._looks_like_state_document(sibling) is False

    assert sibling.read_bytes() == before
