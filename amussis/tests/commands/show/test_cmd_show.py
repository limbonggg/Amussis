"""Tests for show command helper modules (formatting, payload, cmd flow)."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.show.cmd as show_cmd_mod
import amussis.app.commands.show.scope as show_scope_mod
import amussis.state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.show.cmd import cmd_show
from amussis.app.commands.show.formatting import (
    DETAIL_DISPLAY,
    format_detail,
    suppressed_match_estimate,
)
from amussis.app.commands.show.payload import ShowPayloadMeta, build_show_payload
from amussis.app.commands.show.render import show_subjective_followup
from amussis.app.commands.show.scope import resolve_entity, resolve_show_scope
from amussis.base.exception_sets import EXIT_USAGE, CommandError
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[4]


class TestFormatDetail:
    """format_detail builds display-ready parts from a issue detail dict."""

    def test_empty_detail(self):
        assert format_detail({}) == []

    def test_simple_string_fields(self):
        parts = format_detail({"category": "imports", "kind": "default"})
        assert "category: imports" in parts
        assert "kind: default" in parts

    def test_line_number(self):
        parts = format_detail({"line": 42})
        assert "line: 42" in parts

    def test_clippy_detail_renders_line_lint_column_snippet(self):
        parts = format_detail(
            {
                "line": 3,
                "column": 43,
                "code": "clippy::doc_markdown",
                "kind": "doc_markdown",
                "snippet": "//! are UUIDv7 (time-ordered).",
                "suggestion": "try: `UUIDv7`",
            }
        )
        assert "line: 3" in parts
        assert "lint: clippy::doc_markdown" in parts
        assert "column: 43" in parts
        assert "kind: doc_markdown" in parts
        assert "snippet: //! are UUIDv7 (time-ordered)." in parts
        assert "suggestion: try: `UUIDv7`" in parts

    def test_lines_list_truncated(self):
        parts = format_detail({"lines": [1, 2, 3, 4, 5, 6, 7]})
        lines_part = [p for p in parts if p.startswith("lines:")]
        assert len(lines_part) == 1
        assert "6" not in lines_part[0]
        assert "1" in lines_part[0]

    def test_lines_scalar_positive_int_renders_one_line(self):
        assert format_detail({"lines": 5}) == ["lines: 5"]

    @pytest.mark.parametrize(
        "lines", [True, False, 0, -1, 2.5, "5", {"bad": 1}, (5,)]
    )
    def test_malformed_lines_are_dropped_without_raising(self, lines):
        """A non-list ``lines`` value must never reach ``islice``/indexing."""
        assert format_detail({"lines": lines}) == []

    def test_lines_list_filters_malformed_entries_before_cap(self):
        """Booleans and strings drop out, and the five-line cap applies to survivors."""
        detail = {"lines": [1, True, 2, "3", 4, 5, 6, 7]}

        parts = format_detail(detail)

        assert parts == ["lines: 1, 2, 4, 5, 6"]
        assert detail == {"lines": [1, True, 2, "3", 4, 5, 6, 7]}

    def test_signals_list(self):
        parts = format_detail({"signals": ["a", "b", "c", "d"]})
        sig_part = [p for p in parts if p.startswith("signals:")][0]
        assert "a" in sig_part
        assert "c" in sig_part
        assert "d" not in sig_part

    def test_importers_zero_is_shown(self):
        """importers=0 is meaningful and should be displayed."""
        parts = format_detail({"importers": 0})
        assert "importers: 0" in parts

    def test_importers_none_is_hidden(self):
        """importers=None should not show up."""
        parts = format_detail({"importers": None})
        importers_parts = [p for p in parts if "importers" in p]
        assert importers_parts == []

    def test_count_zero_is_hidden(self):
        """count=0 is not meaningful and should be skipped."""
        parts = format_detail({"count": 0})
        count_parts = [p for p in parts if "count" in p]
        assert count_parts == []

    def test_review_truncated_at_80(self):
        long_review = "x" * 200
        parts = format_detail({"review": long_review})
        review_part = [p for p in parts if p.startswith("review:")][0]
        assert len(review_part) < 100

    def test_dupe_pair_display(self):
        detail = {
            "fn_a": {"name": "foo", "line": 10},
            "fn_b": {"name": "bar", "line": 20},
        }
        parts = format_detail(detail)
        pair_part = [p for p in parts if "foo" in p and "bar" in p]
        assert len(pair_part) == 1
        assert "10" in pair_part[0]
        assert "20" in pair_part[0]

    def test_dupe_pair_missing_line(self):
        detail = {
            "fn_a": {"name": "foo"},
            "fn_b": {"name": "bar"},
        }
        parts = format_detail(detail)
        pair_part = [p for p in parts if "foo" in p and "bar" in p]
        assert len(pair_part) == 1

    def test_patterns_used_formatter(self):
        parts = format_detail({"patterns_used": ["singleton", "factory"]})
        pat_part = [p for p in parts if p.startswith("patterns:")][0]
        assert "singleton" in pat_part
        assert "factory" in pat_part

    def test_pattern_evidence_formatter(self):
        parts = format_detail({
            "pattern_evidence": {
                "useAutoSaveSettings": [{"file": "src/a.ts", "line": 12}],
                "useToolSettings": [{"file": "src/b.ts", "line": 9}, {"file": "src/c.ts", "line": 30}],
            }
        })
        ev_part = [p for p in parts if p.startswith("evidence:")][0]
        assert "useAutoSaveSettings:1 file(s)" in ev_part
        assert "useToolSettings:2 file(s)" in ev_part

    def test_outliers_truncated(self):
        parts = format_detail({"outliers": ["a", "b", "c", "d", "e", "f", "g"]})
        out_part = [p for p in parts if p.startswith("outliers:")][0]
        assert "f" not in out_part

    def test_string_detail_is_rendered(self):
        parts = format_detail("Clusters: alpha, beta")
        assert parts == ["detail: Clusters: alpha, beta"]

    def test_non_dict_non_string_detail_is_ignored(self):
        assert format_detail(123) == []


class TestBuildShowPayload:
    """build_show_payload produces structured JSON for query and --output."""

    def _make_issue(
        self, fid, *, file="a.ts", detector="unused", tier=2, confidence="high"
    ):
        return {
            "id": fid,
            "file": file,
            "detector": detector,
            "tier": tier,
            "confidence": confidence,
            "summary": f"Issue {fid}",
            "detail": {},
        }

    def test_empty_matches(self):
        result = build_show_payload([], "*.ts", "open")
        assert result["total"] == 0
        assert result["query"] == "*.ts"
        assert result["status_filter"] == "open"
        assert result["summary"]["files"] == 0
        assert result["by_file"] == {}


class TestSuppressedMatchEstimate:
    def _make_issue(self, fid, *, file="a.ts", detector="unused",
                      tier=2, confidence="high"):
        return {
            "id": fid, "file": file, "detector": detector,
            "tier": tier, "confidence": confidence,
            "summary": f"Issue {fid}", "detail": {},
        }

    def test_detector_name(self):
        assert suppressed_match_estimate("smells", {"smells": 4}) == 4

    def test_detector_prefix_pattern(self):
        assert suppressed_match_estimate("smells::*::x", {"smells": 7}) == 7

    def test_unknown_pattern_returns_zero(self):
        assert suppressed_match_estimate("nope", {"smells": 3}) == 0

    def test_single_issue(self):
        issues = [self._make_issue("unused::a.ts::foo")]
        result = build_show_payload(issues, "a.ts", "open")
        assert result["total"] == 1
        assert result["summary"]["files"] == 1
        assert result["summary"]["by_tier"] == {"T2": 1}
        assert result["summary"]["by_detector"] == {"unused": 1}
        assert "a.ts" in result["by_file"]
        assert len(result["by_file"]["a.ts"]) == 1

    def test_multiple_files_and_detectors(self):
        issues = [
            self._make_issue(
                "unused::a.ts::foo", file="a.ts", detector="unused", tier=2
            ),
            self._make_issue(
                "smells::b.ts::bar", file="b.ts", detector="smells", tier=3
            ),
            self._make_issue(
                "unused::a.ts::baz", file="a.ts", detector="unused", tier=2
            ),
        ]
        result = build_show_payload(issues, "*", "open")
        assert result["total"] == 3
        assert result["summary"]["files"] == 2
        assert result["summary"]["by_tier"] == {"T2": 2, "T3": 1}
        assert result["summary"]["by_detector"]["unused"] == 2
        assert result["summary"]["by_detector"]["smells"] == 1

    def test_by_file_sorted_by_count_descending(self):
        issues = [
            self._make_issue("a1", file="a.ts"),
            self._make_issue("a2", file="a.ts"),
            self._make_issue("a3", file="a.ts"),
            self._make_issue("b1", file="b.ts"),
        ]
        result = build_show_payload(issues, "*", "open")
        files = list(result["by_file"].keys())
        assert files[0] == "a.ts"

    def test_by_detector_sorted_by_count_descending(self):
        issues = [
            self._make_issue("a1", detector="alpha"),
            self._make_issue("a2", detector="alpha"),
            self._make_issue("b1", detector="beta"),
        ]
        result = build_show_payload(issues, "*", "open")
        dets = list(result["summary"]["by_detector"].keys())
        assert dets[0] == "alpha"

    def test_payload_includes_hidden_metadata_when_provided(self):
        issues = [self._make_issue("a1", detector="alpha")]
        result = build_show_payload(
            issues,
            "*",
            "open",
            meta=ShowPayloadMeta(
                total_matches=4,
                hidden_by_detector={"alpha": 3},
                noise_budget=1,
                global_noise_budget=2,
            ),
        )
        assert result["total"] == 1
        assert result["total_matching"] == 4
        assert result["hidden"]["total"] == 3
        assert result["hidden"]["by_detector"] == {"alpha": 3}
        assert result["noise_budget"] == 1
        assert result["noise_global_budget"] == 2


class TestShowModuleSanity:
    """Verify the module imports and has expected exports."""

    def test_detail_display_is_list_of_tuples(self):
        assert isinstance(DETAIL_DISPLAY, list)
        for entry in DETAIL_DISPLAY:
            assert len(entry) == 3
            key, label, fmt = entry
            assert isinstance(key, str)
            assert isinstance(label, str)
            assert fmt is None or callable(fmt)


class TestShowSubjectiveFollowup:
    def test_legacy_penalty_state_prints_no_anti_gaming_warning(self, capsys):
        """Planted legacy penalized/warn state produces no anti-gaming output."""
        dim_scores = {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
            "Logic clarity": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
        }

        for status in ("penalized", "warn"):
            state = {
                "subjective_integrity": {
                    "status": status,
                    "target_score": 95.0,
                    "matched_count": 2,
                    "matched_dimensions": ["naming_quality", "logic_clarity"],
                    "reset_dimensions": ["naming_quality", "logic_clarity"],
                },
                "dimension_scores": dim_scores,
            }
            show_subjective_followup(state, 95.0)
            out = capsys.readouterr().out
            assert "were reset to 0.0" not in out
            assert "Anti-gaming safeguard applied" not in out
            assert "Subjective integrity" not in out
            assert "parked on the scoring target" not in out
            assert "review --prepare --force-review-rerun --dimensions" not in out
            assert "naming_quality" not in out
            assert "logic_clarity" not in out


class TestCmdShowBackendIntegration:
    def _patch_common(self, monkeypatch, *, state):
        monkeypatch.setattr(
            show_cmd_mod,
            "command_runtime",
            lambda _args: CommandRuntime(
                config={},
                state=state,
                state_path="/tmp/fake-state.json",
            ),
        )
        monkeypatch.setattr(
            state_mod, "resolve_issue_noise_settings", lambda _cfg: (10, 0, None)
        )
        monkeypatch.setattr(
            state_mod, "apply_issue_noise_budget", lambda matches, **_k: (matches, {})
        )
        monkeypatch.setattr(show_cmd_mod, "compute_narrative", lambda *a, **k: {})
        monkeypatch.setattr(show_cmd_mod, "resolve_lang", lambda _args: None)

    def test_show_missing_pattern_raises_usage_error(self, monkeypatch, capsys):
        """A missing pattern must raise through the ``CommandError`` funnel.

        This test previously pinned the violation: it asserted ``SystemExit(2)``
        and the usage message on *stdout*. The command itself must now write
        nothing on either channel; ``cli.py``'s funnel prints to stderr and
        exits 2 (pinned end-to-end in ``TestShowCliChannels`` below).
        """
        self._patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "."},
        )
        monkeypatch.setattr(show_cmd_mod, "check_config_staleness", lambda _config: None)
        monkeypatch.setattr(show_cmd_mod, "print_triage_guardrail_info", lambda **_kwargs: None)
        args = SimpleNamespace(pattern=None, status="open", chronic=False, no_budget=True)
        with pytest.raises(CommandError) as error:
            cmd_show(args)
        assert error.value.exit_code == EXIT_USAGE
        assert "Pattern required (or use --chronic)" in error.value.message
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == ""

    def test_show_uses_shared_queue_for_pattern_filter(self, monkeypatch, capsys):
        self._patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "src"},
        )
        calls = []
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        def fake_queue(_state, **kwargs):
            calls.append(kwargs)
            return {
                "items": [
                    {
                        "id": "smells::src/a.py::x",
                        "kind": "issue",
                        "detector": "smells",
                        "file": "src/a.py",
                        "tier": 3,
                        "confidence": "medium",
                        "summary": "X",
                        "detail": {},
                        "status": "open",
                    }
                ]
            }

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern="src/a.py",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert calls
        queue_options = calls[0]["options"]
        assert queue_options.scope == "src/a.py"
        assert queue_options.status == "open"
        assert "1 open issues matching 'src/a.py'" in out

    def test_show_chronic_forces_open_status(self, monkeypatch):
        self._patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "."},
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)
        captured = {}

        def fake_queue(_state, **kwargs):
            captured.update(kwargs)
            return {"items": []}

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern=None,
            status="all",
            chronic=True,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        queue_options = captured["options"]
        assert queue_options.chronic is True
        assert queue_options.status == "open"

    def test_show_subjective_lists_requests_and_open_subjective_findings(
        self, monkeypatch, capsys
    ):
        """`show subjective` must display open subjective work, not a dead literal.

        ``review::`` findings on subjective dimensions and
        ``subjective_review::`` assessment requests are exactly the work the
        view advertises; neither matches the literal scope ``subjective``.
        """
        review_id = "review::src/a.py::x"
        request_id = "subjective_review::.::naming_quality"
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "scan_path": ".",
                "issues": {
                    review_id: {
                        "id": review_id,
                        "detector": "review",
                        "status": "open",
                        "file": "src/a.py",
                        "tier": 2,
                        "confidence": "high",
                        "summary": "Rename local helper",
                        "detail": {"dimension": "naming_quality"},
                    },
                    request_id: {
                        "id": request_id,
                        "detector": "subjective_review",
                        "status": "open",
                        "file": ".",
                        "tier": 1,
                        "confidence": "high",
                        "summary": "Assess naming quality",
                        "detail": {"dimension": "naming_quality"},
                    },
                },
                "dimension_scores": {
                    "Naming quality": {
                        "score": 82.0,
                        "strict": 80.0,
                        "failing": 0,
                        "detectors": {"subjective_assessment": {}},
                    },
                },
            },
        )
        args = SimpleNamespace(
            pattern="subjective",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
            notes=None,
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "No open issues matching" not in out
        assert review_id in out
        assert request_id in out

    def test_show_subjective_matches_canonical_dimension_key_not_display_slug(
        self, monkeypatch, capsys
    ):
        """A display key ("High elegance") must match its canonical key.

        Review findings carry the canonical dimension key
        (``high_level_elegance``). The view used to slug the ``dimension_scores``
        display name into ``high_elegance``, so every finding on that dimension
        vanished and the view claimed there was no open subjective work.
        """
        review_id = "review::src/a.py::x"
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "scan_path": ".",
                "issues": {
                    review_id: {
                        "id": review_id,
                        "detector": "review",
                        "status": "open",
                        "file": "src/a.py",
                        "tier": 2,
                        "confidence": "high",
                        "summary": "Naming boundary is misleading",
                        "detail": {"dimension": "high_level_elegance"},
                    },
                },
                "dimension_scores": {
                    "High elegance": {
                        "score": 82.0,
                        "strict": 80.0,
                        "failing": 0,
                        "checks": 10,
                        "detectors": {
                            "subjective_assessment": {
                                "dimension_key": "high_level_elegance"
                            }
                        },
                    },
                },
            },
        )
        args = SimpleNamespace(
            pattern="subjective",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
            notes=None,
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "No open subjective work" not in out
        assert review_id in out

    def test_show_subjective_review_is_narrow(self, monkeypatch, capsys):
        """`show subjective_review` shows assessment requests only, not review findings."""
        review_id = "review::src/a.py::x"
        request_id = "subjective_review::.::naming_quality"
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "scan_path": ".",
                "issues": {
                    review_id: {
                        "id": review_id,
                        "detector": "review",
                        "status": "open",
                        "file": "src/a.py",
                        "tier": 2,
                        "confidence": "high",
                        "summary": "Rename local helper",
                        "detail": {"dimension": "naming_quality"},
                    },
                    request_id: {
                        "id": request_id,
                        "detector": "subjective_review",
                        "status": "open",
                        "file": ".",
                        "tier": 1,
                        "confidence": "high",
                        "summary": "Assess naming quality",
                        "detail": {"dimension": "naming_quality"},
                    },
                },
                "dimension_scores": {
                    "Naming quality": {
                        "score": 82.0,
                        "strict": 80.0,
                        "failing": 0,
                        "detectors": {"subjective_assessment": {}},
                    },
                },
            },
        )
        args = SimpleNamespace(
            pattern="subjective_review",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
            notes=None,
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert request_id in out
        assert review_id not in out

    def test_show_chronic_header_omits_empty_pattern(self, monkeypatch, capsys):
        """A pattern-less chronic view must not print "issues matching ''"."""
        self._patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "."},
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        def fake_queue(_state, **_kwargs):
            return {
                "items": [
                    {
                        "id": "smells::src/a.py::x",
                        "kind": "issue",
                        "detector": "smells",
                        "file": "src/a.py",
                        "tier": 3,
                        "confidence": "medium",
                        "summary": "X",
                        "detail": {},
                        "status": "open",
                    }
                ]
            }

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern=None,
            status="open",
            chronic=True,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "1 open issues\n" in out
        assert "matching ''" not in out

    def test_show_header_discloses_hidden_matches(self, monkeypatch, capsys):
        """With a noise budget hiding matches, the header states surfaced of total.

        Rendered before the fix: ``1 open issues matching 'smells'`` above
        ``2 hidden`` — the header claimed a population smaller than the one
        that actually matched.
        """
        self._patch_common(
            monkeypatch,
            state={"last_scan": "2026-01-01", "issues": {}, "scan_path": "."},
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)
        items = [
            {
                "id": f"smells::src/a{i}.py::x",
                "kind": "issue",
                "detector": "smells",
                "file": f"src/a{i}.py",
                "tier": 3,
                "confidence": "medium",
                "summary": "X",
                "detail": {},
                "status": "open",
            }
            for i in range(3)
        ]
        monkeypatch.setattr(
            show_scope_mod, "build_work_queue", lambda _state, **_k: {"items": items}
        )
        monkeypatch.setattr(
            state_mod, "resolve_issue_noise_settings", lambda _cfg: (1, 0, None)
        )
        monkeypatch.setattr(
            state_mod,
            "apply_issue_noise_budget",
            lambda matches, **_k: (matches[:1], {"smells": 2}),
        )
        args = SimpleNamespace(
            pattern="smells",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "1 of 3 open issues matching 'smells'" in out
        assert "(2 hidden by noise budget)" in out

    def test_show_subjective_renders_dashboard(self, monkeypatch, capsys):
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "issues": {},
                "scan_path": ".",
                "dimension_scores": {
                    "Naming quality": {
                        "score": 82.0,
                        "strict": 80.0,
                        "failing": 2,
                        "detectors": {"subjective_assessment": {}},
                    },
                },
            },
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        args = SimpleNamespace(
            pattern="subjective",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
            notes=None,
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "Subjective quality" in out
        assert "Naming quality" in out

    def test_show_subjective_dimension_by_key(self, monkeypatch, capsys):
        """show naming_quality → shows score + subjective explanation, not 'No issues'."""
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "issues": {
                    "review::src/a.py::1": {
                        "id": "review::src/a.py::1",
                        "detector": "review",
                        "status": "open",
                        "file": "src/a.py",
                        "detail": {"dimension": "naming_quality"},
                    },
                },
                "scan_path": ".",
                "dimension_scores": {
                    "Naming quality": {
                        "score": 90.0,
                        "strict": 88.0,
                        "failing": 1,
                        "detectors": {"subjective_assessment": {}},
                    },
                },
            },
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        def fake_queue(_state, **kwargs):
            return {"items": []}

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern="naming_quality",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "Naming quality" in out
        assert "90.0%" in out
        assert "subjective dimension" in out
        assert "No open issues matching" not in out

    def test_show_mechanical_dimension_not_labeled_subjective(
        self, monkeypatch, capsys
    ):
        """show security with no open issues prints score + 'No open issues',
        NOT 'subjective dimension'."""
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "issues": {},
                "scan_path": ".",
                "dimension_scores": {
                    "Security": {
                        "score": 100.0,
                        "strict": 100.0,
                        "failing": 0,
                        "detectors": {"security": {}, "cycles": {}},
                    },
                },
            },
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        def fake_queue(_state, **kwargs):
            return {"items": []}

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern="security",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "Security: 100.0% health" in out
        assert "No open issues for Security" in out
        assert "subjective dimension" not in out

    def test_show_mechanical_dimension_with_issues(self, monkeypatch, capsys):
        """show security with open issues from security AND cycles detectors shows both."""
        security_issue = {
            "id": "security::src/a.py::xss",
            "kind": "issue",
            "detector": "security",
            "file": "src/a.py",
            "tier": 4,
            "confidence": "high",
            "summary": "XSS vulnerability",
            "detail": {},
            "status": "open",
        }
        cycles_issue = {
            "id": "cycles::src/b.py::cycle",
            "kind": "issue",
            "detector": "cycles",
            "file": "src/b.py",
            "tier": 4,
            "confidence": "medium",
            "summary": "Dependency cycle",
            "detail": {},
            "status": "open",
        }
        self._patch_common(
            monkeypatch,
            state={
                "last_scan": "2026-01-01",
                "issues": {
                    "security::src/a.py::xss": security_issue,
                    "cycles::src/b.py::cycle": cycles_issue,
                },
                "scan_path": ".",
            },
        )
        monkeypatch.setattr(show_cmd_mod, "write_query", lambda _payload: None)

        call_count = {"n": 0}

        def fake_queue(_state, **kwargs):
            call_count["n"] += 1
            scope = kwargs.get("options", kwargs).scope
            if scope == "security":
                return {"items": [security_issue]}
            if scope == "cycles":
                return {"items": [cycles_issue]}
            return {"items": []}

        monkeypatch.setattr(show_scope_mod, "build_work_queue", fake_queue)
        args = SimpleNamespace(
            pattern="security",
            status="open",
            chronic=False,
            code=False,
            top=20,
            output=None,
            lang=None,
            path=".",
        )
        cmd_show(args)
        out = capsys.readouterr().out
        assert "2 open issues matching 'Security'" in out
        assert "subjective dimension" not in out


class TestResolveEntity:
    """Unit tests for resolve_entity()."""

    def test_security_is_mechanical_dimension(self):
        entity = resolve_entity("security", {})
        assert entity.kind == "dimension"
        assert entity.is_subjective is False
        assert "security" in entity.detectors
        assert "cycles" in entity.detectors

    def test_naming_quality_is_subjective_dimension(self):
        state = {
            "dimension_scores": {
                "Naming quality": {
                    "score": 90.0,
                    "strict": 88.0,
                    "detectors": {"subjective_assessment": {}},
                },
            },
        }
        entity = resolve_entity("naming_quality", state)
        assert entity.kind == "dimension"
        assert entity.is_subjective is True
        assert entity.display_name == "Naming quality"

    def test_file_path_is_passthrough(self):
        entity = resolve_entity("src/foo.py", {})
        assert entity.kind == "file_or_pattern"
        assert entity.display_name == "src/foo.py"
        assert entity.is_subjective is False

    def test_subjective_is_special_view(self):
        entity = resolve_entity("subjective", {})
        assert entity.kind == "special_view"

    def test_concerns_is_special_view(self):
        entity = resolve_entity("concerns", {})
        assert entity.kind == "special_view"

    def test_file_health_is_mechanical_dimension(self):
        entity = resolve_entity("file_health", {})
        assert entity.kind == "dimension"
        assert entity.is_subjective is False
        assert "structural" in entity.detectors

    def test_show_structural_loads_medium_confidence_matches(self):
        state = {
            "issues": {
                "structural::src/lib.rs::large": {
                    "detector": "structural",
                    "file": "src/lib.rs",
                    "status": "open",
                    "confidence": "medium",
                    "summary": "Large file has mixed responsibilities",
                    "detail": {},
                }
            },
            "scan_path": ".",
        }

        matches = show_scope_mod.load_matches(
            state,
            scope="structural",
            status_filter="open",
            chronic=False,
        )

        assert [item["id"] for item in matches] == ["structural::src/lib.rs::large"]

    def test_duplication_is_mechanical_dimension(self):
        entity = resolve_entity("duplication", {})
        assert entity.kind == "dimension"
        assert entity.is_subjective is False
        assert "dupes" in entity.detectors


class TestResolveShowScope:
    """resolve_show_scope returns (pattern, status_filter, scope) or raises."""

    def test_pattern_passthrough(self):
        args = SimpleNamespace(pattern="src/a.py", status="all", chronic=False)
        assert resolve_show_scope(args) == ("src/a.py", "all", "src/a.py")

    def test_chronic_without_pattern_uses_sentinel(self):
        """No pattern + --chronic resolves to an empty pattern, not a token.

        The old ``"<chronic>"`` placeholder leaked into the no-match line as
        "No open issues matching: <chronic>" — a token the user never typed.
        """
        args = SimpleNamespace(pattern=None, status="all", chronic=True)
        assert resolve_show_scope(args) == ("", "open", None)

    def test_chronic_with_pattern_keeps_scope(self):
        args = SimpleNamespace(pattern="smells", status="all", chronic=True)
        assert resolve_show_scope(args) == ("smells", "open", "smells")

    def test_missing_pattern_raises_usage_error(self):
        args = SimpleNamespace(pattern=None, status="open", chronic=False)
        with pytest.raises(CommandError) as error:
            resolve_show_scope(args)
        assert error.value.exit_code == EXIT_USAGE
        assert "Pattern required (or use --chronic)" in error.value.message

    def test_empty_pattern_raises_usage_error(self):
        args = SimpleNamespace(pattern="", status="open", chronic=False)
        with pytest.raises(CommandError) as error:
            resolve_show_scope(args)
        assert error.value.exit_code == EXIT_USAGE


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    """Return a child environment rooted entirely inside the fixture."""
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _scanned_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """A minimal project plus a scanned state file holding one open issue.

    The state file sits in the project's own ``.amussis`` directory.  It
    cannot live at ``tmp_path / "state.json"``: ``--state`` is a write door, so
    a state-shaped name outside any state directory is refused (exit ``2``)
    before it is read, and these tests want a state the command actually loads.
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["scan_path"] = "."
    state["work_items"]["smells::src/sample.py::sample"] = {
        "kind": "issue",
        "detector": "smells",
        "file": "src/sample.py",
        "tier": 3,
        "confidence": "medium",
        "summary": "Sample finding",
        "detail": {},
        "status": "open",
    }
    state_file = root / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return root, state_file


