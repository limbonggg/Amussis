"""Direct tests for review importing and cache updates."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from amussis.intelligence.review.importing.holistic import (
    import_holistic_issues,
    update_holistic_review_cache,
)
from amussis.intelligence.review.importing.per_file import (
    import_review_issues,
    update_review_cache,
)
from amussis.state import empty_state as build_empty_state
from amussis.state import make_issue


@pytest.fixture
def empty_state():
    return build_empty_state()


def _as_review_payload(data):
    return data if isinstance(data, dict) else {"issues": data}


class TestImportReviewIssues:
    def test_valid_issue(self, empty_state):
        data = [
            {
                "file": "src/foo.ts",
                "dimension": "naming_quality",
                "identifier": "bad_names",
                "summary": "Poor variable names",
                "confidence": "medium",
            }
        ]
        diff = import_review_issues(_as_review_payload(data), empty_state, "typescript")
        assert diff.get("skipped", 0) == 0
        assert any(
            f.get("detector") == "review"
            for f in empty_state.get("work_items", {}).values()
        )

    def test_skips_missing_fields(self, empty_state):
        data = [{"file": "src/foo.ts"}]
        diff = import_review_issues(_as_review_payload(data), empty_state, "typescript")
        assert diff.get("skipped", 0) == 1

    def test_skips_invalid_dimension(self, empty_state):
        data = [
            {
                "file": "src/foo.ts",
                "dimension": "nonexistent_dimension",
                "identifier": "x",
                "summary": "x",
                "confidence": "high",
            }
        ]
        diff = import_review_issues(_as_review_payload(data), empty_state, "typescript")
        assert diff.get("skipped", 0) == 1

    def test_normalizes_invalid_confidence(self, empty_state):
        data = [
            {
                "file": "src/foo.ts",
                "dimension": "naming_quality",
                "identifier": "x",
                "summary": "test",
                "confidence": "INVALID",
            }
        ]
        _ = import_review_issues(_as_review_payload(data), empty_state, "typescript")
        issues = list(empty_state.get("work_items", {}).values())
        review_issues = [f for f in issues if f.get("detector") == "review"]
        assert len(review_issues) == 1
        assert review_issues[0]["confidence"] == "low"

    def test_import_with_reviewed_files_and_no_issues_updates_cache(
        self, empty_state, tmp_path
    ):
        src = tmp_path / "src"
        src.mkdir()
        fpath = src / "reviewed.ts"
        fpath.write_text("export const reviewed = true;\n")

        diff = import_review_issues(
            {"issues": [], "reviewed_files": ["src/reviewed.ts"]},
            empty_state,
            "typescript",
            project_root=tmp_path,
        )

        assert diff.get("new", 0) == 0
        cache = empty_state.get("review_cache", {}).get("files", {})
        assert "src/reviewed.ts" in cache
        assert cache["src/reviewed.ts"]["issue_count"] == 0

    def test_auto_resolves_missing_issues(self, empty_state):
        old = make_issue(
            detector="review",
            file="src/foo.ts",
            name="naming_quality::old::abc12345",
            tier=3,
            confidence="medium",
            summary="old issue",
            detail={"dimension": "naming_quality"},
        )
        old["lang"] = "typescript"
        empty_state["work_items"][old["id"]] = old
        data = [
            {
                "file": "src/foo.ts",
                "dimension": "naming_quality",
                "identifier": "new_issue",
                "summary": "New issue",
                "confidence": "high",
            }
        ]
        _ = import_review_issues(_as_review_payload(data), empty_state, "typescript")
        assert empty_state["work_items"][old["id"]]["status"] == "fixed"


class TestImportHolisticIssues:
    def test_valid_holistic(self, empty_state):
        data = [
            {
                "dimension": "cross_module_architecture",
                "identifier": "god_module",
                "summary": "Too many responsibilities",
                "confidence": "high",
                "related_files": ["src/big.ts"],
                "evidence": ["src/big.ts mixes persistence, orchestration, and UI concerns"],
                "suggestion": "Split by domain",
                "concern_type": "design_concern",
            }
        ]
        import_holistic_issues(_as_review_payload(data), empty_state, "typescript")
        issues = list(empty_state.get("work_items", {}).values())
        holistic = [f for f in issues if f.get("detail", {}).get("holistic")]
        assert len(holistic) == 1
        assert holistic[0]["detector"] == "review"
        assert holistic[0]["id"] == (
            "review::.::holistic::cross_module_architecture::god_module"
        )
        assert "concern_verdict" not in holistic[0]["detail"]

    def test_skips_invalid(self, empty_state):
        data = [{"summary": "missing dimension"}]
        diff = import_holistic_issues(_as_review_payload(data), empty_state, "typescript")
        assert diff.get("skipped", 0) == 1

    def test_confirmed_concern_persists_concern_identity(self, empty_state, tmp_path):
        import hashlib

        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        concern_file = tmp_path / "src" / "api" / "orders.ts"
        concern_file.parent.mkdir(parents=True)
        concern_file.write_text("export const updateOrder = () => undefined;\n")
        issue = {
            "dimension": "cross_module_architecture",
            "identifier": "presentation_data_coupling",
            "summary": "Request handlers mutate persistence records directly",
            "confidence": "high",
            "suggestion": "Introduce an application service boundary",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": [
                "src/api/orders.ts writes order records from the request handler"
            ],
            "reasoning": "The API and storage modules share one persistence operation",
            "concern_verdict": "confirmed",
            "concern_type": "design_concern",
            "concern_file": "src/api/orders.ts",
        }

        with runtime_scope(RuntimeContext(project_root=tmp_path)):
            import_holistic_issues(
                {"assessments": {}, "issues": [issue]},
                empty_state,
                "typescript",
                project_root=tmp_path,
            )

        expected_id = (
            "concerns::src/api/orders.ts::"
            "concern::cross_module_architecture::presentation_data_coupling"
        )
        imported = empty_state["work_items"][expected_id]
        assert imported["id"] == expected_id
        assert imported["detector"] == "concerns"
        assert imported["file"] == "src/api/orders.ts"
        assert imported["status"] == "open"
        assert imported["confidence"] == "high"
        assert imported["summary"] == "Request handlers mutate persistence records directly"
        assert imported["detail"] == {
            "holistic": True,
            "dimension": "cross_module_architecture",
            "related_files": ["src/api/orders.ts", "src/storage/orders.ts"],
            "evidence": [
                "src/api/orders.ts writes order records from the request handler"
            ],
            "suggestion": "Introduce an application service boundary",
            "reasoning": "The API and storage modules share one persistence operation",
            "summary_hash": hashlib.sha256(
                b"Request handlers mutate persistence records directly"
            ).hexdigest()[:8],
            "concern_type": "design_concern",
            "concern_verdict": "confirmed",
        }
        assert empty_state["subjective_assessments"] == {}


class TestUpdateReviewCache:
    def test_updates_cache(self, empty_state):
        with patch.object(Path, "exists", return_value=False):
            update_review_cache(
                empty_state,
                [{"file": "src/a.ts"}],
                project_root=Path("/fake"),
                utc_now_fn=lambda: "2026-01-01T00:00:00+00:00",
            )
        cache = empty_state.get("review_cache", {}).get("files", {})
        assert "src/a.ts" in cache
        assert cache["src/a.ts"]["reviewed_at"] == "2026-01-01T00:00:00+00:00"


class TestUpdateHolisticReviewCache:
    def test_updates_holistic_cache(self, empty_state):
        update_holistic_review_cache(
            empty_state,
            [],
            imported_assessments={"naming_quality": 82.0},
            utc_now_fn=lambda: "2026-02-01",
        )
        rc = empty_state.get("review_cache", {})
        assert "holistic" in rc
        assert rc["holistic"]["reviewed_at"] == "2026-02-01"

    def test_no_usable_score_leaves_cache_untouched(self, empty_state):
        assert (
            update_holistic_review_cache(
                empty_state,
                [],
                imported_assessments={},
                utc_now_fn=lambda: "2026-02-01",
            )
            is False
        )
        assert "review_cache" not in empty_state

    def test_uses_codebase_metrics_total_files_when_present(self, empty_state):
        empty_state["codebase_metrics"] = {"python": {"total_files": 267}}
        update_holistic_review_cache(
            empty_state,
            [],
            imported_assessments={"naming_quality": 82.0},
            lang_name="python",
            utc_now_fn=lambda: "2026-02-01",
        )

        rc = empty_state.get("review_cache", {})
        assert rc["holistic"]["file_count_at_review"] == 267

    def test_review_scope_total_files_overrides_metric_fallback(self, empty_state):
        empty_state["codebase_metrics"] = {"python": {"total_files": 267}}
        update_holistic_review_cache(
            empty_state,
            [],
            imported_assessments={"naming_quality": 82.0},
            lang_name="python",
            review_scope={
                "total_files": 999,
                "reviewed_files_count": 42,
                "full_sweep_included": True,
            },
            utc_now_fn=lambda: "2026-02-01",
        )

        rc = empty_state.get("review_cache", {})
        assert rc["holistic"]["file_count_at_review"] == 999
        assert rc["holistic"]["reviewed_files_count"] == 42
        assert rc["holistic"]["full_sweep_included"] is True
