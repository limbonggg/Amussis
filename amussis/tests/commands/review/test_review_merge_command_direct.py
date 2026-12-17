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
    file_path: str = "src/api/orders.ts",
    confidence: str = "high",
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
        file_path,
        f"concern::{dimension}::{name}",
        tier=1,
        confidence=confidence,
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

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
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

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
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
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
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
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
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
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda *_a, **_k: None)

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=True))

    out = capsys.readouterr().out
    assert "Merge groups" not in out
    assert state["work_items"][first["id"]]["status"] == "open"
    assert state["work_items"][second["id"]]["status"] == "open"


def test_do_merge_does_not_merge_confirmed_concerns_on_different_targets(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """Identical summaries over a shared related file are not duplicates
    when the confirmed concerns target different files: merging would
    close one target's still-unfixed concern into the other's."""
    summary = "Request handlers mutate persistence records directly"
    related = ["src/api/orders.ts", "src/storage/orders.ts"]
    first = _concern_issue(name="issue-a", summary=summary, related_files=related, file_path="src/api/orders.ts")
    second = _concern_issue(name="issue-b", summary=summary, related_files=related, file_path="src/api/payments.ts")
    state = state_mod.empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    state_mod.save_state(state, runtime.state_path)
    query_payloads: list[dict] = []
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda payload: query_payloads.append(payload))
    monkeypatch.setattr(merge_mod, "utc_now", lambda: "2026-03-10T12:00:00+00:00")

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=False))

    persisted = state_mod.load_state(runtime.state_path)
    assert persisted["work_items"][first["id"]]["status"] == "open"
    assert persisted["work_items"][second["id"]]["status"] == "open"
    assert not [
        issue for issue in persisted["work_items"].values() if issue["status"] == "auto_resolved"
    ]
    assert "No duplicate issue concepts found" in capsys.readouterr().out
    assert query_payloads == []


def test_confirmed_concern_target_comes_from_file_not_detail_concern_file() -> None:
    """The producer stores the target only as ``file``; a ``detail``
    ``concern_file`` the producer never writes must not override it.
    Detail counts only as a fallback when ``file`` names no real path."""
    summary = "Request handlers mutate persistence records directly"
    related = ["src/shared.ts"]
    first = _concern_issue(
        name="issue-a", summary=summary, related_files=related, file_path="src/a.ts"
    )
    second = _concern_issue(
        name="issue-b", summary=summary, related_files=related, file_path="src/b.ts"
    )
    for issue in (first, second):
        issue["detail"]["concern_file"] = "src/shared.ts"

    groups = merge_decision.merge_groups(
        merge_decision.open_holistic_review_issues([first, second]),
        similarity_threshold=0.3,
    )
    assert groups == []

    for issue in (first, second):
        issue["file"] = "."
    groups = merge_decision.merge_groups(
        merge_decision.open_holistic_review_issues([first, second]),
        similarity_threshold=0.3,
    )
    assert [[row["id"] for row in group] for group in groups] == [
        [first["id"], second["id"]]
    ]


