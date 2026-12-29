"""Tests for regex-based Python code smell detectors."""

from amussis.languages.python.detectors.smells import detect_smells
from amussis.languages.python.tests._smell_helpers import (
    smell_ids as _smell_ids,
    write_smell_source as _write_smell_source,
)


class TestEvalExec:
    def test_eval_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            result = eval("1 + 2")
        """,
        )
        entries, _ = detect_smells(path)
        assert "eval_exec" in _smell_ids(entries)

    def test_exec_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            exec("print('hello')")
        """,
        )
        entries, _ = detect_smells(path)
        assert "eval_exec" in _smell_ids(entries)

    def test_method_eval_not_flagged(self, tmp_path):
        """obj.eval() should not be flagged (lookbehind prevents it)."""
        path = _write_smell_source(
            tmp_path,
            """\
            model.eval()
        """,
        )
        entries, _ = detect_smells(path)
        assert "eval_exec" not in _smell_ids(entries)


class TestTodoFixme:
    def test_todo_not_duplicated_in_smells(self, tmp_path):
        """TODO/FIXME/HACK/XXX comments are owned by the canonical satd detector."""
        path = _write_smell_source(
            tmp_path,
            """\
            # TODO: fix this later
            # FIXME: broken
            x = 1
        """,
        )
        entries, _ = detect_smells(path)
        assert "todo_fixme" not in _smell_ids(entries)


class TestHardcodedUrl:
    def test_hardcoded_url_detected(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            url = fetch("https://api.example.com/data")
        """,
        )
        entries, _ = detect_smells(path)
        assert "hardcoded_url" in _smell_ids(entries)

    def test_constant_url_suppressed(self, tmp_path):
        """UPPER_CASE = 'http://...' is suppressed."""
        path = _write_smell_source(
            tmp_path,
            """\
            BASE_URL = "https://api.example.com"
        """,
        )
        entries, _ = detect_smells(path)
        assert "hardcoded_url" not in _smell_ids(entries)


class TestMagicNumber:
    def test_magic_number(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            if count >= 10000:
                pass
        """,
        )
        entries, _ = detect_smells(path)
        assert "magic_number" in _smell_ids(entries)


class TestRegexBacktrack:
    def test_nested_quantifiers(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import re
            pat = re.compile(r"(a+)+b")
        """,
        )
        entries, _ = detect_smells(path)
        assert "regex_backtrack" in _smell_ids(entries)

    def test_safe_regex_ok(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import re
            pat = re.compile(r"[a-z]+\\d+")
        """,
        )
        entries, _ = detect_smells(path)
        assert "regex_backtrack" not in _smell_ids(entries)


class TestNaiveCommentStrip:
    def test_re_sub_comment_strip(self, tmp_path):
        path = _write_smell_source(
            tmp_path,
            """\
            import re
            cleaned = re.sub(r"//[^\\n]*", "", text)
        """,
        )
        entries, _ = detect_smells(path)
        assert "naive_comment_strip" in _smell_ids(entries)
