"""Tests for review issue import semantics and subjective review registration.

The per-file review-coverage detector was removed in favour of the dimension
model; these cases assert the live surfaces that remain: import-only issues are
never auto-resolved by a scan, review issue IDs are stable across re-imports,
and the ``subjective_review`` detector/phase is registered everywhere it must be.
"""

from __future__ import annotations

from amussis.base.registry import _DISPLAY_ORDER, DETECTORS
from amussis.engine._scoring.policy.core import (
    DIMENSIONS,
    _NON_OBJECTIVE_DETECTORS,
)
from amussis.intelligence.review import DIMENSION_PROMPTS
from amussis.intelligence.review import DIMENSIONS as REVIEW_DIMENSIONS
from amussis.intelligence.review import import_review_issues as _import_review_issues_impl
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python import PythonConfig
from amussis.languages.typescript import TypeScriptConfig
from amussis.state import empty_state, find_suspect_detectors


def _call_import_review_issues(issues_data, state, lang_name):
    payload = issues_data if isinstance(issues_data, dict) else {"issues": issues_data}
    return _import_review_issues_impl(payload, state, lang_name)


# ── Review issues are import-only: never auto-resolved by a scan ──


class TestReviewProtectedFromAutoResolve:
    """The 'review' detector is import-only — never auto-resolved by scan."""

    def test_review_always_suspect(self):
        existing = {
            "review::file.py::naming_quality::foo": {
                "id": "review::file.py::naming_quality::foo",
                "detector": "review",
                "status": "open",
            }
        }
        # Even with 0 current issues, review should be suspect
        suspect = find_suspect_detectors(existing, {}, force_resolve=False)
        assert "review" in suspect

    def test_review_suspect_even_with_ran_detectors(self):
        existing = {
            "review::file.py::naming_quality::foo": {
                "id": "review::file.py::naming_quality::foo",
                "detector": "review",
                "status": "open",
            }
        }
        # Even when ran_detectors is provided, review should be protected
        suspect = find_suspect_detectors(
            existing, {}, force_resolve=False, ran_detectors={"smells", "unused"}
        )
        assert "review" in suspect

    def test_review_not_suspect_when_force_resolve(self):
        existing = {
            "review::file.py::naming_quality::foo": {
                "id": "review::file.py::naming_quality::foo",
                "detector": "review",
                "status": "open",
            }
        }
        suspect = find_suspect_detectors(existing, {}, force_resolve=True)
        assert len(suspect) == 0


# ── ID stability across re-imports ───────────────────────────────


class TestIDCollision:
    """Two issues same file+dimension+identifier collapse to one ID (no content-hash churn)."""

    def test_same_identifier_collapses_with_evidence_lines(self):
        """Same identifier = same issue, even with different summary text."""
        issues_data = [
            {
                "file": "module.py",
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name — rename to reconcileInvoice",
                "confidence": "high",
                "evidence_lines": [15, 32],
                "evidence": ["processData is vague"],
                "suggestion": "rename to reconcileInvoice",
            },
            {
                "file": "module.py",
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Name/behavior mismatch — getX mutates state",
                "confidence": "medium",
                "evidence_lines": [45, 60],
                "evidence": ["processData mutates state"],
                "suggestion": "rename to updateInvoice",
            },
        ]
        state = empty_state()
        _ = _call_import_review_issues(issues_data, state, "python")

        # Same file+dimension+identifier → same issue ID (last writer wins)
        ids = list(state["work_items"].keys())
        assert len(ids) == 1

    def test_same_identifier_collapses_without_evidence_lines(self):
        """Same identifier = same issue, even with different summary text."""
        issues_data = [
            {
                "file": "module.py",
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name",
                "confidence": "high",
                "evidence_lines": [],
                "evidence": [],
                "suggestion": "rename",
            },
            {
                "file": "module.py",
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Different issue with processData",
                "confidence": "medium",
                "evidence_lines": [],
                "evidence": [],
                "suggestion": "refactor",
            },
        ]
        state = empty_state()
        _ = _call_import_review_issues(issues_data, state, "python")

        ids = list(state["work_items"].keys())
        assert len(ids) == 1

    def test_same_issue_same_id(self):
        """Same identifier → same ID (stable across re-imports)."""
        issues_data = [
            {
                "file": "module.py",
                "dimension": "naming_quality",
                "identifier": "processData",
                "summary": "Generic name",
                "confidence": "high",
                "evidence_lines": [15],
                "evidence": [],
                "suggestion": "rename",
            },
        ]
        state = empty_state()
        _call_import_review_issues(issues_data, state, "python")
        id1 = list(state["work_items"].keys())[0]

        # Re-import same issue
        state2 = empty_state()
        _call_import_review_issues(issues_data, state2, "python")
        id2 = list(state2["issues"].keys())[0]

        assert id1 == id2


# ── Subjective dimensions ────────────────────────────────────────


class TestNewDimensions:
    """Subjective dimensions are present and accepted by import."""

    def test_abstraction_fitness_in_defaults(self):
        assert "abstraction_fitness" in REVIEW_DIMENSIONS

    def test_error_consistency_in_defaults(self):
        assert "error_consistency" in REVIEW_DIMENSIONS

    def test_type_safety_prompt(self):
        assert "type_safety" in DIMENSION_PROMPTS
        prompt = DIMENSION_PROMPTS["type_safety"]
        assert len(prompt["look_for"]) >= 3

    def test_cross_module_architecture_prompt(self):
        assert "cross_module_architecture" in DIMENSION_PROMPTS
        prompt = DIMENSION_PROMPTS["cross_module_architecture"]
        assert len(prompt["look_for"]) >= 3

    def test_new_dimensions_accepted_by_import(self):
        """New dimensions should not be rejected by import_review_issues validation."""
        for dim in ("type_safety", "cross_module_architecture", "abstraction_fitness"):
            issues_data = [
                {
                    "file": "module.py",
                    "dimension": dim,
                    "identifier": "test_symbol",
                    "summary": f"Test issue for {dim}",
                    "confidence": "medium",
                    "evidence_lines": [10],
                    "evidence": ["test"],
                    "suggestion": "fix it",
                }
            ]
            state = empty_state()
            _call_import_review_issues(issues_data, state, "python")
            assert len(state["work_items"]) == 1, f"Issue for {dim} was rejected"


# ── Registry and scoring integration ─────────────────────────────


class TestRegistryIntegration:
    def test_subjective_review_in_registry(self):
        assert "subjective_review" in DETECTORS
        meta = DETECTORS["subjective_review"]
        assert meta.dimension == "Test health"
        assert meta.action_type == "manual_fix"

    def test_subjective_review_in_display_order(self):
        assert "subjective_review" in _DISPLAY_ORDER

    def test_subjective_review_in_non_objective_detectors(self):
        assert "subjective_review" in _NON_OBJECTIVE_DETECTORS

    def test_subjective_review_not_in_file_based(self):
        assert "subjective_review" not in {
            d for dim in DIMENSIONS for d in dim.detectors
        }


# ── Phase integration ────────────────────────────────────────────


class TestPhaseIntegration:
    def test_phase_registered_in_python(self):
        cfg = PythonConfig()
        labels = [p.label for p in cfg.phases]
        assert "Subjective review" in labels

    def test_phase_registered_in_typescript(self):
        cfg = TypeScriptConfig()
        labels = [p.label for p in cfg.phases]
        assert "Subjective review" in labels

    def test_review_cache_lives_on_lang_run(self):
        cfg = PythonConfig()
        assert not hasattr(cfg, "_review_cache")

        run = make_lang_run(cfg)
        assert isinstance(run.review_cache, dict)
