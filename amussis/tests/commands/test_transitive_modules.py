"""Direct unit tests for modules that were previously only transitively tested.

Tests cover:
  1. amussis.app.commands.resolve.render
  2. amussis.app.commands.status.strict_target
  3. amussis.app.commands.autofix.preview
  4. amussis.app.commands.viz
  5. amussis.app.commands.review.cmd
"""

from __future__ import annotations

import argparse
from unittest.mock import MagicMock, patch

import pytest

from amussis.app.commands.resolve.render import (
    _print_next_command,
    _print_resolve_summary,
    _print_subjective_reset_hint,
)
from amussis.base.exception_sets import CommandError, EXIT_USAGE


class TestPrintResolveSummary:
    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_basic_summary(self, _mock_colorize, capsys):
        _print_resolve_summary(status="fixed", all_resolved=["f1", "f2"])
        out = capsys.readouterr().out
        assert "Resolved 2 issue(s) as fixed:" in out
        assert "f1" in out
        assert "f2" in out

    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_truncation_over_20(self, _mock_colorize, capsys):
        ids = [f"issue-{i}" for i in range(25)]
        _print_resolve_summary(status="fixed", all_resolved=ids)
        out = capsys.readouterr().out
        assert "... and 5 more" in out
        assert "issue-20" not in out


class TestPrintNextCommand:
    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_no_open_remaining(self, _mock_colorize, capsys):
        state = {"issues": {"f1": {"status": "fixed", "detector": "smells"}}}
        result = _print_next_command(state)
        out = capsys.readouterr().out
        assert "amussis scan" in out
        assert result == "amussis scan"

    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_review_remaining(self, _mock_colorize, capsys):
        state = {
            "issues": {
                "f1": {"status": "open", "detector": "review"},
                "f2": {"status": "open", "detector": "review"},
            }
        }
        result = _print_next_command(state)
        out = capsys.readouterr().out
        assert "2 issues remaining" in out
        assert result == "amussis next"

    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_single_review_remaining_no_plural(self, _mock_colorize, capsys):
        state = {
            "issues": {"f1": {"status": "open", "detector": "review"}}
        }
        _print_next_command(state)
        out = capsys.readouterr().out
        assert "1 issue remaining" in out


class TestPrintSubjectiveResetHint:
    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_no_hint_when_no_review_issues(self, _mock_colorize, capsys):
        state = {
            "issues": {"f1": {"detector": "smells", "status": "open"}},
            "subjective_assessments": {"Code quality": 5.0},
        }
        args = argparse.Namespace()
        _print_subjective_reset_hint(
            args=args, state=state, all_resolved=["f1"], prev_subjective_scores={}
        )
        assert capsys.readouterr().out == ""

    @patch("amussis.app.commands.resolve.render.colorize", side_effect=lambda t, _c: t)
    def test_hint_shown_for_resolved_review_issues(self, _mock_colorize, capsys):
        state = {
            "issues": {
                "f1": {
                    "detector": "review",
                    "status": "fixed",
                    "detail": {"dimension": "Code quality"},
                },
            },
            "subjective_assessments": {"Code quality": 5.0},
        }
        args = argparse.Namespace()
        _print_subjective_reset_hint(
            args=args, state=state, all_resolved=["f1"], prev_subjective_scores={}
        )
        out = capsys.readouterr().out
        assert "Subjective scores unchanged" in out
        assert "Code quality" in out


from amussis.app.commands.status.strict_target import (  # noqa: E402
    format_strict_target_progress,
)


class TestFormatStrictTargetProgress:
    def test_none_input(self):
        lines, target, gap = format_strict_target_progress(None)
        assert lines == []
        assert target is None
        assert gap is None

    def test_non_dict_input(self):
        lines, target, gap = format_strict_target_progress("not a dict")
        assert lines == []
        assert target is None
        assert gap is None

    def test_warning_only(self):
        lines, target, gap = format_strict_target_progress(
            {"warning": "Low data confidence"}
        )
        assert len(lines) == 1
        assert "Low data confidence" in lines[0][0]
        assert lines[0][1] == "yellow"
        assert target is None

    def test_target_without_current(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0}
        )
        assert target == 80.0
        assert gap is None
        assert any("unavailable" in line for line, _ in lines)

    def test_below_target(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0, "current": 70.0, "gap": 10.0, "state": "below"}
        )
        assert target == 80.0
        assert gap == 10.0
        assert any("below target" in line for line, _ in lines)
        assert any(color == "yellow" for _, color in lines)

    def test_above_target(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0, "current": 90.0, "gap": -10.0, "state": "above"}
        )
        assert target == 80.0
        assert gap == -10.0
        assert any("above target" in line for line, _ in lines)
        assert any(color == "green" for _, color in lines)

    def test_on_target(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0, "current": 80.0, "gap": 0.0, "state": "on"}
        )
        assert target == 80.0
        assert gap == 0.0
        assert any("on target" in line for line, _ in lines)

    def test_gap_computed_when_missing(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0, "current": 70.0, "state": "below"}
        )
        assert gap == 10.0

    def test_warning_plus_below(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80.0, "current": 70.0, "gap": 10.0, "state": "below", "warning": "Low confidence"}
        )
        assert len(lines) == 2
        assert "Low confidence" in lines[0][0]
        assert "below target" in lines[1][0]

    def test_integer_target(self):
        lines, target, gap = format_strict_target_progress(
            {"target": 80, "current": 75, "gap": 5, "state": "below"}
        )
        assert target == 80.0
        assert isinstance(target, float)

    def test_imperfect_current_does_not_read_as_perfect(self):
        """``current`` is a persisted measurement, so it displays rounded.

        Stored raw it printed ``currently 100.0/100 (0.0 below target)``: a
        score that is simultaneously perfect and short of the target.
        """
        lines, _target, gap = format_strict_target_progress(
            {"target": 100.0, "current": 99.96, "gap": 0.0, "state": "below"}
        )
        line = lines[0][0]
        assert "currently 99.9/100" in line
        assert "currently 100.0" not in line
        assert "(0.1 below target)" in line
        assert gap == 0.1

    def test_stored_state_cannot_contradict_the_displayed_numbers(self):
        """A stored ``state`` for a score that has since moved is stale.

        The verdict is derived from target-minus-displayed-current instead, so
        the line can never claim "on target" for a 99.9 against a 100 target.
        """
        lines, _target, gap = format_strict_target_progress(
            {"target": 100.0, "current": 99.96, "gap": 0.04, "state": "on"}
        )
        line = lines[0][0]
        assert "on target" not in line
        assert "below target" in line
        assert gap == 0.1


