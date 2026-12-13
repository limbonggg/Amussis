"""Regression coverage for scan scope surviving review imports."""

from __future__ import annotations

from argparse import Namespace

import pytest

from amussis.base.runtime_state import runtime_scope
from amussis.cli import _resolve_default_path
from amussis.intelligence.review import import_holistic_issues, import_review_issues
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.state import MergeScanOptions, empty_state, merge_scan
from amussis.state_ops import issue_suppression_fingerprint
from amussis.state_io import load_state, save_state


@pytest.mark.parametrize(
    "import_review", [import_holistic_issues, import_review_issues]
)
@pytest.mark.parametrize("scan_path", [".", "packages/app", None])
@pytest.mark.parametrize("assessment_only", [False, True])
def test_review_import_preserves_scope_for_later_review(
    tmp_path, import_review, scan_path, assessment_only
):
    (tmp_path / "src").mkdir()
    (tmp_path / "packages" / "app").mkdir(parents=True)
    state_file = tmp_path / "state-typescript.json"
    state = empty_state()
    payload = {
        "issues": []
        if assessment_only
        else [
            {
                "file": "packages/app/service.ts",
                "dimension": "naming_quality",
                "identifier": "vague_service_name",
                "summary": "Service name does not describe its responsibility",
                "related_files": ["packages/app/service.ts"],
                "evidence": [
                    "The service uses a generic name for a specific operation."
                ],
                "suggestion": "Name the service after the operation it performs.",
                "confidence": "high",
            }
        ],
        "assessments": {"naming_quality": 72},
    }

    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        merge_scan(
            state, [], options=MergeScanOptions(lang="typescript", scan_path=scan_path)
        )
        for _ in range(2):
            import_review(payload, state, "typescript")
            save_state(state, state_file)
            state = load_state(state_file)
            assert scan_path_of(state, "typescript") == scan_path

        args = Namespace(
            command="review", path=None, state=str(state_file), lang="typescript"
        )
        _resolve_default_path(args)

    expected_path = tmp_path / (scan_path if scan_path is not None else "src")
    assert args.path == str(expected_path.resolve())


@pytest.mark.parametrize(
    "import_review", [import_holistic_issues, import_review_issues]
)
def test_review_import_honors_operator_ignore_patterns(tmp_path, import_review):
    """Operator ignore patterns suppress review-imported issues like scan issues."""
    state = empty_state()
    payload = {
        "issues": [
            {
                "file": "src/service.ts",
                "dimension": "naming_quality",
                "identifier": "vague_service_name",
                "summary": "Service name does not describe its responsibility",
                "related_files": ["src/service.ts"],
                "evidence": ["The service name is generic."],
                "suggestion": "Name the service after the operation it performs.",
                "confidence": "high",
            }
        ],
    }

    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        import_review(
            payload,
            state,
            "typescript",
            ignore=["review::"],
        )

    issue = next(iter(state["work_items"].values()))
    assert issue["suppressed"] is True


@pytest.mark.parametrize(
    "import_review", [import_holistic_issues, import_review_issues]
)
def test_review_reimport_keeps_operator_suppression(tmp_path, import_review):
    """A re-import must not clear a suppression the operator ignore pattern still matches."""
    state = empty_state()
    payload = {
        "issues": [
            {
                "file": "src/service.ts",
                "dimension": "naming_quality",
                "identifier": "vague_service_name",
                "summary": "Service name does not describe its responsibility",
                "related_files": ["src/service.ts"],
                "evidence": ["The service name is generic."],
                "suggestion": "Name the service after the operation it performs.",
                "confidence": "high",
            }
        ],
    }

    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        for _ in range(2):
            import_review(
                payload,
                state,
                "typescript",
                ignore=["review::"],
            )

    issue = next(iter(state["work_items"].values()))
    assert issue["suppressed"] is True
    assert issue.get("suppression_pattern")


@pytest.mark.parametrize(
    "import_review", [import_holistic_issues, import_review_issues]
)
def test_review_import_honors_suppression_fingerprint_metadata(tmp_path, import_review):
    """Fingerprint metadata keeps a suppression across an issue-id move.

    The pattern below cannot prefix-match the issue id, so suppression is only
    possible through ``ignore_metadata``: dropping that pass-through makes the
    matching case fail.
    """
    state = empty_state()
    payload = {
        "issues": [
            {
                "file": "src/service.ts",
                "dimension": "naming_quality",
                "identifier": "vague_service_name",
                "summary": "Service name does not describe its responsibility",
                "related_files": ["src/service.ts"],
                "evidence": ["The service name is generic."],
                "suggestion": "Name the service after the operation it performs.",
                "confidence": "high",
            }
        ],
    }
    pattern = "review::legacy::moved::gone"

    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        import_review(payload, state, "typescript")
        fingerprint = issue_suppression_fingerprint(
            next(iter(state["work_items"].values()))
        )

        mismatched = empty_state()
        import_review(
            payload,
            mismatched,
            "typescript",
            ignore=[pattern],
            ignore_metadata={pattern: {"fingerprints": ["0000000000000000"]}},
        )
        matched = empty_state()
        import_review(
            payload,
            matched,
            "typescript",
            ignore=[pattern],
            ignore_metadata={pattern: {"fingerprints": [fingerprint]}},
        )

    assert next(iter(mismatched["work_items"].values()))["suppressed"] is not True
    assert next(iter(matched["work_items"].values()))["suppressed"] is True
