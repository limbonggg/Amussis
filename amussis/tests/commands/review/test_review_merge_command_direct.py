"""Direct behavior tests for review merge command flow."""

from __future__ import annotations

import argparse
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.base.exception_sets import EXIT_USAGE, UsageError
import amussis.app.commands.review.merge as merge_mod
import amussis.intelligence.review.merge_decision as merge_decision
from amussis.engine._state.merge_issues import upsert_issues


def _holistic_review_issue(
    *,
    name: str,
    summary: str,
    related_files: list[str],
    file_path: str = "src/sample.py",
    dimension: str = "api_surface_coherence",
) -> dict:
    return state_mod.make_issue(
        "review",
        file_path,
        name,
        tier=1,
        confidence="high",
        summary=summary,
        detail={
            "holistic": True,
            "dimension": dimension,
            "related_files": related_files,
            "evidence": [f"evidence::{name}"],
            "suggestion": f"suggestion::{name}",
        },
    )


def _concern_issue(
    *,
    name: str,
    summary: str,
    related_files: list[str],
    verdict: str | None = "confirmed",
    dimension: str = "cross_module_architecture",
) -> dict:
    detail = {
        "holistic": True,
        "dimension": dimension,
        "related_files": related_files,
        "evidence": [f"evidence::{name}"],
        "suggestion": f"suggestion::{name}",
    }
    if verdict is not None:
        detail["concern_verdict"] = verdict
    return state_mod.make_issue(
        "concerns",
        "src/api/orders.ts",
        f"concern::{dimension}::{name}",
        tier=1,
        confidence="high",
        summary=summary,
        detail=detail,
    )


def _runtime_with_state(state: dict, state_path: Path) -> SimpleNamespace:
    return SimpleNamespace(state=state, state_path=state_path)


def test_do_merge_dry_run_reports_groups_without_persisting(
    monkeypatch,
    capsys,
    tmp_path: Path,
) -> None:
    first = _holistic_review_issue(
        name="issue-a",
        summary="Command helper error contract drift",
        related_files=["amussis/app/commands/helpers/runtime.py"],
    )
    second = _holistic_review_issue(
        name="issue-b",
        summary="Command helper failure contract drift",
        related_files=["amussis/app/commands/helpers/runtime.py"],
    )
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda *_a, **_k: None)
    monkeypatch.setattr(
        merge_mod,
        "mutate_state",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("dry-run must not enter the write door")
        ),
    )

    args = argparse.Namespace(similarity=0.3, dry_run=True)
    merge_mod.do_merge(args)

    assert state["work_items"][first["id"]]["status"] == "open"
    assert state["work_items"][second["id"]]["status"] == "open"
    assert not runtime.state_path.exists()
    assert "Dry run only" in capsys.readouterr().out


def test_do_merge_marks_duplicates_and_persists_state(
    monkeypatch, tmp_path: Path
) -> None:
    first = _holistic_review_issue(
        name="issue-a",
        summary="Resolve command helper error contract drift",
        related_files=["amussis/app/commands/resolve/plan_load.py"],
    )
    second = _holistic_review_issue(
        name="issue-b",
        summary="Resolve command helper contract drift",
        related_files=["amussis/app/commands/resolve/plan_load.py"],
    )
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    state_mod.save_state(state, runtime.state_path)
    query_payloads: list[dict] = []

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {"summary": "narrative"})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda payload: query_payloads.append(payload))
    monkeypatch.setattr(merge_mod, "utc_now", lambda: "2026-03-10T12:00:00+00:00")

    args = argparse.Namespace(similarity=0.3, dry_run=False)
    merge_mod.do_merge(args)

    persisted = state_mod.load_state(runtime.state_path)
    assert query_payloads and query_payloads[0]["duplicates_merged"] == 1

    open_issues = [
        issue for issue in persisted["work_items"].values() if issue["status"] == "open"
    ]
    auto_resolved = [
        issue
        for issue in persisted["work_items"].values()
        if issue["status"] == "auto_resolved"
    ]
    assert len(open_issues) == 1
    assert len(auto_resolved) == 1

    primary = open_issues[0]
    duplicate = auto_resolved[0]
    assert duplicate["note"] == f"merged into {primary['id']}"
    assert duplicate["resolution_attestation"]["kind"] == "issue_merge"
    assert primary["detail"]["merged_at"] == "2026-03-10T12:00:00+00:00"
    assert primary["detail"]["merged_from"] == [duplicate["id"]]


