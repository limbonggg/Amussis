"""Tests for the subjective code review system (review.py, commands/review/cmd.py)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import amussis.intelligence.review.batch.scope as review_scope_mod
from amussis import state as state_mod
from amussis.app.commands.review.importing.cmd import do_import as _do_import
from amussis.app.commands.review.importing.cmd import (
    do_validate_import as _do_validate_import,
)
from amussis.app.commands.review.importing.flags import ReviewImportConfig
from amussis.app.commands.review.prepare import do_prepare as _do_prepare
from amussis.app.commands.review.runtime.setup import setup_lang_concrete as _setup_lang
from amussis.base.exception_sets import CommandError, UsageError
from amussis.engine.contracts.zones import Zone, ZoneRule
from amussis.intelligence.review import (
    import_holistic_issues,
    import_review_issues,
)
from amussis.intelligence.review.importing.per_file import update_review_cache
from amussis.state import empty_state as build_empty_state
from amussis.tests.review.shared_review_fixtures import _as_review_payload


class TestBatchDimensionCoverageNotices:
    def test_preflight_notice_warns_when_scope_is_subset(self, capsys):
        review_scope_mod.print_preflight_dimension_scope_notice(
            selected_dims=["high_level_elegance", "mid_level_elegance"],
            scored_dims=[
                "high_level_elegance",
                "mid_level_elegance",
                "low_level_elegance",
            ],
            explicit_selection=False,
            scan_path=".",
            colorize_fn=lambda text, _tone: text,
        )

        out = capsys.readouterr().out
        assert "targets 2/3 scored subjective dimensions" in out
        assert "Missing from this run: low_level_elegance" in out
        assert "--dimensions low_level_elegance" in out

    def test_import_notice_warns_and_returns_missing_dimensions(self, capsys):
        missing = review_scope_mod.print_import_dimension_coverage_notice(
            assessed_dims=["naming_quality", "logic_clarity"],
            scored_dims=[
                "naming_quality",
                "logic_clarity",
                "type_safety",
            ],
            scan_path="src",
            colorize_fn=lambda text, _tone: text,
        )

        out = capsys.readouterr().out
        assert missing == ["type_safety"]
        assert "imported assessments for 2/3 scored subjective dimensions" in out
        assert "Still missing: type_safety" in out
        assert "--path src --dimensions type_safety" in out

    def test_review_quality_line_discloses_batch_locality(self, capsys):
        """Merged quality values are batch means/totals, not repository truth.

        The two means and the count are aggregated over the batches that ran,
        so the line must label the aggregation; printing bare numbers reads as
        a whole-repo measurement.
        """
        review_scope_mod.print_review_quality(
            {
                "dimension_coverage": 0.92,
                "evidence_density": 2.31,
                "high_score_missing_issue_note": 4,
            },
            colorize_fn=lambda text, _tone: text,
        )

        assert capsys.readouterr().out == (
            "  Review quality: dimension coverage 0.92 (mean of batch values), "
            "evidence density 2.31 (mean of batch values), "
            "high-score-missing-issue-note 4 (total)\n"
        )

    def test_trusted_import_gate_ignores_unselected_dimensions(self):
        review_scope_mod.enforce_trusted_import_coverage_gate(
            missing_dims=["type_safety"],
            selected_dims=["design_coherence"],
            allow_partial=False,
            scan_path=".",
            colorize_fn=lambda text, _tone: text,
        )

    def test_trusted_import_gate_rejects_a_missing_selected_dimension(self):
        with pytest.raises(UsageError, match="incomplete selected-dimension coverage"):
            review_scope_mod.enforce_trusted_import_coverage_gate(
                missing_dims=["type_safety", "test_strategy"],
                selected_dims=["type_safety"],
                allow_partial=False,
                scan_path=".",
                colorize_fn=lambda text, _tone: text,
            )


class TestCmdReviewPrepare:
    def test_do_prepare_writes_query_json(
        self, mock_lang_with_zones, empty_state, tmp_path
    ):
        src = tmp_path / "src"
        src.mkdir()
        (src / "foo.ts").write_text("export function foo() {}\n" * 25)
        (src / "bar.ts").write_text("export function bar() {}\n" * 25)
        file_list = [str(src / "foo.ts"), str(src / "bar.ts")]
        mock_lang_with_zones.file_finder = MagicMock(return_value=file_list)

        query_output = {}

        def capture_query(data):
            query_output.update(data)

        args = MagicMock()
        args.path = str(tmp_path)
        args.max_files = 50
        args.max_age = 30
        args.refresh = False
        args.dimensions = None

        with (
            patch(
                "amussis.app.commands.review.prepare.setup_lang_concrete",
                return_value=(mock_lang_with_zones, file_list),
            ),
            patch("amussis.app.commands.review.prepare.write_query", capture_query),
        ):
            _do_prepare(
                args,
                empty_state,
                mock_lang_with_zones,
                None,
                config={},
            )

        assert query_output["command"] == "review"
        assert query_output["mode"] == "holistic"
        assert query_output["total_files"] >= 1
        assert "investigation_batches" in query_output
        assert "system_prompt" in query_output

    def test_do_import_saves_state(self, empty_state, tmp_path):
        issues = [
            {
                "dimension": "cross_module_architecture",
                "identifier": "process_data_coupling",
                "summary": "Cross-module coupling is inconsistent",
                "related_files": ["src/foo.ts", "src/bar.ts"],
                "evidence": ["Coordination logic is spread across entrypoints"],
                "confidence": "high",
                "suggestion": "consolidate coupling points",
            }
        ]
        issues_file = tmp_path / "issues.json"
        issues_file.write_text(json.dumps(issues))

        lang = MagicMock()
        lang.name = "typescript"

        state_file = tmp_path / "state.json"
        _do_import(str(issues_file), empty_state, lang, state_file)

        assert len(empty_state["work_items"]) == 1
        assert state_file.exists()

    def test_do_prepare_prints_narrative_reminders(self, mock_lang_with_zones, empty_state, tmp_path, capsys):
        from unittest.mock import MagicMock, patch

        from amussis.app.commands.review.prepare import do_prepare as _do_prepare

        src = tmp_path / "src"
        src.mkdir()
        (src / "foo.ts").write_text("export function foo() {}\n" * 25)
        file_list = [str(src / "foo.ts")]

        args = MagicMock()
        args.path = str(tmp_path)
        args.max_files = 50
        args.max_age = 30
        args.refresh = False
        args.dimensions = None
        args._config = {"review_max_age_days": 21}

        captured_kwargs = {}

        def _fake_narrative(_state, **kwargs):
            captured_kwargs.update(kwargs)
            return {"reminders": [{"type": "review_stale", "message": "Design review is stale."}]}

        with patch(
            "amussis.app.commands.review.prepare.setup_lang_concrete",
            return_value=(mock_lang_with_zones, file_list),
        ), \
             patch("amussis.app.commands.review.prepare.write_query", lambda _data: None), \
             patch("amussis.intelligence.narrative.core.compute_narrative", _fake_narrative):
            _do_prepare(
                args,
                empty_state,
                mock_lang_with_zones,
                None,
                config=args._config,
            )

        out = capsys.readouterr().out
        assert "Holistic review prepared" in out
        assert captured_kwargs["context"].command == "review"

    def test_do_prepare_uses_configured_batch_file_limit(
        self, mock_lang_with_zones, empty_state, tmp_path
    ):
        src = tmp_path / "src"
        src.mkdir()
        (src / "foo.ts").write_text("export function foo() {}\n" * 25)
        file_list = [str(src / "foo.ts")]

        args = MagicMock()
        args.path = str(tmp_path)
        args.max_files = 50
        args.max_age = 30
        args.refresh = False
        args.dimensions = None
        args.retrospective = False
        args.retrospective_max_issues = None
        args.retrospective_max_batch_items = None

        captured_limit = {"max_files_per_batch": None}

        def _fake_prepare_holistic_review(_path, _lang_run, _state, *, options):
            captured_limit["max_files_per_batch"] = options.max_files_per_batch
            return {
                "command": "review",
                "mode": "holistic",
                "total_files": 1,
                "investigation_batches": [],
                "workflow": [],
            }

        with (
            patch(
                "amussis.app.commands.review.prepare.setup_lang_concrete",
                return_value=(mock_lang_with_zones, file_list),
            ),
            patch(
                "amussis.intelligence.review.packet.build.prepare_holistic_review",
                side_effect=_fake_prepare_holistic_review,
            ),
            patch("amussis.app.commands.review.prepare.write_query", lambda _data: None),
        ):
            _do_prepare(
                args,
                empty_state,
                mock_lang_with_zones,
                None,
                config={"review_batch_max_files": 17},
            )

        assert captured_limit["max_files_per_batch"] == 17

    def test_do_import_untrusted_assessment_only_payload_imports_issues_only(self, empty_state, tmp_path):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        empty_state["subjective_assessments"] = {
            "naming_quality": {"score": 90, "source": "per_file", "assessed_at": "2026-02-01T00:00:00Z"},
            "logic_clarity": {"score": 90, "source": "per_file", "assessed_at": "2026-02-01T00:00:00Z"},
        }
        payload = {
            "assessments": {"naming_quality": 40, "logic_clarity": 40},
            "issues": [],
        }
        issues_file = tmp_path / "issues_integrity_block.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_import(str(issues_file), empty_state, lang, tmp_path / "state.json")
        assert empty_state["subjective_assessments"]["naming_quality"]["score"] == 90
        audit = empty_state.get("assessment_import_audit", [])
        assert audit and audit[-1]["mode"] == "issues_only"

    def test_do_import_allows_override_with_note(self, empty_state, tmp_path):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        empty_state["subjective_assessments"] = {
            "naming_quality": {"score": 90, "source": "per_file", "assessed_at": "2026-02-01T00:00:00Z"},
            "logic_clarity": {"score": 90, "source": "per_file", "assessed_at": "2026-02-01T00:00:00Z"},
        }
        payload = {
            "assessments": {"naming_quality": 40, "logic_clarity": 40},
            "issues": [],
        }
        issues_file = tmp_path / "issues_integrity_override.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_import(
            str(issues_file),
            empty_state,
            lang,
            tmp_path / "state.json",
            import_config=ReviewImportConfig(
                manual_override=True,
                manual_attest="Manual calibration approved",
            ),
        )

        assert empty_state["subjective_assessments"]["naming_quality"]["score"] == 40
        assert empty_state["subjective_assessments"]["naming_quality"]["source"] == "manual_override"
        assert (
            empty_state["subjective_assessments"]["naming_quality"]["provisional_override"]
            is True
        )
        assert (
            int(empty_state["subjective_assessments"]["naming_quality"]["provisional_until_scan"])
            == int(empty_state.get("scan_count", 0)) + 1
        )
        audit = empty_state.get("assessment_import_audit", [])
        assert audit and audit[-1]["override_used"] is True
        assert audit[-1]["provisional"] is True
        assert audit[-1]["provisional_count"] == 2

    def test_do_import_rejects_manual_override_with_allow_partial(
        self, empty_state, tmp_path
    ):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        payload = {
            "assessments": {"naming_quality": 40},
            "issues": [],
        }
        issues_file = tmp_path / "issues_invalid_combo.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        with pytest.raises(CommandError):
            _do_import(
                str(issues_file),
                empty_state,
                lang,
                tmp_path / "state.json",
                import_config=ReviewImportConfig(
                    allow_partial=True,
                    manual_override=True,
                    manual_attest="operator note",
                ),
            )

    def test_do_import_rejects_durable_import_for_mismatched_pending_scores_batch(
        self, empty_state, tmp_path
    ):
        blind_packet = tmp_path / "review_packet_blind.json"
        blind_packet.write_text(json.dumps({"command": "review", "dimensions": ["naming_quality"]}))
        packet_hash = hashlib.sha256(blind_packet.read_bytes()).hexdigest()

        payload = {
            "issues": [],
            "assessments": {"naming_quality": 100},
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "claude",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
            },
        }
        issues_file = tmp_path / "incoming_scores.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"
        pending_plan = {
            "queue_order": ["workflow::import-scores"],
            "refresh_state": {
                "pending_import_scores": {
                    "timestamp": "2026-03-10T10:00:00+00:00",
                    "import_file": str(tmp_path / "expected_scores.json"),
                    "normalized_import_file": str((tmp_path / "expected_scores.json").resolve()),
                    "packet_sha256": "expected-sha",
                }
            },
        }

        with (
            patch("amussis.app.commands.review.importing.cmd.has_living_plan", lambda _path=None: True),
            patch("amussis.app.commands.review.importing.cmd.load_plan", lambda _path=None: pending_plan),
        ):
            with pytest.raises(CommandError) as exc:
                _do_import(
                    str(issues_file),
                    empty_state,
                    lang,
                    tmp_path / "state.json",
                    import_config=ReviewImportConfig(
                        attested_external=True,
                        manual_attest=(
                            "I validated this review was completed without awareness of overall "
                            "score and is unbiased."
                        ),
                    ),
                )

        assert "different review batch" in str(exc.value)
        assert "expected packet_sha256" in str(exc.value)

    def test_trusted_internal_import_clears_provisional_flags(self, empty_state, tmp_path):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        empty_state["subjective_assessments"] = {
            "naming_quality": {
                "score": 40,
                "source": "manual_override",
                "assessed_at": "2026-02-01T00:00:00Z",
                "provisional_override": True,
                "provisional_until_scan": 7,
            }
        }
        payload = {
            "assessments": {"naming_quality": 100},
            "issues": [],
        }
        issues_file = tmp_path / "issues_trusted_internal.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_import(
            str(issues_file),
            empty_state,
            lang,
            tmp_path / "state.json",
            import_config=ReviewImportConfig(
                trusted_assessment_source=True,
                trusted_assessment_label="test trusted internal",
            ),
        )

        saved = empty_state["subjective_assessments"]["naming_quality"]
        assert saved["score"] == 100
        assert saved["source"] == "holistic"
        assert "provisional_override" not in saved
        assert "provisional_until_scan" not in saved

    def test_do_import_rebases_on_latest_saved_state(self, tmp_path):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        state_file = tmp_path / "state.json"
        latest_state = build_empty_state()
        latest_state["subjective_assessments"] = {
            "abstraction_fitness": {
                "score": 88,
                "source": "holistic",
                "assessed_at": "2026-02-24T00:00:00+00:00",
            }
        }
        latest_state["assessment_import_audit"] = [
            {
                "timestamp": "2026-02-24T00:00:00+00:00",
                "mode": "trusted_internal",
                "trusted": True,
                "reason": "seed",
                "override_used": False,
                "attested_external": False,
                "provisional": False,
                "provisional_count": 0,
                "attest": "",
                "import_file": "seed.json",
            }
        ]
        state_mod.save_state(latest_state, state_file)

        stale_state = build_empty_state()
        stale_state["subjective_assessments"] = {
            "naming_quality": {
                "score": 42,
                "source": "holistic",
                "assessed_at": "2026-02-01T00:00:00+00:00",
            }
        }

        payload = {
            "assessments": {"logic_clarity": 100},
            "issues": [],
        }
        issues_file = tmp_path / "issues_rebase.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_import(
            str(issues_file),
            stale_state,
            lang,
            state_file,
            import_config=ReviewImportConfig(
                trusted_assessment_source=True,
                trusted_assessment_label="trusted-rebase-test",
            ),
        )

        assessments = stale_state["subjective_assessments"]
        assert "abstraction_fitness" in assessments
        assert "logic_clarity" in assessments
        assert "naming_quality" not in assessments
        audit = stale_state.get("assessment_import_audit", [])
        assert len(audit) == 2
        assert audit[-1]["import_file"] == str(issues_file)

    def test_attested_external_import_applies_durable_assessment(
        self, empty_state, tmp_path
    ):
        from unittest.mock import MagicMock

        from amussis.app.commands.review.importing.cmd import do_import as _do_import

        blind_packet = tmp_path / "review_packet_blind.json"
        blind_packet.write_text(
            json.dumps({"command": "review", "dimensions": ["naming_quality"]})
        )
        packet_hash = hashlib.sha256(blind_packet.read_bytes()).hexdigest()
        payload = {
            "assessments": {"naming_quality": 100},
            "issues": [],
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "claude",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
            },
        }
        issues_file = tmp_path / "issues_attested_external.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_import(
            str(issues_file),
            empty_state,
            lang,
            tmp_path / "state.json",
            import_config=ReviewImportConfig(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
            ),
        )

        saved = empty_state["subjective_assessments"]["naming_quality"]
        assert saved["score"] == 100
        assert saved["source"] == "holistic"
        assert "provisional_override" not in saved
        audit = empty_state.get("assessment_import_audit", [])
        assert audit and audit[-1]["mode"] == "attested_external"
        assert audit[-1]["attested_external"] is True
        assert audit[-1]["packet_sha256"] == packet_hash

    def test_do_validate_import_reports_mode_without_state_mutation(
        self, empty_state, tmp_path, capsys
    ):
        blind_packet = tmp_path / "review_packet_blind.json"
        blind_packet.write_text(
            json.dumps({"command": "review", "dimensions": ["naming_quality"]})
        )
        packet_hash = hashlib.sha256(blind_packet.read_bytes()).hexdigest()
        payload = {
            "assessments": {"naming_quality": 100},
            "issues": [],
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "claude",
                "packet_path": str(blind_packet),
                "packet_sha256": packet_hash,
            },
        }
        issues_file = tmp_path / "validate_issues.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        _do_validate_import(
            str(issues_file),
            lang,
            import_config=ReviewImportConfig(
                attested_external=True,
                manual_attest=(
                    "I validated this review was completed without awareness of overall score "
                    "and is unbiased."
                ),
            ),
        )
        out = capsys.readouterr().out
        assert "Assessment import mode: attested external (durable scores)" in out
        assert "Import payload validation passed." in out
        assert "No state changes were made (--validate-import)." in out
        assert empty_state.get("subjective_assessments", {}) == {}

    def test_do_validate_import_rejects_manual_override_allow_partial_combo(
        self, tmp_path
    ):
        payload = {
            "assessments": {"naming_quality": 88},
            "issues": [],
        }
        issues_file = tmp_path / "validate_invalid_combo.json"
        issues_file.write_text(json.dumps(payload))
        lang = MagicMock()
        lang.name = "typescript"

        with pytest.raises(CommandError):
            _do_validate_import(
                str(issues_file),
                lang,
                import_config=ReviewImportConfig(
                    manual_override=True,
                    manual_attest="operator note",
                    allow_partial=True,
                ),
            )

    def test_do_import_rejects_nonexistent_file(self, empty_state):
        lang = MagicMock()
        lang.name = "typescript"

        with pytest.raises(CommandError):
            _do_import("/nonexistent/issues.json", empty_state, lang, "sp")

    def test_do_import_rejects_non_array(self, empty_state, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text('{"not": "an array"}')

        lang = MagicMock()
        lang.name = "typescript"

        with pytest.raises(CommandError):
            _do_import(str(bad_file), empty_state, lang, "sp")

    def test_do_import_rejects_invalid_json(self, empty_state, tmp_path):
        bad_file = tmp_path / "bad.json"
        bad_file.write_text("not json at all")

        lang = MagicMock()
        lang.name = "typescript"

        with pytest.raises(CommandError):
            _do_import(str(bad_file), empty_state, lang, "sp")

    def test_do_import_fails_closed_on_skipped_issues(self, empty_state, tmp_path):
        payload = {
            "assessments": {"cross_module_architecture": 95},
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "positive_observation",
                    "summary": "Good module boundaries across the codebase",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Boundary modules align with feature folders"],
                    "suggestion": "No change needed",
                    "confidence": "high",
                }
            ],
        }
        issues_file = tmp_path / "partial.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        state_file = tmp_path / "state.json"
        with pytest.raises(CommandError):
            _do_import(str(issues_file), empty_state, lang, state_file)
        assert not state_file.exists()
        assert empty_state.get("subjective_assessments", {}) == {}
        assert empty_state.get("work_items", {}) == {}

    def test_do_import_allow_partial_persists_when_overridden(
        self, empty_state, tmp_path
    ):
        payload = {
            "assessments": {"cross_module_architecture": 95},
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "positive_observation",
                    "summary": "Good module boundaries across the codebase",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Boundary modules align with feature folders"],
                    "suggestion": "No change needed",
                    "confidence": "high",
                }
            ],
        }
        issues_file = tmp_path / "partial_allowed.json"
        issues_file.write_text(json.dumps(payload))

        lang = MagicMock()
        lang.name = "typescript"

        state_file = tmp_path / "state.json"
        _do_import(
            str(issues_file),
            empty_state,
            lang,
            state_file,
            import_config=ReviewImportConfig(allow_partial=True),
        )
        assert state_file.exists()
        assert empty_state.get("subjective_assessments", {}) == {}
        audit = empty_state.get("assessment_import_audit", [])
        assert audit and audit[-1]["mode"] == "issues_only"



class TestSetupLang:
    def test_setup_builds_zone_map(self, tmp_path):
        lang = MagicMock()
        lang.name = "typescript"
        lang.zone_map = None
        lang.dep_graph = None
        lang.build_dep_graph = None
        lang.zone_rules = [ZoneRule(Zone.TEST, ["/tests/"])]
        f1 = str(tmp_path / "src" / "foo.ts")
        f2 = str(tmp_path / "tests" / "foo.test.ts")
        lang.file_finder = MagicMock(return_value=[f1, f2])

        lang_run, files = _setup_lang(lang, tmp_path, {})
        assert files == [f1, f2]
        assert lang_run.zone_map is not None

    def test_setup_returns_files(self, tmp_path):
        lang = MagicMock()
        lang.name = "typescript"
        lang.zone_map = None
        lang.dep_graph = None
        lang.build_dep_graph = None
        lang.zone_rules = []
        lang.file_finder = None

        _lang_run, files = _setup_lang(lang, tmp_path, {})
        assert files == []

    def test_setup_builds_dep_graph(self, tmp_path):
        fake_graph = {"a.ts": {"imports": set(), "importers": set()}}
        lang = MagicMock()
        lang.name = "typescript"
        lang.zone_map = None
        lang.dep_graph = None
        lang.zone_rules = []
        lang.file_finder = None
        lang.build_dep_graph = MagicMock(return_value=fake_graph)

        lang_run, _files = _setup_lang(lang, tmp_path, {})
        assert lang_run.dep_graph == fake_graph

    def test_setup_dep_graph_error_nonfatal(self, tmp_path):
        lang = MagicMock()
        lang.name = "typescript"
        lang.zone_map = None
        lang.dep_graph = None
        lang.zone_rules = []
        lang.file_finder = None
        lang.build_dep_graph = MagicMock(side_effect=RuntimeError("boom"))

        lang_run, files = _setup_lang(lang, tmp_path, {})
        assert files == []
        assert lang_run.dep_graph is None


class TestUpdateReviewCache:
    def test_cache_created_from_scratch(
        self, empty_state, sample_issues_data, tmp_path
    ):
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / "foo.ts").write_text("content")
        (tmp_path / "src" / "bar.ts").write_text("content")
        update_review_cache(
            empty_state,
            sample_issues_data,
            project_root=tmp_path,
        )
        assert "review_cache" in empty_state
        assert "files" in empty_state["review_cache"]

    def test_cache_survives_partial_review_cache(self, sample_issues_data, tmp_path):
        """If review_cache exists without files key, shouldn't crash."""
        state = {"review_cache": {}}
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / "foo.ts").write_text("content")
        (tmp_path / "src" / "bar.ts").write_text("content")
        update_review_cache(
            state,
            sample_issues_data,
            project_root=tmp_path,
        )
        assert "files" in state["review_cache"]


