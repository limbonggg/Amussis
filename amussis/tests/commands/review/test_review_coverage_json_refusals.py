"""``review --coverage --format json`` refusals are exactly one document.

A machine consumer of the coverage inspection reads stdout as one JSON
document. A refusal must therefore never leave stdout empty (that is
indistinguishable from a crash before the payload) and must never append a
second envelope after one the command already wrote. The CLI funnel owns the
refusals raised before or outside the coverage handler; the scan gate writes
its own document in-command and marks the exception ``document_emitted`` so
the funnel stays out.

These cases drive ``python -m amussis ...`` as a real subprocess, so the
funnel, the exit code, and the stderr remedy are exercised the way an
operator sees them. Every fixture project is throwaway state under
``tmp_path``; no test scans the repository root.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[4]


def _fixture_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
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
    env["NO_COLOR"] = "1"
    return env


def _run_cli(
    tmp_path: Path, root: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


def _one_error_document(stdout: str) -> dict[str, object]:
    """Parse stdout as exactly one error envelope and nothing else."""
    document = json.loads(stdout)  # a second document raises "Extra data"
    assert isinstance(document, dict)
    assert stdout.lstrip().startswith("{")
    assert stdout.rstrip().endswith("}")
    assert list(document) == ["error"]
    error = document["error"]
    assert isinstance(error, dict)
    return error


def test_mode_conflict_answers_with_exactly_one_error_document(tmp_path: Path) -> None:
    """``--coverage --merge`` is refused after dispatch, before any payload."""
    root = _fixture_project(tmp_path)

    result = _run_cli(
        tmp_path, root, "review", "--coverage", "--merge", "--format", "json"
    )

    assert result.returncode == 2, result.stdout + result.stderr
    error = _one_error_document(result.stdout)
    assert error["code"] == "usage"
    assert error["exit_code"] == 2
    assert "--coverage" in error["message"]
    assert "--merge" in error["message"]
    assert "choose one review mode" in result.stderr
    assert result.stdout.count('"error"') == 1


def test_no_scan_answers_with_exactly_one_error_document(tmp_path: Path) -> None:
    """The in-command scan gate's document must not be joined by a second."""
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "review", "--coverage", "--format", "json")

    assert result.returncode == 3, result.stdout + result.stderr
    error = _one_error_document(result.stdout)
    assert error["code"] == "blocked"
    assert error["exit_code"] == 3
    assert error["message"] == "No scans yet. Run: amussis scan"
    assert "No scans yet. Run: amussis scan" in result.stderr
    assert result.stdout.count('"error"') == 1


def test_post_dispatch_failure_answers_with_exactly_one_error_document(
    tmp_path: Path,
) -> None:
    """A handler-time target refusal is still a parseable coverage document."""
    root = _fixture_project(tmp_path)
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    result = _run_cli(
        tmp_path,
        root,
        "review",
        "--coverage",
        "--format",
        "json",
        "--path",
        str(outside),
    )

    assert result.returncode == 2, result.stdout + result.stderr
    error = _one_error_document(result.stdout)
    assert error["code"] == "usage"
    assert error["exit_code"] == 2
    assert "outside the active project root" in error["message"]
    assert "Run from the target instead" in result.stderr
    assert result.stdout.count('"error"') == 1


def test_non_coverage_review_refusal_emits_error_document(tmp_path: Path) -> None:
    """A JSON caller refused for a non-coverage mode still gets one document.

    The old pin asserted empty stdout — the C3/C9 empty-stdout class:
    ``--format json`` outside ``--coverage`` now refuses with the standard
    error document exactly once, so the machine caller
    branches on ``error.exit_code`` instead of guessing at a crash.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(
        tmp_path,
        root,
        "review",
        "--import",
        str(tmp_path / "missing.json"),
        "--format",
        "json",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == 2
    assert result.stdout.count('"error"') == 1
    # ``--format json`` outside ``--coverage`` is refused up front
    # : the refusal names the only JSON mode instead of
    # reaching the import door's missing-file error.
    assert "--coverage" in result.stderr


def _reject_nonstandard_constant(value: str) -> object:
    raise AssertionError(f"non-standard JSON constant emitted: {value}")


def test_corrupt_persisted_state_still_emits_standard_finite_json(
    tmp_path: Path,
) -> None:
    """Contradictory coverage and corrupt usage are read through honest display.

    The state file is hand-edited the way an operator could edit it: the
    persisted expected count is smaller than the frozen evidence list, and the
    runner-usage numeric fields hold a bool and non-finite floats. Loading is
    allowed; the coverage document must neither claim >100% coverage nor leak
    ``NaN``/``Infinity`` (which Python writes by default but JSON forbids).
    """
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_count": 2,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    state["dimension_coverage"] = {
        "naming_quality": {
            "files_read": ["a.py", "b.py", "c.py"],
            "expected_evidence_files": ["a.py", "b.py", "c.py"],
            "files_expected": 1,
            "self_reported": True,
            "imported_at": "2026-01-01T00:00:00+00:00",
            "reviewed_scan_count": 2,
        }
    }
    state["runner_usage"] = {
        "bad batch": {
            "model": "m",
            "tokens_in": True,
            "tokens_out": float("nan"),
            "wall_seconds": float("inf"),
        }
    }
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    result = _run_cli(tmp_path, root, "review", "--coverage", "--format", "json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout, parse_constant=_reject_nonstandard_constant)
    entry = payload["dimensions"]["naming_quality"]
    assert entry["expected"] == 1
    assert entry["coverage_ratio"] == 1.0
    usage = payload["runner_usage"]["bad batch"]
    assert usage == {"model": "m"}
    assert "NaN" not in result.stdout
    assert "Infinity" not in result.stdout
    json.dumps(payload, allow_nan=False)