def _duplicate_concern_pair(*, verdict: str | None = "confirmed") -> tuple[dict, dict]:
    first = _concern_issue(
        name="issue-a",
        summary="Request handlers mutate persistence records directly",
        related_files=["src/api/orders.ts", "src/storage/orders.ts"],
        verdict=verdict,
    )
    second = _concern_issue(
        name="issue-b",
        summary="Request handlers mutate persistence records directly",
        related_files=["src/api/orders.ts", "src/storage/orders.ts"],
        verdict=verdict,
    )
    return first, second


def test_do_merge_dry_run_includes_duplicate_confirmed_concerns(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    first, second = _duplicate_concern_pair()
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda *_a, **_k: None)

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=True))

    out = capsys.readouterr().out
    assert "Merge groups: 1" in out
    assert first["id"] in out and second["id"] in out
    assert "Dry run only" in out
    assert state["work_items"][first["id"]]["status"] == "open"
    assert state["work_items"][second["id"]]["status"] == "open"
    assert not runtime.state_path.exists()


def test_do_merge_persists_duplicate_confirmed_concern_merge(
    monkeypatch, tmp_path: Path
) -> None:
    first, second = _duplicate_concern_pair()
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    state_mod.save_state(state, runtime.state_path)
    query_payloads: list[dict] = []
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda payload: query_payloads.append(payload))
    monkeypatch.setattr(merge_mod, "utc_now", lambda: "2026-03-10T12:00:00+00:00")

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=False))

    persisted = state_mod.load_state(runtime.state_path)
    open_issues = [
        issue for issue in persisted["work_items"].values() if issue["status"] == "open"
    ]
    auto_resolved = [
        issue
        for issue in persisted["work_items"].values()
        if issue["status"] == "auto_resolved"
    ]
    assert len(open_issues) == 1
    assert len(auto_resolved) == 1
    assert open_issues[0]["detector"] == "concerns"
    assert auto_resolved[0]["detector"] == "concerns"
    assert query_payloads and query_payloads[0]["duplicates_merged"] == 1


def test_do_merge_ignores_scan_origin_concern_signals(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """Scan-origin concerns (no confirmed verdict) are not import candidates."""
    first, second = _duplicate_concern_pair(verdict=None)
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda *_a, **_k: None)

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=True))

    out = capsys.readouterr().out
    assert "Merge groups" not in out
    assert state["work_items"][first["id"]]["status"] == "open"
    assert state["work_items"][second["id"]]["status"] == "open"


@pytest.mark.parametrize("value", [5.0, -3.0, 1.5, -0.5])
def test_merge_similarity_outside_zero_one_is_a_usage_error(value: float) -> None:
    """The help advertises a 0-1 threshold, so outside it is a refusal.

    ``similarity_threshold`` used to clamp with ``max(0.0, min(1.0, ...))``,
    which turned ``--similarity 5`` into "merge everything" and ``-3`` into
    "merge nothing" -- an answer to a question the user did not ask, with exit
    code 0 to say it went as intended.
    """
    with pytest.raises(UsageError) as exc_info:
        merge_decision.similarity_threshold(argparse.Namespace(similarity=value))
    assert exc_info.value.exit_code == EXIT_USAGE
    assert f"--similarity must be between 0 and 1, got: {value}" in (
        exc_info.value.message
    )


@pytest.mark.parametrize("value", [0.0, 0.3, 0.8, 1.0])
def test_merge_similarity_within_zero_one_is_accepted(value: float) -> None:
    """Both endpoints are meaningful: 1.0 merges only exact duplicates is the
    far one, 0.0 merges everything is the other; neither is a typo."""
    assert (
        merge_decision.similarity_threshold(argparse.Namespace(similarity=value))
        == value
    )


