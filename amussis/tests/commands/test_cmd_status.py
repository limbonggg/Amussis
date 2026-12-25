"""Tests for amussis.app.commands.status — display helpers."""

from amussis.app.commands.status.render import (
    show_dimension_table,
    show_focus_suggestion,
    show_structural_areas,
    show_subjective_followup,
)
from amussis.app.commands.status.render_io import show_ignore_summary
from amussis.app.commands.status.summary import (
    print_open_scope_breakdown,
    score_summary_lines,
)


class TestStatusModuleSanity:
    """Verify the module exports work with minimal inputs."""

    def test_show_dimension_table_with_empty_dims(self, capsys):
        """show_dimension_table with empty dim_scores prints header only."""
        show_dimension_table({}, {})
        out = capsys.readouterr().out
        assert "Dimension" in out
        assert "Tier" in out

    def test_show_focus_suggestion_empty_dims_no_crash(self, capsys):
        """show_focus_suggestion with no dims produces no output."""
        show_focus_suggestion({}, {})
        out = capsys.readouterr().out
        assert out == ""

    def test_show_structural_areas_empty_state(self, capsys):
        """show_structural_areas with no issues produces no output."""
        show_structural_areas({})
        assert capsys.readouterr().out == ""

    def test_show_ignore_summary_renders_patterns(self, capsys):
        """show_ignore_summary renders at least the ignore count."""
        show_ignore_summary(["smells::*"], {"recent_scans": 0})
        out = capsys.readouterr().out
        assert "Ignore list (1)" in out
        assert "smells::*" in out

    def test_score_summary_lines_with_scores(self):
        """score_summary_lines returns formatted text for valid scores."""
        lines = score_summary_lines(
            overall_score=85.0,
            objective_score=90.0,
            strict_score=80.0,
            verified_strict_score=75.0,
        )
        assert len(lines) == 3
        text, style = lines[0]
        assert "strict 80/100" in text
        assert "overall 85/100" in text
        assert "objective 90/100" in text
        assert "verified 75/100" in text
        assert style == "bold"
        assert "Score guide:" in lines[1][0]
        assert "north star" in lines[2][0]

    def test_score_summary_lines_unavailable(self):
        """score_summary_lines returns fallback when scores are None."""
        lines = score_summary_lines(
            overall_score=None,
            objective_score=None,
            strict_score=None,
            verified_strict_score=None,
        )
        assert len(lines) == 2
        assert "unavailable" in lines[0][0]

    def test_print_open_scope_breakdown_labels_scope_counts(self, capsys):
        print_open_scope_breakdown(
            {
                "scan_path": "src",
                "issues": {
                    "a": {"status": "open", "file": "src/a.py"},
                    "b": {"status": "open", "file": "scripts/b.py"},
                },
            }
        )
        out = capsys.readouterr().out
        assert "open (in-scope): 1" in out
        assert "open (out-of-scope carried): 1" in out
        assert "open (global): 2" in out


class TestShowStructuralAreas:
    """show_structural_areas groups T3/T4 debt by area."""

    def _make_issue(self, fid, *, file, tier, status="open"):
        return {
            "id": fid,
            "file": file,
            "tier": tier,
            "status": status,
            "detector": "test",
            "confidence": "medium",
            "summary": "test",
        }

    def test_no_output_when_fewer_than_5_structural(self, capsys):
        """Should produce no output when structural issues < 5."""
        state = {
            "issues": {
                "f1": self._make_issue("f1", file="src/a/foo.ts", tier=3),
                "f2": self._make_issue("f2", file="src/b/bar.ts", tier=4),
            }
        }
        show_structural_areas(state)
        assert capsys.readouterr().out == ""

    def test_no_output_when_single_area(self, capsys):
        """Needs at least 2 areas to be worth showing."""
        state = {
            "issues": {
                f"f{i}": self._make_issue(
                    f"f{i}", file=f"src/area/{chr(97 + i)}.ts", tier=3
                )
                for i in range(6)
            }
        }
        show_structural_areas(state)
        assert capsys.readouterr().out == ""

    def test_output_when_multiple_areas(self, capsys):
        """Shows structural debt when 5+ issues across 2+ areas."""
        issues = {}
        for i in range(3):
            fid = f"a{i}"
            issues[fid] = self._make_issue(
                fid, file=f"src/alpha/{chr(97 + i)}.ts", tier=3
            )
        for i in range(3):
            fid = f"b{i}"
            issues[fid] = self._make_issue(
                fid, file=f"src/beta/{chr(97 + i)}.ts", tier=4
            )
        state = {"issues": issues}
        show_structural_areas(state)
        out = capsys.readouterr().out
        assert "Structural Debt" in out

    def test_excludes_non_structural_tiers(self, capsys):
        """T1 and T2 issues should not be counted."""
        issues = {}
        for i in range(10):
            fid = f"f{i}"
            issues[fid] = self._make_issue(fid, file=f"src/a/{i}.ts", tier=1)
        state = {"issues": issues}
        show_structural_areas(state)
        assert capsys.readouterr().out == ""

    def test_includes_wontfix_status(self, capsys):
        """wontfix issues should be counted as structural debt."""
        issues = {}
        for i in range(3):
            fid = f"a{i}"
            issues[fid] = self._make_issue(
                fid, file=f"src/alpha/{chr(97 + i)}.ts", tier=3, status="wontfix"
            )
        for i in range(3):
            fid = f"b{i}"
            issues[fid] = self._make_issue(
                fid, file=f"src/beta/{chr(97 + i)}.ts", tier=4, status="open"
            )
        state = {"issues": issues}
        show_structural_areas(state)
        out = capsys.readouterr().out
        assert "Structural Debt" in out

    def test_skips_fileless_issues_instead_of_an_unknown_area(self, capsys):
        """Fileless work has no area to decompose, so the row is dropped.

        The panel used to bucket it under ``(unknown)`` and print a workflow
        targeting a directory that does not exist.  Only the real area remains,
        and one area is below the panel's two-area threshold.
        """
        issues = {
            "a0": self._make_issue("a0", file="", tier=3),
            "a1": self._make_issue("a1", file="", tier=3),
            "a2": self._make_issue("a2", file="", tier=3),
            "b0": self._make_issue("b0", file="src/beta/a.ts", tier=4),
            "b1": self._make_issue("b1", file="src/beta/b.ts", tier=4),
            "b2": self._make_issue("b2", file="src/beta/c.ts", tier=4),
        }
        state = {"issues": issues}
        show_structural_areas(state)
        assert capsys.readouterr().out == ""