from amussis.app.commands.autofix.preview import (  # noqa: E402
    _print_fix_file_sample,
    show_fix_dry_run_samples,
)


class TestShowFixDryRunSamples:
    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview._print_fix_file_sample")
    def test_calls_print_for_each_sampled_result(self, mock_print_sample, _mock_colorize, capsys):
        results = [
            {"file": f"f{i}.py", "removed": [f"name{i}"]}
            for i in range(3)
        ]
        entries = []
        show_fix_dry_run_samples(entries, results)
        assert mock_print_sample.call_count == 3

    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview._print_fix_file_sample")
    def test_caps_at_5_samples(self, mock_print_sample, _mock_colorize, capsys):
        results = [
            {"file": f"f{i}.py", "removed": [f"name{i}"]}
            for i in range(10)
        ]
        show_fix_dry_run_samples([], results)
        assert mock_print_sample.call_count == 5

    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview._print_fix_file_sample")
    def test_skip_note_when_entries_exceed_removed(self, mock_print_sample, _mock_colorize, capsys):
        entries = [{"file": "a.py", "name": "x"}, {"file": "b.py", "name": "y"}]
        results = [{"file": "a.py", "removed": ["x"]}]
        show_fix_dry_run_samples(entries, results)
        out = capsys.readouterr().out
        assert "1 of 2 entries were skipped" in out


class TestPrintFixFileSample:
    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview.rel", side_effect=lambda p: p)
    def test_shows_context_lines(self, _mock_rel, _mock_colorize, capsys, tmp_path):
        test_file = tmp_path / "test.py"
        test_file.write_text("line1\nline2\nline3\nline4\nline5\n")
        filepath = str(test_file)
        result = {"file": filepath, "removed": ["var_a"]}
        entries = [{"file": filepath, "name": "var_a", "line": 3}]
        _print_fix_file_sample(result, entries)
        out = capsys.readouterr().out
        assert "var_a" in out
        assert "line 3" in out

    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview.rel", side_effect=lambda p: p)
    def test_handles_missing_file(self, _mock_rel, _mock_colorize, capsys):
        result = {"file": "/nonexistent/path.py", "removed": ["x"]}
        entries = [{"file": "/nonexistent/path.py", "name": "x", "line": 1}]
        _print_fix_file_sample(result, entries)
        assert capsys.readouterr().out == ""

    @patch("amussis.app.commands.autofix.preview.colorize", side_effect=lambda t, _c: t)
    @patch("amussis.app.commands.autofix.preview.rel", side_effect=lambda p: p)
    def test_caps_at_2_entries_per_file(self, _mock_rel, _mock_colorize, capsys, tmp_path):
        test_file = tmp_path / "test.py"
        test_file.write_text("a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n")
        filepath = str(test_file)
        result = {"file": filepath, "removed": ["v1", "v2", "v3"]}
        entries = [
            {"file": filepath, "name": "v1", "line": 2},
            {"file": filepath, "name": "v2", "line": 5},
            {"file": filepath, "name": "v3", "line": 8},
        ]
        _print_fix_file_sample(result, entries)
        out = capsys.readouterr().out
        assert "v1" in out
        assert "v2" in out
        assert "v3" not in out


from amussis.app.commands import viz as viz_cmd  # noqa: E402
from amussis.app.commands.viz import cmd_tree, cmd_viz  # noqa: E402


