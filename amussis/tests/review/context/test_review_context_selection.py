"""Tests for the subjective code review system (review.py, commands/review/cmd.py)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from amussis.intelligence.review import build_review_context


class TestBuildReviewContext:
    def test_empty_files(self, mock_lang, empty_state):
        mock_lang.file_finder = MagicMock(return_value=[])
        ctx = build_review_context(Path("/tmp"), mock_lang, empty_state)
        assert ctx.naming_vocabulary == {}
        assert ctx.codebase_stats == {}

    def test_naming_vocabulary_extraction(self, mock_lang, empty_state, tmp_path):
        (tmp_path / "foo.ts").write_text(
            "function getData() {}\ndef setName(): pass\nclass UserService {}"
        )
        (tmp_path / "bar.ts").write_text(
            "function getUser() {}\nasync function handleClick() {}"
        )
        mock_lang.file_finder = MagicMock(
            return_value=[str(tmp_path / "foo.ts"), str(tmp_path / "bar.ts")]
        )
        ctx = build_review_context(tmp_path, mock_lang, empty_state)
        assert ctx.naming_vocabulary["total_names"] == 5
        assert ctx.naming_vocabulary["prefixes"]["get"] == 2
        assert ctx.naming_vocabulary["prefixes"]["set"] == 1
        assert ctx.naming_vocabulary["prefixes"]["handle"] == 1

    def test_error_convention_detection(self, mock_lang, empty_state, tmp_path):
        (tmp_path / "foo.ts").write_text("try { x } catch(e) {}\nreturn null;")
        (tmp_path / "bar.ts").write_text("throw new Error('fail')")
        mock_lang.file_finder = MagicMock(
            return_value=[str(tmp_path / "foo.ts"), str(tmp_path / "bar.ts")]
        )
        ctx = build_review_context(tmp_path, mock_lang, empty_state)
        assert ctx.error_conventions.get("try_catch") == 1
        assert ctx.error_conventions.get("returns_null") == 1
        assert ctx.error_conventions.get("throws") == 1

    def test_existing_issues_in_context(
        self, mock_lang, state_with_issues, tmp_path
    ):
        (tmp_path / "foo.ts").write_text("x")
        mock_lang.file_finder = MagicMock(return_value=[str(tmp_path / "foo.ts")])
        with patch("amussis.intelligence.review.context.rel") as mock_rel:
            def _fake_rel(value: str) -> str:
                text = str(value).replace("\\", "/")
                if text == str(tmp_path / "foo.ts").replace("\\", "/"):
                    return "src/foo.ts"
                return text

            mock_rel.side_effect = _fake_rel
            ctx = build_review_context(tmp_path, mock_lang, state_with_issues)

        assert "src/foo.ts" in ctx.existing_issues

    def test_existing_issues_are_scoped_to_selected_files(
        self, mock_lang, state_with_issues, tmp_path
    ):
        (tmp_path / "foo.ts").write_text("x")
        mock_lang.file_finder = MagicMock(return_value=[str(tmp_path / "foo.ts")])
        with patch("amussis.intelligence.review.context.rel") as mock_rel:
            def _fake_rel(value: str) -> str:
                text = str(value).replace("\\", "/")
                if text == str(tmp_path / "foo.ts").replace("\\", "/"):
                    return "src/foo.ts"
                return text

            mock_rel.side_effect = _fake_rel
            ctx = build_review_context(tmp_path, mock_lang, state_with_issues)

        assert "src/foo.ts" in ctx.existing_issues
        assert "src/utils.ts" not in ctx.existing_issues

    def test_codebase_stats(self, mock_lang, empty_state, tmp_path):
        (tmp_path / "foo.ts").write_text("line1\nline2\nline3")
        (tmp_path / "bar.ts").write_text("line1\nline2")
        mock_lang.file_finder = MagicMock(
            return_value=[str(tmp_path / "foo.ts"), str(tmp_path / "bar.ts")]
        )
        ctx = build_review_context(tmp_path, mock_lang, empty_state)
        assert ctx.codebase_stats["total_files"] == 2
        assert ctx.codebase_stats["total_loc"] == 5
        assert ctx.codebase_stats["avg_file_loc"] == 2

    def test_module_patterns(self, mock_lang, empty_state, tmp_path):
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        for i in range(4):
            (hooks / f"hook{i}.ts").write_text(f"export function useHook{i}() {{}}")
        mock_lang.file_finder = MagicMock(
            return_value=[str(hooks / f"hook{i}.ts") for i in range(4)]
        )
        ctx = build_review_context(tmp_path, mock_lang, empty_state)
        assert "hooks/" in ctx.module_patterns

    def test_import_graph_summary(self, mock_lang, empty_state, tmp_path):
        (tmp_path / "foo.ts").write_text("x")
        mock_lang.file_finder = MagicMock(return_value=[str(tmp_path / "foo.ts")])
        mock_lang.dep_graph = {
            "src/foo.ts": {"importers": {"src/bar.ts", "src/baz.ts"}, "imports": set()},
        }
        ctx = build_review_context(tmp_path, mock_lang, empty_state)
        assert "src/foo.ts" in ctx.import_graph_summary["top_imported"]

    def test_zone_distribution(self, mock_lang_with_zones, empty_state, tmp_path):
        (tmp_path / "foo.ts").write_text("x")
        mock_lang_with_zones.file_finder = MagicMock(
            return_value=[str(tmp_path / "foo.ts")]
        )
        ctx = build_review_context(tmp_path, mock_lang_with_zones, empty_state)
        assert ctx.zone_distribution == {"production": 3, "test": 1}
