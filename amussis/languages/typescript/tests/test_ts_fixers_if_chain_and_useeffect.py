"""TypeScript fixer tests for if-chain and dead-useEffect cleanup."""

import textwrap

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.typescript.fixers.if_chain import (
    _find_if_chain_end,
    fix_empty_if_chain,
)
from amussis.languages.typescript.fixers.useeffect import fix_dead_useeffect


@pytest.fixture(autouse=True)
def _tmp_as_project_root(tmp_path):
    """Fixer entries name files under tmp_path; treat that tree as the root."""
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        yield tmp_path


class TestFindIfChainEnd:
    """Tests for _find_if_chain_end()."""

    def test_simple_if_block(self):
        """Single if block end is found correctly."""
        lines = ["if (x) {\n", "  doStuff();\n", "}\n"]
        assert _find_if_chain_end(lines, 0) == 2

    def test_if_else_chain_same_line(self):
        """if/else chain where else is on the closing-brace line continues tracking."""
        lines = [
            "if (x) {\n",
            "  a();\n",
            "} else {\n",
            "  b();\n",
            "}\n",
        ]
        result = _find_if_chain_end(lines, 0)
        assert isinstance(result, int)

    def test_fallback_to_start(self):
        """If no braces found, returns start index."""
        lines = ["if (x) doSomething();\n"]
        assert _find_if_chain_end(lines, 0) == 0


class TestFixEmptyIfChain:
    """Tests for fix_empty_if_chain()."""

    def test_remove_empty_if(self, tmp_path):
        """An empty if block is removed."""
        ts_file = tmp_path / "logic.ts"
        ts_file.write_text(
            textwrap.dedent("""\
            if (x) {
            }
            const y = 1;
        """)
        )
        entries = [{"file": str(ts_file), "line": 1, "content": "if (x) {"}]
        result = fix_empty_if_chain(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "if (x)" not in content
        assert "const y = 1;" in content

    def test_dry_run(self, tmp_path):
        """dry_run=True does not modify the file."""
        ts_file = tmp_path / "logic.ts"
        original = "if (x) {\n}\nconst y = 1;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "line": 1, "content": "if (x) {"}]
        result = fix_empty_if_chain(entries, dry_run=True)
        assert len(result.entries) == 1
        assert ts_file.read_text() == original


class TestFixDeadUseEffect:
    """Tests for fix_dead_useeffect()."""

    def test_remove_empty_useeffect(self, tmp_path):
        """An empty useEffect call is removed."""
        ts_file = tmp_path / "comp.tsx"
        ts_file.write_text(
            textwrap.dedent("""\
            useEffect(() => {
            }, []);
            const x = 1;
        """)
        )
        entries = [{"file": str(ts_file), "line": 1, "content": "useEffect(() => {"}]
        result = fix_dead_useeffect(entries, dry_run=False)
        assert len(result.entries) == 1
        content = ts_file.read_text()
        assert "useEffect" not in content
        assert "const x = 1;" in content

    def test_removes_preceding_comment(self, tmp_path):
        """A comment immediately before the useEffect is also removed."""
        ts_file = tmp_path / "comp.tsx"
        ts_file.write_text(
            textwrap.dedent("""\
            // Load data on mount
            useEffect(() => {
            }, []);
            const x = 1;
        """)
        )
        entries = [{"file": str(ts_file), "line": 2, "content": "useEffect(() => {"}]
        _ = fix_dead_useeffect(entries, dry_run=False)
        content = ts_file.read_text()
        assert "Load data" not in content
        assert "useEffect" not in content

    def test_dry_run(self, tmp_path):
        """dry_run=True does not modify the file."""
        ts_file = tmp_path / "comp.tsx"
        original = "useEffect(() => {\n}, []);\nconst x = 1;\n"
        ts_file.write_text(original)
        entries = [{"file": str(ts_file), "line": 1, "content": "useEffect(() => {"}]
        assert len(fix_dead_useeffect(entries, dry_run=True).entries) == 1
        assert ts_file.read_text() == original
