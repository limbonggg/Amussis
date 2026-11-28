"""F0 (wave 78): persisted issue paths cannot read code outside the project.

A state entry's ``file`` is untrusted. ``show --code`` and the ``next`` code
preview render it through ``read_contained_code_snippet``, which resolves the
path and refuses anything outside the active project root -- including ``..``
escapes, absolute host paths, and in-project symlinks whose target escapes.

The generic ``read_code_snippet`` absolute-path contract is pinned unchanged:
containment lives at the issue-rendering boundary, not in the generic helper.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.app.commands.next.render import _normalize_issue_detail
from amussis.base import text_utils as text_utils_mod
from amussis.base.discovery.paths import (
    read_code_snippet,
    read_contained_code_snippet,
)
from amussis.engine._state.schema import empty_state

#: Repository root, prepended to ``PYTHONPATH`` so the child CLI imports this
#: checkout rather than any installed ``amussis``.
REPO_ROOT = Path(__file__).resolve().parents[3]

SECRET_MARKER = "SECRET_HOST_FILE"
IN_PROJECT_MARKER = "IN_PROJECT_RENDERED"


@pytest.fixture()
def project(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A project root, a hostile file beside it, and an in-project source file."""
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    (root / "src").mkdir(parents=True)
    outside.mkdir()
    secret = outside / "secret.py"
    secret.write_text(
        f'def secret():\n    return "{SECRET_MARKER}"\n', encoding="utf-8"
    )
    inside = root / "src" / "sample.py"
    inside.write_text(
        f'def answer():\n    return "{IN_PROJECT_MARKER}"\n', encoding="utf-8"
    )
    return root, secret, inside


def _link_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError):
        pytest.skip("filesystem does not support symlinks")


# ---------------------------------------------------------------------------
# The contained helper: escapes refused, in-project reads unchanged
# ---------------------------------------------------------------------------


def test_relative_escape_is_refused(project) -> None:
    root, secret, _ = project
    assert (
        read_contained_code_snippet(
            f"../outside/{secret.name}", 2, project_root=root
        )
        is None
    )


def test_absolute_path_outside_project_is_refused(project) -> None:
    root, secret, _ = project
    assert read_contained_code_snippet(str(secret), 2, project_root=root) is None


def test_sibling_path_sharing_the_root_prefix_is_refused(tmp_path, project) -> None:
    """A string-prefix containment check would pass this sibling; we must not."""
    root, _, _ = project
    sibling = tmp_path / "project-evil"
    sibling.mkdir()
    sibling_secret = sibling / "secret.py"
    sibling_secret.write_text(
        f'def secret():\n    return "{SECRET_MARKER}"\n', encoding="utf-8"
    )
    assert (
        read_contained_code_snippet(str(sibling_secret), 2, project_root=root)
        is None
    )


def test_in_project_relative_path_still_renders(project) -> None:
    root, _, _ = project
    snippet = read_contained_code_snippet("src/sample.py", 2, project_root=root)
    assert snippet is not None
    assert IN_PROJECT_MARKER in snippet


def test_in_project_absolute_path_still_renders(project) -> None:
    root, _, inside = project
    snippet = read_contained_code_snippet(str(inside), 2, project_root=root)
    assert snippet is not None
    assert IN_PROJECT_MARKER in snippet


def test_in_project_symlink_that_resolves_outside_is_refused(project) -> None:
    root, secret, _ = project
    link = root / "linked_secret.py"
    _link_or_skip(link, secret)
    assert read_contained_code_snippet("linked_secret.py", 2, project_root=root) is None


def test_in_project_symlink_that_resolves_inside_still_renders(project) -> None:
    root, _, inside = project
    link = root / "linked_sample.py"
    _link_or_skip(link, inside)
    snippet = read_contained_code_snippet("linked_sample.py", 2, project_root=root)
    assert snippet is not None
    assert IN_PROJECT_MARKER in snippet


