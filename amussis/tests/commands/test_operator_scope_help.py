"""`exclude`/`suppress` are operator-global levers, and --help must say so.

Both persist their pattern into the operator config, so they apply to every
project the user scans -- not just the one in the current directory. The
runtime output already says this; the parser help presented them as ordinary
project actions.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.tests._cli_harness import run_cli, write_tree


@pytest.mark.parametrize("command", ["suppress", "exclude"])
def test_help_states_operator_global_scope(tmp_path: Path, command: str) -> None:
    root = write_tree(tmp_path / "project", {"src/sample.py": "x = 1\n"})

    result = run_cli(tmp_path, root, command, "--help")

    assert result.returncode == 0, result.stdout + result.stderr
    help_text = (result.stdout + result.stderr).lower()
    assert "every project scanned by this user" in help_text


def test_suppress_help_quotes_glob_examples(tmp_path: Path) -> None:
    """Unquoted glob examples would be expanded by the shell before amussis
    sees them, defeating the exact-pattern lever the help teaches."""
    root = write_tree(tmp_path / "project", {"src/sample.py": "x = 1\n"})

    result = run_cli(tmp_path, root, "suppress", "--help")

    assert result.returncode == 0, result.stdout + result.stderr
    help_text = result.stdout + result.stderr
    assert '"src/vendor/*"' in help_text
    assert '"detector::*::unused-import"' in help_text