class TestSkippedIssues:
    """Issues missing required fields are tracked and reported."""

    def test_per_file_skipped_missing_fields(self):
        state = build_empty_state()
        data = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "naming_quality",
                    "identifier": "x",
                    "summary": "bad",
                    "confidence": "high",
                },
                {
                    "file": "src/b.ts",
                    "dimension": "naming_quality",
                    "summary": "bad",
                    "confidence": "high",
                },
                {
                    "file": "src/c.ts",
                    "dimension": "naming_quality",
                    "identifier": "y",
                    "summary": "bad",
                },
            ],
        }
        diff = import_review_issues(_as_review_payload(data), state, "typescript")
        assert diff["new"] == 1
        assert diff["skipped"] == 2
        assert len(diff["skipped_details"]) == 2
        assert "identifier" in diff["skipped_details"][0]["missing"]
        assert "confidence" in diff["skipped_details"][1]["missing"]

    def test_per_file_invalid_dimension_skipped(self):
        state = build_empty_state()
        data = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "bogus_dimension",
                    "identifier": "x",
                    "summary": "bad",
                    "confidence": "high",
                },
            ],
        }
        diff = import_review_issues(_as_review_payload(data), state, "typescript")
        assert diff["new"] == 0
        assert diff["skipped"] == 1
        assert "invalid dimension" in diff["skipped_details"][0]["missing"][0]

    def test_holistic_skipped_missing_fields(self):
        state = build_empty_state()
        data = {
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "god_mod",
                    "summary": "too central",
                    "confidence": "high",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Module imports are overly centralized."],
                    "suggestion": "split it",
                },
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "god_mod2",
                    "confidence": "high",
                },
            ],
        }
        diff = import_holistic_issues(_as_review_payload(data), state, "typescript")
        assert diff["new"] == 1
        assert diff["skipped"] == 1
        missing_text = " ".join(diff["skipped_details"][0]["missing"])
        assert any(
            f in missing_text
            for f in ("summary", "suggestion")
        )

    def test_no_skipped_when_all_valid(self):
        state = build_empty_state()
        data = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "naming_quality",
                    "identifier": "x",
                    "summary": "bad",
                    "confidence": "high",
                },
            ],
        }
        diff = import_review_issues(_as_review_payload(data), state, "typescript")
        assert diff["new"] == 1
        assert "skipped" not in diff