class TestShowIgnoreSummary:
    def test_prints_last_scan_and_recent_suppression(self, capsys):
        show_ignore_summary(
            ["smells::*", "logs::*"],
            {
                "last_ignored": 12,
                "last_raw_issues": 40,
                "last_suppressed_pct": 30.0,
                "recent_scans": 3,
                "recent_ignored": 20,
                "recent_raw_issues": 100,
                "recent_suppressed_pct": 20.0,
            },
        )
        out = capsys.readouterr().out
        assert "Ignore list (2)" in out
        assert "12/40 issues hidden (30.0%)" in out
        assert "Recent (3 scans): 20/100 issues hidden (20.0%)" in out

    def test_prints_zero_hidden_when_no_last_raw(self, capsys):
        show_ignore_summary(
            ["smells::*"],
            {
                "last_ignored": 0,
                "last_raw_issues": 0,
                "recent_scans": 1,
                "recent_ignored": 0,
                "recent_raw_issues": 0,
                "recent_suppressed_pct": 0.0,
            },
        )
        out = capsys.readouterr().out
        assert "Ignore suppression (last scan): 0 issues hidden" in out


class TestStatusSubjectiveFollowup:
    def test_penalty_state_prints_warning_and_next_step(self, capsys):
        state = {
            "subjective_integrity": {
                "status": "penalized",
                "target_score": 95.0,
                "matched_count": 2,
                "matched_dimensions": ["naming_quality", "logic_clarity"],
                "reset_dimensions": ["naming_quality", "logic_clarity"],
            }
        }
        dim_scores = {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "tier": 4,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
            "Logic clarity": {
                "score": 0.0,
                "strict": 0.0,
                "tier": 4,
                "failing": 0,
                "detectors": {"subjective_assessment": {}},
            },
        }

        show_subjective_followup(state, dim_scores, target_strict_score=95.0)
        out = capsys.readouterr().out
        assert "were reset to 0.0 this scan" in out
        assert "Anti-gaming safeguard applied" in out
        assert (
            "review --prepare --force-review-rerun --dimensions"
            in out
        )

class TestScoreSummaryRounding:
    """The headline quartet is a persisted score, so it uses display rounding."""

    def test_imperfect_scores_do_not_read_as_perfect(self):
        lines = score_summary_lines(
            overall_score=99.96,
            objective_score=99.96,
            strict_score=99.96,
            verified_strict_score=99.96,
        )
        headline = lines[0][0]
        assert "100/100" not in headline
        assert "strict 99/100" in headline

    def test_an_actually_perfect_score_still_reads_perfect(self):
        lines = score_summary_lines(
            overall_score=100.0,
            objective_score=100.0,
            strict_score=100.0,
            verified_strict_score=100.0,
        )
        assert "strict 100/100" in lines[0][0]

    def test_reduced_confidence_suppresses_reached(self):
        lines = score_summary_lines(
            overall_score=90.0,
            objective_score=90.0,
            strict_score=90.0,
            verified_strict_score=90.0,
            target_strict=85.0,
            score_confidence_reduced=True,
        )
        strict_line = [text for text, _ in lines if "Strict " in text][0]
        assert strict_line == "  Strict 90.0 (target: 85.0)"
        assert "reached!" not in strict_line

    def test_open_blockers_suppress_reached(self):
        lines = score_summary_lines(
            overall_score=90.0,
            objective_score=90.0,
            strict_score=90.0,
            verified_strict_score=90.0,
            target_strict=85.0,
            blocking_open=1,
        )
        strict_entry = [entry for entry in lines if "Strict " in entry[0]][0]
        assert strict_entry == ("  Strict 90.0 (target: 85.0)", "dim")

    def test_full_confidence_keeps_reached(self):
        lines = score_summary_lines(
            overall_score=90.0,
            objective_score=90.0,
            strict_score=90.0,
            verified_strict_score=90.0,
            target_strict=85.0,
        )
        strict_line = [text for text, _ in lines if "Strict " in text][0]
        assert strict_line == "  Strict 90.0 — target 85.0 reached!"

    def test_the_strict_line_agrees_with_itself(self):
        """The gap comes from the displayed value, so the three numbers agree.

        A raw gap printed ``Strict 100.0 (target: 100.0)`` next to "run
        `amussis next`" -- a value that is both at the target and short of it.
        """
        lines = score_summary_lines(
            overall_score=99.96,
            objective_score=99.96,
            strict_score=99.96,
            verified_strict_score=99.96,
            target_strict=100.0,
        )
        strict_line = [text for text, _ in lines if "Strict " in text][0]
        assert "Strict 99.9 (target: 100.0)" in strict_line
        assert "100.0 (target" not in strict_line