def test_merge_validates_similarity_before_touching_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    """A bad flag must not be answered with "No review issues open."

    ``do_merge`` read the threshold AFTER acquiring the runtime, and its early
    return for an empty review queue fired first -- so on a project with no open
    review issues, ``review --merge --similarity 5`` exited 0 having validated
    nothing.  Ordering the validator first is what makes the refusal
    deterministic regardless of how much state the project happens to hold.
    """
    def _boom(_args):  # pragma: no cover - reaching it fails the test
        raise AssertionError("command_runtime ran before the flag was validated")

    monkeypatch.setattr(merge_mod, "command_runtime", _boom)

    with pytest.raises(UsageError) as exc_info:
        merge_mod.do_merge(argparse.Namespace(similarity=5.0, dry_run=True))
    assert exc_info.value.exit_code == EXIT_USAGE
    assert not (tmp_path / "state.json").exists(), "the merge wrote state"


def _pipeline_holistic_issue(
    *,
    identifier: str,
    summary: str,
    related_files: list[str],
    dimension: str = "api_surface_coherence",
) -> dict:
    """Build an issue exactly as the holistic import pipeline writes it.

    ``importing/holistic_issue_flow.py`` calls
    ``make_issue(detector="review", file="", name=f"holistic::{dimension}::{identifier}")``,
    so the persisted id is ``review::.::holistic::<dimension>::<identifier>``.
    """
    return _holistic_review_issue(
        name=f"holistic::{dimension}::{identifier}",
        summary=summary,
        related_files=related_files,
        file_path="",
        dimension=dimension,
    )

def test_merge_similarity_one_keeps_distinct_holistic_concepts_apart(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """--similarity 1.0 is the "merge only exact duplicates" endpoint.

    Two findings can share a dimension and touch the same file while naming
    different concepts: different holistic identifiers and unrelated
    summaries. Grouping parsed the holistic id's *dimension* segment as the
    concept identifier (the pipeline id puts the dimension at parts[-2]), so
    both issues parsed identifier-equal and the file overlap alone merged
    them -- answering "merge everything in this dimension" at the threshold
    advertised as "merge only exact duplicates".
    """
    shared = "amussis/app/commands/helpers/runtime.py"
    first = _pipeline_holistic_issue(
        identifier="cmd_contract_drift",
        summary="Command runner drops nonzero exit codes from batch helpers",
        related_files=[shared, "amussis/app/commands/helpers/runtime_helpers.py"],
    )
    second = _pipeline_holistic_issue(
        identifier="packet_hash_drift",
        summary="Packet hashing writes locale dependent byte order into manifests",
        related_files=[shared, "amussis/app/commands/helpers/packet_manifest.py"],
    )
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    state_mod.save_state(state, runtime.state_path)
    query_payloads: list[dict] = []

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {"summary": "narrative"})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda payload: query_payloads.append(payload))
    monkeypatch.setattr(merge_mod, "utc_now", lambda: "2026-03-10T12:00:00+00:00")

    merge_mod.do_merge(argparse.Namespace(similarity=1.0, dry_run=False))

    persisted = state_mod.load_state(runtime.state_path)
    assert persisted["work_items"][first["id"]]["status"] == "open"
    assert persisted["work_items"][second["id"]]["status"] == "open"
    assert not [
        issue
        for issue in persisted["work_items"].values()
        if issue["status"] == "auto_resolved"
    ], "a distinct concept was merged at the exact-duplicates threshold"
    assert "No duplicate issue concepts found at the current similarity threshold." in (
        capsys.readouterr().out
    )
    assert query_payloads == [], "a non-merge was reported as merged duplicates"


_MERGE_TIMESTAMP = "2026-03-10T12:00:00+00:00"
_RESCAN_TIMESTAMP = "2026-03-11T00:00:00+00:00"