def test_non_file_inputs_are_refused(project) -> None:
    root, _, _ = project
    assert read_contained_code_snippet(".", 1, project_root=root) is None
    assert read_contained_code_snippet(42, 1, project_root=root) is None
    assert read_contained_code_snippet("bad\x00name.py", 1, project_root=root) is None


@pytest.mark.parametrize("line", ["2", 2.0, True, False, None])
def test_non_integer_line_values_are_refused(project, line) -> None:
    """A persisted ``detail.line`` is untrusted; it must not reach ``line < 1``."""
    root, _, _ = project
    assert (
        read_contained_code_snippet("src/sample.py", line, project_root=root)
        is None
    )


def test_generic_absolute_path_contract_is_unchanged(project) -> None:
    """Containment is at the issue boundary; the generic helper stays as-is."""
    root, secret, _ = project
    snippet = text_utils_mod.read_code_snippet(
        str(secret), 2, project_root=root
    )
    assert snippet is not None
    assert SECRET_MARKER in snippet
    # ``discovery.paths`` re-exports the same generic contract.
    assert read_code_snippet(str(secret), 2, project_root=root) == snippet


# ---------------------------------------------------------------------------
# Real CLI: one crafted state with both escapes and a valid file, per command
# ---------------------------------------------------------------------------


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


def _issue(file_path: str, summary: str) -> dict:
    return {
        "kind": "issue",
        "detector": "unused",
        "file": file_path,
        "tier": 2,
        "confidence": "high",
        "summary": summary,
        "detail": {"line": 2},
        "status": "open",
    }