class TestAutoResolveOnReImport:
    """Old issues should auto-resolve when re-imported without them."""

    def test_holistic_import_preserves_existing_mechanical_potentials(self):
        state = build_empty_state()
        state["potentials"] = {"typescript": {"unused": 12, "smells": 40}}
        data = {
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "god_mod",
                    "summary": "too central",
                    "confidence": "high",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Core module acts as fan-in hub."],
                    "suggestion": "split it",
                },
            ],
        }
        import_holistic_issues(_as_review_payload(data), state, "typescript")

        pots = state["potentials"]["typescript"]
        assert pots["unused"] == 12
        assert pots["smells"] == 40
        assert pots.get("review", 0) > 0

    def test_holistic_auto_resolve_on_reimport(self):
        state = build_empty_state()

        data1 = {
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "god_mod",
                    "summary": "too central",
                    "confidence": "high",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Single module owns many boundaries."],
                    "suggestion": "split it",
                },
                {
                    "dimension": "abstraction_fitness",
                    "identifier": "util_dump",
                    "summary": "dumping ground",
                    "confidence": "medium",
                    "related_files": ["src/utils.ts"],
                    "evidence": ["Utility file mixes unrelated domains."],
                    "suggestion": "extract domains",
                },
            ],
        }
        diff1 = import_holistic_issues(_as_review_payload(data1), state, "typescript")
        assert diff1["new"] == 2
        open_ids = [
            fid for fid, f in state["work_items"].items() if f["status"] == "open"
        ]
        assert len(open_ids) == 2

        data2 = {
            "issues": [
                {
                    "dimension": "error_consistency",
                    "identifier": "mixed_errors",
                    "summary": "mixed strategies",
                    "confidence": "high",
                    "related_files": ["src/service.ts", "src/handler.ts"],
                    "evidence": ["One path throws, another returns Result."],
                    "suggestion": "consolidate error handling",
                },
            ],
            "review_scope": {
                "full_sweep_included": True,
                "imported_dimensions": [
                    "cross_module_architecture",
                    "abstraction_fitness",
                    "error_consistency",
                ],
            },
        }
        diff2 = import_holistic_issues(_as_review_payload(data2), state, "typescript")
        assert diff2["new"] == 1
        assert diff2["auto_resolved"] >= 2
        still_open = [
            fid for fid, f in state["work_items"].items() if f["status"] == "open"
        ]
        assert len(still_open) == 1

    def test_partial_holistic_reimport_only_resolves_imported_dimensions(self):
        state = build_empty_state()

        data1 = {
            "issues": [
                {
                    "dimension": "cross_module_architecture",
                    "identifier": "god_mod",
                    "summary": "too central",
                    "confidence": "high",
                    "related_files": ["src/a.ts"],
                    "evidence": ["Single module coordinates multiple subsystems."],
                    "suggestion": "split it",
                },
                {
                    "dimension": "abstraction_fitness",
                    "identifier": "util_dump",
                    "summary": "dumping ground",
                    "confidence": "medium",
                    "related_files": ["src/utils.ts"],
                    "evidence": ["Utility module contains mixed concerns."],
                    "suggestion": "extract domains",
                },
            ],
        }
        diff1 = import_holistic_issues(_as_review_payload(data1), state, "typescript")
        assert diff1["new"] == 2

        by_summary = {f["summary"]: fid for fid, f in state["work_items"].items()}
        cross_mod_id = by_summary["too central"]
        abstraction_id = by_summary["dumping ground"]

        data2 = {
            "issues": [
                {
                    "dimension": "abstraction_fitness",
                    "identifier": "layout_bag",
                    "summary": "controller bag still broad",
                    "confidence": "high",
                    "related_files": ["src/controller.ts"],
                    "evidence": ["Controller orchestrates too many responsibilities."],
                    "suggestion": "split into focused hooks",
                },
            ],
            "review_scope": {
                "full_sweep_included": False,
                "imported_dimensions": ["abstraction_fitness"],
            },
        }
        diff2 = import_holistic_issues(_as_review_payload(data2), state, "typescript")
        assert diff2["new"] == 1
        assert diff2["auto_resolved"] >= 1
        assert state["work_items"][abstraction_id]["status"] == "fixed"
        assert state["work_items"][cross_mod_id]["status"] == "open"

    def test_per_file_auto_resolve_on_reimport(self):
        state = build_empty_state()

        data1 = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "naming_quality",
                    "identifier": "x",
                    "summary": "bad name",
                    "confidence": "high",
                },
                {
                    "file": "src/a.ts",
                    "dimension": "type_safety",
                    "identifier": "y",
                    "summary": "unsafe narrowing",
                    "confidence": "medium",
                },
            ],
        }
        diff1 = import_review_issues(_as_review_payload(data1), state, "typescript")
        assert diff1["new"] == 2

        data2 = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "naming_quality",
                    "identifier": "x",
                    "summary": "bad name",
                    "confidence": "high",
                },
            ],
        }
        import_review_issues(_as_review_payload(data2), state, "typescript")
        resolved = [
            f
            for f in state["work_items"].values()
            if f["status"] == "fixed"
            and "not reported in latest per-file" in (f.get("note") or "")
        ]
        assert len(resolved) >= 1

    def test_holistic_does_not_resolve_per_file(self):
        """Holistic re-import should not touch per-file review issues."""
        state = build_empty_state()

        per_file = {
            "issues": [
                {
                    "file": "src/a.ts",
                    "dimension": "naming_quality",
                    "identifier": "x",
                    "summary": "bad name",
                    "confidence": "high",
                },
            ],
        }
        import_review_issues(_as_review_payload(per_file), state, "typescript")
        per_file_ids = [
            fid for fid, f in state["work_items"].items() if f["status"] == "open"
        ]
        assert len(per_file_ids) == 1

        holistic = {"issues": []}
        import_holistic_issues(_as_review_payload(holistic), state, "typescript")
        assert state["work_items"][per_file_ids[0]]["status"] == "open"