def test_do_merge_excludes_suppressed_concern_that_would_win_ranking(
    monkeypatch, tmp_path: Path
) -> None:
    """A suppressed confirmed concern (status still open, ``suppressed``
    true) must not absorb its active duplicate: its higher confidence
    would otherwise rank it primary and close the active row into a
    permanently silenced winner."""
    summary = "Request handlers mutate persistence records directly"
    related = ["src/api/orders.ts", "src/storage/orders.ts"]
    suppressed = _concern_issue(name="zzz-suppressed", summary=summary, related_files=related, confidence="high")
    suppressed["suppressed"] = True
    active = _concern_issue(name="aaa-active", summary=summary, related_files=related, confidence="low")
    state = state_mod.empty_state()
    state["work_items"] = {suppressed["id"]: suppressed, active["id"]: active}
    runtime = _runtime_with_state(state, tmp_path / "state.json")
    state_mod.save_state(state, runtime.state_path)
    query_payloads: list[dict] = []
    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
    monkeypatch.setattr(merge_mod, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(merge_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(merge_mod, "write_query", lambda payload: query_payloads.append(payload))
    monkeypatch.setattr(merge_mod, "utc_now", lambda: "2026-03-10T12:00:00+00:00")

    merge_mod.do_merge(argparse.Namespace(similarity=0.3, dry_run=False))

    persisted = state_mod.load_state(runtime.state_path)
    assert persisted["work_items"][active["id"]]["status"] == "open"
    assert persisted["work_items"][suppressed["id"]]["status"] == "open"
    assert persisted["work_items"][suppressed["id"]]["suppressed"] is True
    assert not [
        issue for issue in persisted["work_items"].values() if issue["status"] == "auto_resolved"
    ]
    assert query_payloads == []


@pytest.mark.parametrize("value", [5.0, -3.0, 1.5, -0.5])
def test_merge_similarity_outside_zero_one_is_a_usage_error(value: float) -> None:
    """The help advertises a 0-1 threshold, so outside it is a refusal.

    ``similarity_threshold`` used to clamp with ``max(0.0, min(1.0, ...))``,
    which turned ``--similarity 5`` into "merge everything" and ``-3`` into
    "merge nothing" -- an answer to a question the user did not ask, with exit
    code 0 to say it went as intended.
    """
    with pytest.raises(UsageError) as exc_info:
        merge_mod.similarity_threshold(argparse.Namespace(similarity=value))
    assert exc_info.value.exit_code == EXIT_USAGE
    assert f"--similarity must be between 0 and 1, got: {value}" in (
        exc_info.value.message
    )


@pytest.mark.parametrize("value", [0.0, 0.3, 0.8, 1.0])
def test_merge_similarity_within_zero_one_is_accepted(value: float) -> None:
    """Both endpoints are meaningful: 1.0 merges only exact duplicates is the
    far one, 0.0 merges everything is the other; neither is a typo."""
    assert (
        merge_mod.similarity_threshold(argparse.Namespace(similarity=value))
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

    monkeypatch.setattr(merge_mod, "command_runtime", lambda _args, **_kwargs: runtime)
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


def test_upsert_reopens_merged_duplicate_when_primary_already_closed() -> None:
    """A closed primary no longer represents the merged concept.

    The duplicate stayed closed whenever the primary id merely existed
    in state, even after the primary was resolved -- so a re-report of
    the duplicate had no open representative. Existence is not enough:
    the primary must still be open for the merge to keep holding.
    """
    existing, primary_id, duplicate_id, re_report = _merged_duplicate_fixture()
    existing[primary_id]["status"] = "fixed"

    result = upsert_issues(existing, [re_report], [], _RESCAN_TIMESTAMP, lang="python")

    assert result[2] == 1
    assert existing[duplicate_id]["status"] == "open"
    assert "resolution_attestation" not in existing[duplicate_id]
    assert existing[primary_id]["status"] == "fixed"


def test_upsert_reopens_merged_duplicate_when_primary_is_suppressed() -> None:
    """A suppressed primary is not a visible representative.

    The scan still reports both rows, but an ignore pattern matching only
    the primary suppresses it (status stays ``open``). Counting that
    hidden row as the representative strands the active duplicate: every
    pass re-reports it and every pass keeps it ``auto_resolved`` with no
    visible open row for the finding. The duplicate must reopen while the
    suppressed primary itself is left untouched.
    """
    existing, primary_id, duplicate_id, duplicate_re_report = _merged_duplicate_fixture()
    primary_re_report = copy.deepcopy(existing[primary_id])
    primary_re_report["detail"].pop("merged_from", None)
    primary_re_report["detail"].pop("merged_at", None)
    ignore = [f"*{primary_id}*"]

    result = upsert_issues(
        existing,
        [copy.deepcopy(primary_re_report), copy.deepcopy(duplicate_re_report)],
        ignore,
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 1
    assert existing[primary_id]["status"] == "open"
    assert existing[primary_id]["suppressed"] is True
    assert existing[primary_id].get("reopen_count", 0) == 0
    assert existing[duplicate_id]["status"] == "open"
    assert existing[duplicate_id]["suppressed"] is False
    assert "resolution_attestation" not in existing[duplicate_id]

    # A second identical pass must not re-strand (or re-reopen) anything.
    result = upsert_issues(
        existing,
        [copy.deepcopy(primary_re_report), copy.deepcopy(duplicate_re_report)],
        ignore,
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 0
    assert existing[primary_id]["status"] == "open"
    assert existing[primary_id]["suppressed"] is True
    assert existing[duplicate_id]["status"] == "open"

    # Control: an unsuppressed open primary still keeps the duplicate merged.
    existing, primary_id, duplicate_id, duplicate_re_report = _merged_duplicate_fixture()
    primary_re_report = copy.deepcopy(existing[primary_id])
    primary_re_report["detail"].pop("merged_from", None)
    primary_re_report["detail"].pop("merged_at", None)

    result = upsert_issues(
        existing,
        [copy.deepcopy(primary_re_report), copy.deepcopy(duplicate_re_report)],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 0
    assert existing[primary_id]["status"] == "open"
    assert not existing[primary_id].get("suppressed")
    assert existing[duplicate_id]["status"] == "auto_resolved"


def test_holistic_reimport_restores_merged_concern_when_primary_omitted(
    tmp_path: Path,
) -> None:
    """Re-importing only the merged duplicate must leave one representative open.

    The re-imported payload still reports the duplicate's finding, so the
    concept is not gone. The upsert keeps the duplicate closed while the
    primary exists, then holistic cleanup fixes the omitted primary;
    reconciliation against that post-import state reopens the reported
    duplicate instead of leaving the concept with no open row.
    """
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    orders = tmp_path / "src" / "api" / "orders.ts"
    orders.parent.mkdir(parents=True)
    orders.write_text("export const updateOrder = () => undefined;\n")

    def payload(identifier: str) -> dict:
        return {
            "dimension": "cross_module_architecture",
            "identifier": identifier,
            "summary": "Request handlers mutate persistence records directly",
            "confidence": "high",
            "suggestion": "Introduce an application service boundary",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": ["src/api/orders.ts writes order records from the request handler"],
            "reasoning": "The API and storage modules share one persistence operation",
            "concern_verdict": "confirmed",
            "concern_type": "design_concern",
            "concern_file": "src/api/orders.ts",
        }

    state = state_mod.empty_state()
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        import_holistic_issues(
            {
                "assessments": {},
                "issues": [
                    payload("presentation_data_coupling"),
                    payload("persistence_data_coupling"),
                ],
            },
            state,
            "typescript",
            project_root=tmp_path,
        )
    rows = list(state["work_items"].values())
    assert len(rows) == 2
    pairs = merge_mod._apply_merge_groups(
        [rows], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = pairs[0]
    duplicate_id = duplicate_ids[0]
    duplicate_identifier = (
        "presentation_data_coupling"
        if duplicate_id.endswith("presentation_data_coupling")
        else "persistence_data_coupling"
    )
    assert state["work_items"][primary_id]["status"] == "open"
    assert state["work_items"][duplicate_id]["status"] == "auto_resolved"

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        diff = import_holistic_issues(
            {"assessments": {}, "issues": [payload(duplicate_identifier)]},
            state,
            "typescript",
            project_root=tmp_path,
        )

    assert state["work_items"][primary_id]["status"] == "fixed"
    assert state["work_items"][duplicate_id]["status"] == "open"
    assert "resolution_attestation" not in state["work_items"][duplicate_id]
    assert state["work_items"][duplicate_id]["reopen_count"] == 1
    assert diff.get("reopened") == 1
    open_rows = [row for row in state["work_items"].values() if row["status"] == "open"]
    assert [row["id"] for row in open_rows] == [duplicate_id]


def test_upsert_reopens_one_duplicate_per_dead_chain_and_keeps_sibling_merged() -> None:
    """A payload reporting two merged duplicates reopens one representative.

    The upsert decided each merged duplicate against mid-pass state: with
    the primary already closed, every reported duplicate fell through to
    the inline reopen, opening the same merged concept twice. The batch
    must reopen exactly one representative per closed merge group and
    keep the group's other reported duplicates merged, so the next
    identical payload stays a no-op.
    """
    summary = "Command runner drops nonzero exit codes from batch helpers"
    shared = "amussis/app/commands/helpers/runtime.py"
    issues = [
        _pipeline_holistic_issue(
            identifier=identifier,
            summary=summary,
            related_files=[shared],
        )
        for identifier in (
            "cmd_contract_drift",
            "packet_hash_drift",
            "helper_contract_drift",
        )
    ]
    re_reports = {issue["id"]: copy.deepcopy(issue) for issue in issues}
    merged_pairs = merge_mod._apply_merge_groups(
        [issues],
        dry_run=False,
        timestamp=_MERGE_TIMESTAMP,
    )
    assert len(merged_pairs) == 1
    primary_id, duplicate_ids = merged_pairs[0]
    assert len(duplicate_ids) == 2
    existing = {issue["id"]: issue for issue in issues}
    existing[primary_id]["status"] = "fixed"

    result = upsert_issues(
        existing,
        [re_reports[duplicate_ids[0]], re_reports[duplicate_ids[1]]],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 1, "both merged duplicates reopened for one dead primary"
    assert existing[primary_id]["status"] == "fixed"
    assert existing[duplicate_ids[0]]["status"] == "open"
    assert "resolution_attestation" not in existing[duplicate_ids[0]]
    assert existing[duplicate_ids[1]]["status"] == "auto_resolved"
    assert (
        existing[duplicate_ids[1]]["resolution_attestation"]["merged_into"]
        == primary_id
    )

    # An identical payload must be a no-op: the representative stays open
    # and the sibling stays merged into the primary.
    result = upsert_issues(
        existing,
        [
            copy.deepcopy(re_reports[duplicate_ids[0]]),
            copy.deepcopy(re_reports[duplicate_ids[1]]),
        ],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 0, "the merged sibling reopened against its representative"
    assert existing[duplicate_ids[0]]["status"] == "open"
    assert existing[duplicate_ids[1]]["status"] == "auto_resolved"


def test_upsert_follows_merge_chain_through_merged_primaries() -> None:
    """A duplicate whose primary was later merged follows the chain.

    Merging a duplicate into a primary that a later merge itself closed
    leaves the first attestation pointing at the intermediate. The upsert
    looked exactly one link deep, so a payload re-reporting the whole
    chain reopened the oldest duplicate beside the still-open terminal
    primary. Walking the chain to its open representative keeps every
    link in the chain merged.
    """
    summary = "Command runner drops nonzero exit codes from batch helpers"
    shared = "amussis/app/commands/helpers/runtime.py"
    oldest = _pipeline_holistic_issue(
        identifier="alpha_drift", summary=summary, related_files=[shared]
    )
    middle = _pipeline_holistic_issue(
        identifier="beta_drift", summary=summary, related_files=[shared]
    )
    newest = _pipeline_holistic_issue(
        identifier="gamma_drift", summary=summary, related_files=[shared]
    )
    existing = {issue["id"]: issue for issue in (oldest, middle, newest)}
    re_reports = {
        issue["id"]: copy.deepcopy(issue) for issue in (oldest, middle, newest)
    }
    first_pairs = merge_mod._apply_merge_groups(
        [[oldest, middle]], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    intermediate_id, first_dups = first_pairs[0]
    assert first_dups == [oldest["id"]], "the fixture shape is not oldest->middle"
    second_pairs = merge_mod._apply_merge_groups(
        [[middle, newest]], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    terminal_id, second_dups = second_pairs[0]
    assert second_dups == [intermediate_id], "the fixture shape is not middle->newest"
    assert intermediate_id != terminal_id

    result = upsert_issues(
        existing,
        [
            re_reports[oldest["id"]],
            re_reports[intermediate_id],
            re_reports[terminal_id],
        ],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 0, "the chained duplicate reopened beside its open terminal"
    assert existing[oldest["id"]]["status"] == "auto_resolved"
    assert existing[intermediate_id]["status"] == "auto_resolved"
    assert existing[terminal_id]["status"] == "open"


def test_upsert_reopen_of_returning_pair_is_order_independent() -> None:
    """A returning merged pair reopens once, in any payload order.

    An import that omitted both rows of a merged pair left the primary
    fixed by stale cleanup. When a later payload reports the pair again,
    the upsert decided the duplicate against the primary's pre-import
    status: the duplicate listed first reopened beside the primary, while
    the primary listed first kept the duplicate merged. Deciding after
    the batch lands makes both orders reopen exactly the primary.
    """
    for payload_order in ("duplicate-first", "primary-first"):
        existing, primary_id, duplicate_id, duplicate_re_report = (
            _merged_duplicate_fixture()
        )
        existing[primary_id]["status"] = "fixed"
        primary_re_report = copy.deepcopy(existing[primary_id])
        primary_re_report["detail"].pop("merged_from", None)
        primary_re_report["detail"].pop("merged_at", None)
        pair = [copy.deepcopy(duplicate_re_report), primary_re_report]
        if payload_order == "primary-first":
            pair.reverse()

        result = upsert_issues(
            existing,
            pair,
            [],
            _RESCAN_TIMESTAMP,
            lang="python",
        )

        assert result[2] == 1, f"{payload_order} reopened more than the primary"
        assert existing[primary_id]["status"] == "open"
        assert existing[duplicate_id]["status"] == "auto_resolved"
        assert (
            existing[duplicate_id]["resolution_attestation"]["merged_into"]
            == primary_id
        )


def test_holistic_reimport_keeps_one_representative_across_identical_imports(
    tmp_path: Path,
) -> None:
    """Repeated identical imports reporting merged siblings stay deduplicated.

    An import omitting a merge primary but reporting two of its duplicates
    reopened one duplicate in the stale-cleanup reconciliation and left the
    sibling pointing at the fixed primary; the next identical import then
    reopened the sibling too, so one merged concept stood open as two rows
    and grew with every identical re-import. Keeping every sibling merged
    into the primary and resolving the group through its member list keeps
    the pair stable across identical imports.
    """
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    orders = tmp_path / "src" / "api" / "orders.ts"
    orders.parent.mkdir(parents=True)
    orders.write_text("export const updateOrder = () => undefined;\n")

    def payload(identifier: str) -> dict:
        return {
            "dimension": "cross_module_architecture",
            "identifier": identifier,
            "summary": "Request handlers mutate persistence records directly",
            "confidence": "high",
            "suggestion": "Introduce an application service boundary",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": ["src/api/orders.ts writes order records from the request handler"],
            "reasoning": "The API and storage modules share one persistence operation",
            "concern_verdict": "confirmed",
            "concern_type": "design_concern",
            "concern_file": "src/api/orders.ts",
        }

    state = state_mod.empty_state()
    identifiers = (
        "ordering_data_coupling",
        "presentation_data_coupling",
        "persistence_data_coupling",
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        import_holistic_issues(
            {"assessments": {}, "issues": [payload(i) for i in identifiers]},
            state,
            "typescript",
            project_root=tmp_path,
        )
    rows = list(state["work_items"].values())
    assert len(rows) == 3
    merged_pairs = merge_mod._apply_merge_groups(
        [rows], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = merged_pairs[0]
    assert len(duplicate_ids) == 2
    duplicate_identifiers = [
        duplicate_id.rsplit("::", 1)[-1] for duplicate_id in duplicate_ids
    ]

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        diff = import_holistic_issues(
            {"assessments": {}, "issues": [payload(i) for i in duplicate_identifiers]},
            state,
            "typescript",
            project_root=tmp_path,
        )

    assert state["work_items"][primary_id]["status"] == "fixed"
    assert diff.get("reopened") == 1
    open_duplicates = [
        duplicate_id
        for duplicate_id in duplicate_ids
        if state["work_items"][duplicate_id]["status"] == "open"
    ]
    assert len(open_duplicates) == 1
    representative_id = open_duplicates[0]
    sibling_id = next(d for d in duplicate_ids if d != representative_id)
    assert state["work_items"][sibling_id]["status"] == "auto_resolved"
    assert (
        state["work_items"][sibling_id]["resolution_attestation"]["merged_into"]
        == primary_id
    )

    # The next identical import must leave the pair untouched.
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        repeat_diff = import_holistic_issues(
            {"assessments": {}, "issues": [payload(i) for i in duplicate_identifiers]},
            state,
            "typescript",
            project_root=tmp_path,
        )

    assert repeat_diff.get("reopened") == 0
    assert state["work_items"][representative_id]["status"] == "open"
    assert state["work_items"][sibling_id]["status"] == "auto_resolved"
    assert (
        state["work_items"][sibling_id]["resolution_attestation"]["merged_into"]
        == primary_id
    )
    open_rows = [
        row["id"] for row in state["work_items"].values() if row["status"] == "open"
    ]
    assert open_rows == [representative_id]



def test_upsert_legacy_merge_link_resolution_is_batch_stable() -> None:
    """Legacy merged rows keep honoring their merge across payload order.

    Legacy merges recorded the link only in the primary's
    ``detail.merged_from``, and the upsert resolved it against an index
    the same pass mutated: a payload reporting the primary first replaced
    its detail, withdrawing the claim before the duplicate was processed,
    so the duplicate reopened beside its own open primary. Legacy links
    are resolved against the claims the batch started with, so both
    orders keep the duplicate merged.
    """
    for payload_order in ("duplicate-first", "primary-first"):
        existing, primary_id, duplicate_id, duplicate_re_report = (
            _merged_duplicate_fixture()
        )
        # Strip the attestation link: only the primary's
        # detail.merged_from claim remains (the legacy shape).
        duplicate = existing[duplicate_id]
        attestation = dict(duplicate["resolution_attestation"])
        attestation.pop("merged_into", None)
        duplicate["resolution_attestation"] = attestation
        primary_re_report = copy.deepcopy(existing[primary_id])
        primary_re_report["detail"].pop("merged_from", None)
        primary_re_report["detail"].pop("merged_at", None)
        pair = [copy.deepcopy(duplicate_re_report), primary_re_report]
        if payload_order == "primary-first":
            pair.reverse()

        result = upsert_issues(
            existing,
            pair,
            [],
            _RESCAN_TIMESTAMP,
            lang="python",
        )

        assert result[2] == 0, f"{payload_order} reopened a legacy merged duplicate"
        assert existing[primary_id]["status"] == "open"
        assert existing[duplicate_id]["status"] == "auto_resolved"
        assert (
            existing[duplicate_id]["resolution_attestation"]["kind"]
            == "issue_merge"
        )



def test_holistic_reimport_of_returning_primary_keeps_one_open_row(
    tmp_path: Path,
) -> None:
    """A returning primary retires the stand-in; the sibling stays merged.

    After an import promoted one duplicate as the stand-in for a fixed
    primary, a later import that reports the primary and the other sibling
    must leave exactly the primary open: the sibling resolves through the
    merge group against the returned primary instead of reopening beside
    it, and the stale cleanup fixes the omitted stand-in.
    """
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    orders = tmp_path / "src" / "api" / "orders.ts"
    orders.parent.mkdir(parents=True)
    orders.write_text("export const updateOrder = () => undefined;\n")

    def payload(identifier: str) -> dict:
        return {
            "dimension": "cross_module_architecture",
            "identifier": identifier,
            "summary": "Request handlers mutate persistence records directly",
            "confidence": "high",
            "suggestion": "Introduce an application service boundary",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": ["src/api/orders.ts writes order records from the request handler"],
            "reasoning": "The API and storage modules share one persistence operation",
            "concern_verdict": "confirmed",
            "concern_type": "design_concern",
            "concern_file": "src/api/orders.ts",
        }

    state = state_mod.empty_state()
    identifiers = (
        "ordering_data_coupling",
        "presentation_data_coupling",
        "persistence_data_coupling",
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        import_holistic_issues(
            {"assessments": {}, "issues": [payload(i) for i in identifiers]},
            state,
            "typescript",
            project_root=tmp_path,
        )
    rows = list(state["work_items"].values())
    assert len(rows) == 3
    merged_pairs = merge_mod._apply_merge_groups(
        [rows], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = merged_pairs[0]
    assert len(duplicate_ids) == 2
    primary_identifier = primary_id.rsplit("::", 1)[-1]
    # The reconciliation reopens the first reported duplicate in sorted
    # order, so that one is the stand-in; the primary returns beside the
    # other sibling.
    standin_id = min(duplicate_ids)
    returning_id = next(d for d in duplicate_ids if d != standin_id)
    returning_identifier = returning_id.rsplit("::", 1)[-1]

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        standin_diff = import_holistic_issues(
            {
                "assessments": {},
                "issues": [payload(d.rsplit("::", 1)[-1]) for d in duplicate_ids],
            },
            state,
            "typescript",
            project_root=tmp_path,
        )
    assert standin_diff.get("reopened") == 1
    assert state["work_items"][primary_id]["status"] == "fixed"
    assert state["work_items"][standin_id]["status"] == "open"

    # The primary returns beside the sibling: only the primary stays open.
    for round_name in ("return", "repeat"):
        with runtime_scope(RuntimeContext(project_root=tmp_path)):
            diff = import_holistic_issues(
                {
                    "assessments": {},
                    "issues": [
                        payload(primary_identifier),
                        payload(returning_identifier),
                    ],
                },
                state,
                "typescript",
                project_root=tmp_path,
            )
        # The returning round reopens exactly the primary itself; the
        # repeat is a no-op. The sibling must never join it.
        expected_reopens = 1 if round_name == "return" else 0
        assert diff.get("reopened") == expected_reopens, (
            f"{round_name}: reopened {diff.get('reopened')}, "
            f"expected only the returning primary"
        )
        assert state["work_items"][primary_id]["status"] == "open"
        assert state["work_items"][standin_id]["status"] == "fixed"
        assert state["work_items"][returning_id]["status"] == "auto_resolved"
        assert (
            state["work_items"][returning_id]["resolution_attestation"]["merged_into"]
            == primary_id
        )
        open_rows = [
            row["id"] for row in state["work_items"].values() if row["status"] == "open"
        ]
        assert open_rows == [primary_id], f"{round_name}: more than the primary is open"


def test_holistic_reimport_after_primary_refresh_keeps_one_open_row(
    tmp_path: Path,
) -> None:
    """A refreshed primary must not dissolve its merge group.

    Merging three rows writes ``detail.merged_from`` on the primary and
    a ``merged_into`` attestation on each duplicate. Importing the
    primary alone refreshes it and replaces its detail wholesale; the
    state-owned ``merged_from`` list is carried forward across that
    replacement, and each duplicate's own attestation still connects
    it to the primary. A later import reporting only the two
    duplicates must resolve the group through those links: exactly
    one duplicate reopens as the stand-in, the sibling stays merged
    into the (stale-fixed) primary, and a repeated identical import
    changes nothing.
    """
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    orders = tmp_path / "src" / "api" / "orders.ts"
    orders.parent.mkdir(parents=True)
    orders.write_text("export const updateOrder = () => undefined;\n")

    def payload(identifier: str) -> dict:
        return {
            "dimension": "cross_module_architecture",
            "identifier": identifier,
            "summary": "Request handlers mutate persistence records directly",
            "confidence": "high",
            "suggestion": "Introduce an application service boundary",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": ["src/api/orders.ts writes order records from the request handler"],
            "reasoning": "The API and storage modules share one persistence operation",
            "concern_verdict": "confirmed",
            "concern_type": "design_concern",
            "concern_file": "src/api/orders.ts",
        }

    state = state_mod.empty_state()
    identifiers = (
        "ordering_data_coupling",
        "presentation_data_coupling",
        "persistence_data_coupling",
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        import_holistic_issues(
            {"assessments": {}, "issues": [payload(i) for i in identifiers]},
            state,
            "typescript",
            project_root=tmp_path,
        )
    rows = list(state["work_items"].values())
    assert len(rows) == 3
    merged_pairs = merge_mod._apply_merge_groups(
        [rows], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = merged_pairs[0]
    assert len(duplicate_ids) == 2
    primary_identifier = primary_id.rsplit("::", 1)[-1]
    duplicate_identifiers = [
        duplicate_id.rsplit("::", 1)[-1] for duplicate_id in duplicate_ids
    ]
    representative_id = min(duplicate_ids)
    sibling_id = next(d for d in duplicate_ids if d != representative_id)

    # Refresh the primary alone: it is open, so this is a normal update
    # whose detail replaces the merged_from member list wholesale.
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        import_holistic_issues(
            {"assessments": {}, "issues": [payload(primary_identifier)]},
            state,
            "typescript",
            project_root=tmp_path,
        )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        diff = import_holistic_issues(
            {
                "assessments": {},
                "issues": [payload(i) for i in duplicate_identifiers],
            },
            state,
            "typescript",
            project_root=tmp_path,
        )

    assert diff.get("reopened") == 1
    assert state["work_items"][primary_id]["status"] == "fixed"
    assert state["work_items"][representative_id]["status"] == "open"
    assert state["work_items"][sibling_id]["status"] == "auto_resolved"
    assert (
        state["work_items"][sibling_id]["resolution_attestation"]["merged_into"]
        == primary_id
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        repeat_diff = import_holistic_issues(
            {
                "assessments": {},
                "issues": [payload(i) for i in duplicate_identifiers],
            },
            state,
            "typescript",
            project_root=tmp_path,
        )

    assert repeat_diff.get("reopened") == 0
    assert state["work_items"][sibling_id]["status"] == "auto_resolved"
    assert (
        state["work_items"][sibling_id]["resolution_attestation"]["merged_into"]
        == primary_id
    )
    open_rows = [
        row["id"] for row in state["work_items"].values() if row["status"] == "open"
    ]
    assert open_rows == [representative_id]


def test_upsert_successive_merges_resolve_through_connected_group() -> None:
    """Successive merges leave one stand-in behind a closed intermediate.

    Merging Alpha into Beta, Delta into Zeta, then Beta into Zeta
    leaves Alpha listed only under the closed intermediate Beta, while
    Beta and Delta are listed under Zeta. With Zeta fixed, re-reporting
    Alpha and Delta reopens Alpha as the group's stand-in; Delta's
    group is the same connected component, reachable through Beta's
    member list, so Delta stays merged into Zeta without any
    attestation being rewritten.
    """
    summary = "Command runner drops nonzero exit codes from batch helpers"
    shared = "amussis/app/commands/helpers/runtime.py"
    alpha = _pipeline_holistic_issue(
        identifier="alpha_branch", summary=summary, related_files=[shared]
    )
    beta = _pipeline_holistic_issue(
        identifier="beta_branch", summary=summary, related_files=[shared]
    )
    delta = _pipeline_holistic_issue(
        identifier="delta_branch", summary=summary, related_files=[shared]
    )
    zeta = _pipeline_holistic_issue(
        identifier="zeta_branch", summary=summary, related_files=[shared]
    )
    re_reports = {
        issue["id"]: copy.deepcopy(issue)
        for issue in (alpha, beta, delta, zeta)
    }
    alpha_id, beta_id, delta_id, zeta_id = (
        alpha["id"],
        beta["id"],
        delta["id"],
        zeta["id"],
    )

    pairs = merge_mod._apply_merge_groups(
        [[alpha, beta]], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = pairs[0]
    assert primary_id == beta_id
    assert duplicate_ids == [alpha_id]

    pairs = merge_mod._apply_merge_groups(
        [[delta, zeta]], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = pairs[0]
    assert primary_id == zeta_id
    assert duplicate_ids == [delta_id]

    pairs = merge_mod._apply_merge_groups(
        [[beta, zeta]], dry_run=False, timestamp=_MERGE_TIMESTAMP
    )
    primary_id, duplicate_ids = pairs[0]
    assert primary_id == zeta_id
    assert duplicate_ids == [beta_id]

    existing = {issue["id"]: issue for issue in (alpha, beta, delta, zeta)}
    existing[zeta_id]["status"] = "fixed"

    result = upsert_issues(
        existing,
        [re_reports[alpha_id], re_reports[delta_id]],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 1
    assert existing[alpha_id]["status"] == "open"
    assert "resolution_attestation" not in existing[alpha_id]
    assert existing[delta_id]["status"] == "auto_resolved"
    assert existing[delta_id]["resolution_attestation"]["merged_into"] == zeta_id
    assert existing[beta_id]["status"] == "auto_resolved"
    assert existing[zeta_id]["status"] == "fixed"


def test_upsert_repeated_merged_row_in_payload_reopens_once_without_self_merge() -> None:
    """A payload repeating a merged row reopens it once, attestation intact.

    The deferred pass decided each payload entry on its own, so a row
    listed twice was deferred twice and the second, dead-end decision
    wrote a self-merge attestation onto the row the first one had just
    reopened. Entries are decided sequentially against live state, so the
    repeat sees its own reopened row and leaves it alone.
    """
    existing, primary_id, duplicate_id, duplicate_re_report = (
        _merged_duplicate_fixture()
    )
    existing[primary_id]["status"] = "fixed"

    result = upsert_issues(
        existing,
        [duplicate_re_report, copy.deepcopy(duplicate_re_report)],
        [],
        _RESCAN_TIMESTAMP,
        lang="python",
    )

    assert result[2] == 1
    assert existing[duplicate_id]["status"] == "open"
    assert "resolution_attestation" not in existing[duplicate_id]
    assert existing[primary_id]["status"] == "fixed"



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