def _run_cli(
    root: Path, tmp_path: Path, *args: str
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


def _write_issue_state(root: Path, items: dict[str, dict]) -> Path:
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["scan_path"] = "."
    state["work_items"] = items
    state_file = root / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return state_file


def _escaped_and_inside_issues(secret: Path) -> dict[str, dict]:
    relative_escape = f"../outside/{secret.name}"
    absolute_escape = str(secret)
    return {
        f"unused::{relative_escape}::escaped": _issue(
            relative_escape, "relative escape"
        ),
        f"unused::{absolute_escape}::escaped": _issue(
            absolute_escape, "absolute escape"
        ),
        "unused::src/sample.py::answer": _issue(
            "src/sample.py", "in-project issue"
        ),
    }


def test_show_code_cli_refuses_outside_paths_and_renders_inside(
    tmp_path: Path, project
) -> None:
    root, secret, _ = project
    relative_escape = f"../outside/{secret.name}"
    absolute_escape = str(secret)
    state_file = _write_issue_state(
        root, _escaped_and_inside_issues(secret)
    )

    result = _run_cli(
        root,
        tmp_path,
        "show",
        "unused",
        "--code",
        "--state",
        str(state_file),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    combined = result.stdout + result.stderr
    assert SECRET_MARKER not in combined
    # The escaped issues were in scope and rendered; only their code was denied.
    assert f"unused::{relative_escape}::escaped" in result.stdout
    assert f"unused::{absolute_escape}::escaped" in result.stdout
    # The in-project issue still shows its source line.
    assert IN_PROJECT_MARKER in result.stdout


def test_next_cli_refuses_outside_paths_and_renders_inside(
    tmp_path: Path, project
) -> None:
    """The queue renders every item's preview; only the in-project one has code."""
    root, secret, _ = project
    relative_escape = f"../outside/{secret.name}"
    absolute_escape = str(secret)
    state_file = _write_issue_state(
        root, _escaped_and_inside_issues(secret)
    )

    result = _run_cli(
        root,
        tmp_path,
        "next",
        "--count",
        "20",
        "--state",
        str(state_file),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    combined = result.stdout + result.stderr
    assert SECRET_MARKER not in combined
    # All three items were rendered: the escapes display their file/ID but the
    # only code block belongs to the in-project issue.
    assert f"unused::{relative_escape}::escaped" in result.stdout
    assert f"unused::{absolute_escape}::escaped" in result.stdout
    assert result.stdout.count("Code:") == 1
    assert IN_PROJECT_MARKER in result.stdout


def test_show_code_cli_survives_hostile_line_type(
    tmp_path: Path, project
) -> None:
    """A persisted string ``detail.line`` is refused, not raised on, by `show`."""
    root, _, _ = project
    issue = _issue("src/sample.py", "hostile line type")
    issue["detail"] = {"line": "2"}
    state_file = _write_issue_state(root, {"unused::src/sample.py::hostile": issue})

    result = _run_cli(
        root, tmp_path, "show", "unused", "--code", "--state", str(state_file)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "unused::src/sample.py::hostile" in result.stdout
    assert "Code:" not in result.stdout


@pytest.mark.parametrize("lines", [5, True, {"bad": 1}])
def test_show_code_cli_survives_hostile_lines_value(
    tmp_path: Path, project, lines: object
) -> None:
    """A non-list ``detail.lines`` must not reach ``islice`` or ``[0]``."""
    root, _, _ = project
    issue = _issue("src/sample.py", "hostile lines value")
    issue["detail"] = {"lines": lines}
    state_file = _write_issue_state(
        root, {"unused::src/sample.py::hostile-lines": issue}
    )

    result = _run_cli(
        root, tmp_path, "show", "unused", "--code", "--state", str(state_file)
    )

    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "unused::src/sample.py::hostile-lines" in result.stdout
    assert "Traceback" not in combined
    if lines == 5:
        assert "lines: 5" in result.stdout
    else:
        assert "lines:" not in result.stdout


@pytest.mark.parametrize("lines", [5, True, {"bad": 1}])
def test_next_cli_survives_hostile_lines_value(
    tmp_path: Path, project, lines: object
) -> None:
    """``next`` slices and indexes ``detail.lines``; a scalar or dict must not crash."""
    root, _, _ = project
    issue = _issue("src/sample.py", "hostile lines value")
    issue["detail"] = {"lines": lines}
    state_file = _write_issue_state(
        root, {"unused::src/sample.py::hostile-lines": issue}
    )

    result = _run_cli(
        root, tmp_path, "next", "--count", "20", "--state", str(state_file)
    )

    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "unused::src/sample.py::hostile-lines" in result.stdout
    assert "Traceback" not in combined
    if lines == 5:
        assert "  Lines: 5\n" in result.stdout
    else:
        assert "  Lines:" not in result.stdout


def test_next_cli_keeps_the_eight_line_cap(tmp_path: Path, project) -> None:
    """Valid persisted coordinates keep their canonical eight-line display."""
    root, _, _ = project
    issue = _issue("src/sample.py", "valid lines")
    issue["detail"] = {"lines": list(range(1, 10))}
    state_file = _write_issue_state(
        root, {"unused::src/sample.py::valid-lines": issue}
    )

    result = _run_cli(
        root, tmp_path, "next", "--count", "20", "--state", str(state_file)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "  Lines: 1, 2, 3, 4, 5, 6, 7, 8\n" in result.stdout
    assert "  Lines: 1, 2, 3, 4, 5, 6, 7, 8, 9" not in result.stdout


def test_normalize_issue_detail_copies_before_normalizing_lines() -> None:
    """The renderer normalizes a copy: the persisted dict and list stay raw."""
    raw = {"lines": [9, True, "2", 2, 7], "suggestion": "keep"}
    snapshot = {"lines": [9, True, "2", 2, 7], "suggestion": "keep"}

    detail = _normalize_issue_detail(raw)

    assert detail is not raw
    assert detail["lines"] == [9, 2, 7]
    assert detail["lines"] is not raw["lines"]
    assert raw == snapshot

    scalar = {"lines": 5}
    assert _normalize_issue_detail(scalar)["lines"] == [5]
    assert scalar == {"lines": 5}