def _merged_duplicate_fixture() -> tuple[dict, str, str, dict]:
    """Run the real merge application over one true duplicate pair.

    Returns the persisted-shape state, the primary id, the duplicate id, and
    the scan's re-report of the duplicate (its pre-merge record, as a scan
    would report the finding again without knowing about the merge). The
    ranking inside ``_apply_merge_groups`` picks the primary, so the pair is
    identified from its return value instead of assumed.
    """
    summary = "Command runner drops nonzero exit codes from batch helpers"
    shared = "amussis/app/commands/helpers/runtime.py"
    first = _pipeline_holistic_issue(
        identifier="cmd_contract_drift",
        summary=summary,
        related_files=[shared],
    )
    second = _pipeline_holistic_issue(
        identifier="packet_hash_drift",
        summary=summary,
        related_files=[shared],
    )
    re_reports = {issue["id"]: copy.deepcopy(issue) for issue in (first, second)}
    merged_pairs = merge_mod._apply_merge_groups(
        [[first, second]],
        dry_run=False,
        timestamp=_MERGE_TIMESTAMP,
    )
    assert len(merged_pairs) == 1, "the fixture pair did not merge"
    primary_id, duplicate_ids = merged_pairs[0]
    duplicate_id = duplicate_ids[0]
    existing = {first["id"]: first, second["id"]: second}
    duplicate = existing[duplicate_id]
    assert duplicate["status"] == "auto_resolved"
    assert duplicate["resolution_attestation"]["kind"] == "issue_merge"
    assert existing[primary_id]["detail"]["merged_from"] == [duplicate_id]
    return existing, primary_id, duplicate_id, re_reports[duplicate_id]

def test_upsert_keeps_merged_duplicate_resolved_until_primary_disappears() -> None:
    """A scan re-reporting a merged duplicate must respect the merge.

    ``review --merge`` resolved the duplicate with an ``issue_merge``
    attestation pointing at its primary. When the next scan re-reports the
    same finding id, ``upsert_issues`` treated that auto_resolved row like any
    stale resolution and reopened it -- resurrecting the duplicate the user
    just watched get merged. The duplicate may reopen only once its primary
    is gone, because only then does the finding stand on its own again.
    """
    existing, primary_id, duplicate_id, re_report = _merged_duplicate_fixture()
    upsert_issues(existing, [re_report], [], _RESCAN_TIMESTAMP, lang="python")

    assert existing[duplicate_id]["status"] == "auto_resolved", (
        "the merged duplicate was reopened while its primary still exists"
    )
    assert existing[duplicate_id]["resolution_attestation"]["kind"] == "issue_merge"
    assert existing[primary_id]["status"] == "open"

    (
        existing_alone,
        primary_id_alone,
        duplicate_id_alone,
        re_report_alone,
    ) = _merged_duplicate_fixture()
    del existing_alone[primary_id_alone]
    result = upsert_issues(
        existing_alone, [re_report_alone], [], _RESCAN_TIMESTAMP, lang="python"
    )
    assert result[2] == 1, "the merged duplicate was not reopened after its primary disappeared"
    assert existing_alone[duplicate_id_alone]["status"] == "open"


def test_upsert_issues_does_not_mutate_caller_issue_dicts() -> None:
    """Normalisation must not leak into the caller's objects.

    ``upsert_issues`` fills in ``detector``/``file``/``note``/``lang`` while
    merging; doing that on the caller's own dicts means any code reusing them
    after the merge sees values it never set.
    """
    issue = {
        "id": "i1",
        "detector": 0,
        "file": None,
        "note": 42,
        "tier": 1,
        "confidence": "high",
        "summary": "s",
        "detail": {},
    }
    snapshot = copy.deepcopy(issue)
    existing: dict = {}

    upsert_issues(existing, [issue], [], _RESCAN_TIMESTAMP, lang="python")

    assert issue == snapshot, "upsert_issues mutated the caller's issue dict"
    assert existing["i1"]["detector"] == "unknown"
    assert existing["i1"]["file"] == ""
    assert existing["i1"]["note"] is None
    assert existing["i1"]["lang"] == "python"