class TestShowCliChannels:
    """Usage errors belong on stderr; stdout stays clean for the payload.

    Each test runs ``python -m amussis`` in a subprocess and captures the
    two streams separately -- merging them (``2>&1``) hides exactly the leak
    these tests pin.
    """

    def _run(
        self, tmp_path: Path, root: Path, *args: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "amussis", *args],
            cwd=root,
            env=_cli_env(root, tmp_path),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=120,
            check=False,
        )

    def test_bare_show_without_scans_is_still_a_usage_error(self, tmp_path):
        """No state, no scans: a missing pattern is still a usage error.

        Validation runs before ``require_issue_inventory`` and the diagnostic
        warnings, so this holds in every environment -- an unscanned project
        or a stale global skill install cannot put prose on stdout first, and
        the old "No scans yet" stdout banner (exit 0) must not win.
        """
        root = tmp_path / "project"
        (root / "src").mkdir(parents=True)
        (root / "src" / "sample.py").write_text(
            "def answer():\n    return 42\n", encoding="utf-8"
        )
        result = self._run(tmp_path, root, "show")
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stdout == ""
        assert "Pattern required (or use --chronic)" in result.stderr

    def test_bare_show_usage_error_on_stderr_only(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(tmp_path, root, "show", "--state", str(state_file))
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stdout == ""
        assert "Pattern required (or use --chronic)" in result.stderr

    def test_show_output_without_pattern_writes_no_file(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        out_file = tmp_path / "result.json"
        result = self._run(
            tmp_path, root, "show", "--state", str(state_file),
            "--output", str(out_file),
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert result.stdout == ""
        assert "Pattern required (or use --chronic)" in result.stderr
        assert not out_file.exists()

    def test_valid_show_prose_still_on_stdout(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", "src/sample.py", "--state", str(state_file)
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1 open issues matching 'src/sample.py'" in result.stdout
        assert "Pattern required" not in result.stderr

    def test_valid_show_output_writes_json_file(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        out_file = tmp_path / "result.json"
        result = self._run(
            tmp_path, root, "show", "src/sample.py", "--state", str(state_file),
            "--output", str(out_file),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(out_file.read_text(encoding="utf-8"))
        assert payload["query"] == "src/sample.py"
        assert payload["total"] == 1
        assert "src/sample.py" in payload["by_file"]

    @pytest.mark.parametrize(
        "json_argv",
        [("--json",), ("--format", "json")],
        ids=["json-flag", "format-json"],
    )
    def test_show_json_stdout_is_one_document_for_matches(
        self, tmp_path, json_argv
    ):
        """``show --json`` reuses the ``--output`` document on stdout itself.

        ``json.loads`` of the *whole* stdout is the assertion: any prose
        line (header, agent plan, guardrail banner) before or after the
        document would make the parse fail.
        """
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", "src/sample.py", "--state", str(state_file),
            *json_argv,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["command"] == "show"
        assert document["query"] == "src/sample.py"
        assert document["total"] == 1
        assert document["total_matching"] == 1
        assert "src/sample.py" in document["by_file"]
        assert "open issues matching" not in result.stdout
        assert result.stdout.endswith("\n")

    def test_show_json_stdout_is_one_document_for_zero_matches(self, tmp_path):
        """Zero matches is a document too, not prose and not empty stdout."""
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", "src/missing.py", "--state", str(state_file),
            "--json",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["command"] == "show"
        assert document["query"] == "src/missing.py"
        assert document["total"] == 0
        assert document["total_matching"] == 0
        assert document["by_file"] == {}
        assert "No open issues" not in result.stdout

    def test_show_json_clean_mechanical_dimension_is_a_zero_document(
        self, tmp_path
    ):
        """A clean dimension answers with the empty schema, not prose.

        The terminal form prints score prose for this view; in JSON mode
        the same view is a zero-match query (it writes a document when
        issues exist), so it must not fall through to that prose.
        """
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", "security", "--state", str(state_file),
            "--format", "json",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["query"] == "Security"
        assert document["total"] == 0
        assert document["by_file"] == {}
        assert "No open issues" not in result.stdout

    @pytest.mark.parametrize("pattern", ["src/missing.py", "security"])
    def test_show_json_output_zero_match_writes_file_only(
        self, tmp_path, pattern
    ):
        """``--output`` wins over JSON stdout on the zero-match path too."""
        root, state_file = _scanned_fixture(tmp_path)
        out_file = tmp_path / "zero.json"
        result = self._run(
            tmp_path, root, "show", pattern, "--state", str(state_file),
            "--json", "--output", str(out_file),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == ""
        document = json.loads(out_file.read_text(encoding="utf-8"))
        assert document["command"] == "show"
        assert document["total"] == 0
        assert document["by_file"] == {}

    @pytest.mark.parametrize("pattern", ["concerns", "subjective"])
    def test_show_json_payloadless_views_refuse_with_one_document(
        self, tmp_path, pattern
    ):
        """Views with no JSON payload refuse -- in JSON, with the exit code.

        The refusal keeps exit 2 and the stderr prose, and stdout carries
        exactly one error document instead of the view's terminal prose.
        """
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", pattern, "--state", str(state_file), "--json",
        )
        assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["error"]["code"] == "usage"
        assert document["error"]["exit_code"] == EXIT_USAGE
        assert pattern in document["error"]["message"]
        assert "has no JSON payload" in document["error"]["message"]
        assert "has no JSON payload" in result.stderr

    def test_show_json_output_payloadless_refusal_writes_no_file(
        self, tmp_path
    ):
        """``--output`` does not swallow the refusal document either.

        The payload stays file-only on success, but a refused invocation
        writes no file, so the one JSON error document is the only place
        the reason can travel -- mirroring ``next``'s self-emit.
        """
        root, state_file = _scanned_fixture(tmp_path)
        out_file = tmp_path / "result.json"
        result = self._run(
            tmp_path, root, "show", "concerns", "--state", str(state_file),
            "--json", "--output", str(out_file),
        )
        assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["error"]["code"] == "usage"
        assert "has no JSON payload" in document["error"]["message"]
        assert not out_file.exists()

    def test_show_json_missing_pattern_refuses_with_one_document(self, tmp_path):
        """A usage refusal inside the handler also answers with one document."""
        root, state_file = _scanned_fixture(tmp_path)
        result = self._run(
            tmp_path, root, "show", "--state", str(state_file), "--format", "json",
        )
        assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
        document = json.loads(result.stdout)
        assert document["error"]["code"] == "usage"
        assert "Pattern required" in document["error"]["message"]
        assert "Pattern required" in result.stderr