class TestVizCmd:
    @patch("amussis.app.commands.viz._cmd_viz")
    def test_cmd_viz_delegates(self, mock_inner):
        args = argparse.Namespace()
        cmd_viz(args)
        mock_inner.assert_called_once_with(args)

    @patch("amussis.app.commands.viz._cmd_tree")
    def test_cmd_tree_delegates(self, mock_inner):
        args = argparse.Namespace()
        cmd_tree(args)
        mock_inner.assert_called_once_with(args)

    def test_module_all(self):
        assert set(viz_cmd.__all__) == {"cmd_tree", "cmd_viz"}


from amussis.app.commands.review.cmd import cmd_review  # noqa: E402


class TestCmdReviewEntrypoint:
    @patch("amussis.app.commands.review.cmd.do_prepare")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_prepare_path(self, mock_runtime, mock_resolve_lang, mock_do_prepare):
        """When no import_file and no run_batches, falls through to do_prepare."""
        rt = MagicMock()
        rt.state = {"issues": {}, "last_scan": "2024-01-01T00:00:00"}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file=None,
            validate_import_file=None,
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        cmd_review(args)

        mock_do_prepare.assert_called_once()

    @patch("amussis.app.commands.review.cmd.do_import")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_import_path(self, mock_runtime, mock_resolve_lang, mock_do_import):
        """When import_file is set, calls do_import."""
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file="/tmp/review.json",
            validate_import_file=None,
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        cmd_review(args)

        mock_do_import.assert_called_once()

    @patch("amussis.app.commands.review.cmd.do_validate_import")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_validate_import_path(
        self, mock_runtime, mock_resolve_lang, mock_do_validate_import
    ):
        """When validate_import_file is set, calls do_validate_import."""
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file=None,
            validate_import_file="/tmp/review.json",
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        cmd_review(args)

        mock_do_validate_import.assert_called_once()

    @patch("amussis.app.commands.review.cmd.do_run_batches")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_run_batches_path(self, mock_runtime, mock_resolve_lang, mock_do_run_batches):
        """When run_batches is set, calls do_run_batches."""
        rt = MagicMock()
        rt.state = {"issues": {}, "last_scan": "2024-01-01T00:00:00"}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=True,
            import_file=None,
            validate_import_file=None,
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        cmd_review(args)

        mock_do_run_batches.assert_called_once()

    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_run_batches_rejects_conflicting_import_modes(
        self, mock_runtime, mock_resolve_lang
    ):
        """--run-batches cannot be mixed with import/validation flags."""
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=True,
            import_file="/tmp/review.json",
            validate_import_file=None,
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        with pytest.raises(CommandError) as exc_info:
            cmd_review(args)
        assert exc_info.value.exit_code == 2

    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_import_and_validate_reject_together(self, mock_runtime, mock_resolve_lang):
        """--import and --validate-import are mutually exclusive."""
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file="/tmp/review.json",
            validate_import_file="/tmp/review.json",
            external_start=False,
            external_submit=False,
            session_id=None,
        )

        with pytest.raises(CommandError) as exc_info:
            cmd_review(args)
        assert exc_info.value.exit_code == 2

    @patch("amussis.app.commands.review.cmd.do_external_start")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_external_start_path(self, mock_runtime, mock_resolve_lang, mock_external_start):
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file=None,
            validate_import_file=None,
            external_start=True,
            external_submit=False,
            session_id=None,
        )

        cmd_review(args)

        mock_external_start.assert_called_once()

    @patch("amussis.app.commands.review.cmd.do_external_submit")
    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_external_submit_path(self, mock_runtime, mock_resolve_lang, mock_external_submit):
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file="/tmp/review.json",
            validate_import_file=None,
            external_start=False,
            external_submit=True,
            session_id="ext_20260223_000000_deadbeef",
            allow_partial=False,
            scan_after_import=False,
            dry_run=False,
        )

        cmd_review(args)

        mock_external_submit.assert_called_once()

    @patch("amussis.app.commands.review.cmd.resolve_lang")
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_external_submit_requires_import_and_session(
        self, mock_runtime, mock_resolve_lang
    ):
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        mock_resolve_lang.return_value = MagicMock(name="python")
        args = argparse.Namespace(
            run_batches=False,
            import_file=None,
            validate_import_file=None,
            external_start=False,
            external_submit=True,
            session_id=None,
        )

        with pytest.raises(CommandError) as exc_info:
            cmd_review(args)
        assert exc_info.value.exit_code == 2

    @patch("amussis.app.commands.review.cmd.resolve_lang", return_value=None)
    @patch("amussis.app.commands.review.cmd.command_runtime")
    def test_exits_when_no_lang(self, mock_runtime, mock_resolve_lang):
        """An undetectable language is bad input, not a failure.

        The caller fixes it by adding ``--lang``, which is the README's
        definition of exit ``2`` ("the invocation or its input was wrong").
        This pinned ``1`` until the exit-code taxonomy work reclassified it.
        """
        rt = MagicMock()
        rt.state = {"issues": {}}
        rt.state_path = "/tmp/state.json"
        rt.config = {}
        mock_runtime.return_value = rt
        args = argparse.Namespace()

        with pytest.raises(CommandError) as exc_info:
            cmd_review(args)
        assert exc_info.value.exit_code == EXIT_USAGE
        assert "--lang" in exc_info.value.message
