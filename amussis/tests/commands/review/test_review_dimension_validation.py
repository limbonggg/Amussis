"""End-to-end contract: the review doors accept exactly the scoreable dimensions.

The prepare door (``review --prepare --dimensions``) and the import door
(``review --import``) must both whitelist against the language's scored
dimension list — the same list the scorecard is built from — and refuse
anything else with exit 2. Before these tests existed, the doors agreed on
different sets: the prompt map carries rubrics for dimensions the language
does not score, so a prepared batch or an imported score for one of those
names was work the score never counted.

Every test drives ``python -m amussis ...`` as a real subprocess and
asserts the process return code, so the funnel (``UsageError`` -> exit 2) is
covered the way the operator sees it. The environment is pinned to a
throwaway fixture project, following ``test_exit_codes_end_to_end.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine._state.schema import empty_state
from amussis.intelligence.review.dimensions.data import scored_dimensions_for_lang

#: Repository root, prepended to ``PYTHONPATH`` so the child imports this
#: checkout rather than whatever ``amussis`` happens to be installed.
REPO_ROOT = Path(__file__).resolve().parents[4]

_ATTEST = (
    "I validated this review was completed without awareness of overall score "
    "and is unbiased."
)


def _fixture_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root


def _scanned_project(tmp_path: Path) -> Path:
    """A fixture project with a completed scan recorded in its state file.

    ``review --prepare`` refuses with exit 3 without a scan, which would
    mask the dimension refusal under test. The state file is language-scoped:
    ``state_path`` auto-detects Python and reads ``.amussis/state-python.json``.
    """
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    (state_dir / "state-python.json").write_text(json.dumps(state), encoding="utf-8")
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


def _refusal_valid_set(stderr: str) -> str:
    """The part of a dimension refusal that lists the acceptable names."""
    return stderr.split("Valid dimensions:", 1)[1]


def test_prepare_refuses_unknown_dimension(tmp_path: Path) -> None:
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".", "--dimensions", "custom_house_style",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert (
        "Invalid dimensions for language 'python': custom_house_style"
        in result.stderr
    )
    valid = _refusal_valid_set(result.stderr)
    assert "naming_quality" in valid
    # Neither name is a shipped dimension any more; the refusal must not
    # invent them in the valid set.
    assert "comment_quality" not in valid
    assert "authorization_coherence" not in valid
    # Non-vacuous: the valid-pair test proves a successful prepare creates
    # both artifacts in this same fixture factory.
    assert not (root / ".amussis" / "query.json").exists()
    assert not (root / ".amussis" / "review_packets").exists()


def test_prepare_refuses_a_name_without_a_shipped_dimension(tmp_path: Path) -> None:
    """A name no shipped dimension declares is refused like any unknown.

    ``comment_quality`` used to carry a rubric in the shared prompt data while
    no language scored it; the rubric is gone and the name is refused exactly
    as before — the door reads the dimension list, not the prompt map.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".", "--dimensions", "comment_quality",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert (
        "Invalid dimensions for language 'python': comment_quality" in result.stderr
    )
    valid = _refusal_valid_set(result.stderr)
    assert "comment_quality" not in valid
    # Non-vacuous: the valid-pair test proves a successful prepare creates
    # both artifacts in this same fixture factory.
    assert not (root / ".amussis" / "query.json").exists()
    assert not (root / ".amussis" / "review_packets").exists()


def test_prepare_refuses_mixed_valid_and_unknown_dimensions(tmp_path: Path) -> None:
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".",
        "--dimensions", "naming_quality,custom_house_style",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    invalid_section = result.stderr.split("Valid dimensions:", 1)[0]
    assert "custom_house_style" in invalid_section
    assert "naming_quality" not in invalid_section
    assert "naming_quality" in _refusal_valid_set(result.stderr)
    # Non-vacuous: the valid-pair test proves a successful prepare creates
    # both artifacts in this same fixture factory.
    assert not (root / ".amussis" / "query.json").exists()
    assert not (root / ".amussis" / "review_packets").exists()


def test_prepare_valid_dimensions_write_the_requested_packet(tmp_path: Path) -> None:
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".",
        "--dimensions", "naming_quality,logic_clarity",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    query = json.loads(
        (root / ".amussis" / "query.json").read_text(encoding="utf-8")
    )
    assert query["dimensions"] == ["naming_quality", "logic_clarity"]
    assert query["invalid_dimensions"] == {"requested": [], "default": []}
    assert sorted(query["dimension_prompts"]) == ["logic_clarity", "naming_quality"]
    batch_dims = [
        batch["dimensions"] for batch in query["investigation_batches"]
    ]
    assert batch_dims == [["naming_quality"], ["logic_clarity"]]


def test_prepare_accepts_noncanonical_spelling_of_scored_dimension(
    tmp_path: Path,
) -> None:
    """Spelling variants normalise onto the scored name instead of refusing.

    The old door compared spellings exactly, so ``Naming Quality`` was refused
    while ``naming_quality`` was accepted -- and the packet prompt lookup keys
    on the raw name, so accepting the raw variant would have missed the
    rubric. Both halves are fixed at their source: the flag is normalised at
    parse time and language data is enforced canonical at load, so the packet
    always carries the canonical name.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".",
        "--dimensions", "Naming Quality,naming-quality",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    query = json.loads(
        (root / ".amussis" / "query.json").read_text(encoding="utf-8")
    )
    # Both spellings normalise to the same canonical name and dedupe.
    assert query["dimensions"] == ["naming_quality"]
    assert query["invalid_dimensions"] == {"requested": [], "default": []}
    assert sorted(query["dimension_prompts"]) == ["naming_quality"]
    batch_dims = [batch["dimensions"] for batch in query["investigation_batches"]]
    assert batch_dims == [["naming_quality"]]


def test_prepare_refusal_names_the_canonical_form(tmp_path: Path) -> None:
    """An unknown dimension is refused under its canonical spelling.

    The refusal echoes the normalised name because that is what the operator
    must pass (and what the valid set lists); echoing the raw typing would
    point at a spelling no door accepts.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root,
        "review", "--prepare", "--path", ".",
        "--dimensions", "Custom-House Style",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert (
        "Invalid dimensions for language 'python': custom_house_style"
        in result.stderr
    )
    assert "Custom-House Style" not in result.stderr
    assert not (root / ".amussis" / "query.json").exists()


def test_import_refuses_unscoreable_assessment_dimension(tmp_path: Path) -> None:
    """A score for a dimension the language does not score never reaches the store."""
    root = _scanned_project(tmp_path)
    (root / "issues.json").write_text(
        json.dumps({"assessments": {"comment_quality": 100}, "issues": []}),
        encoding="utf-8",
    )
    state_path = root / ".amussis" / "state-python.json"
    state_before = state_path.read_bytes()

    result = _run_cli(
        tmp_path, root,
        "review", "--import", "issues.json",
        "--manual-override", "--attest", _ATTEST,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "does not score: 'comment_quality'" in result.stderr
    valid = _refusal_valid_set(result.stderr)
    assert "comment_quality" not in valid
    assert "naming_quality" in valid
    assert "import payload validation failed" in result.stderr
    # The refusal happens in payload validation, before any state write.
    assert state_path.read_bytes() == state_before


def test_unknown_language_still_names_a_scoreable_dimension_set() -> None:
    """An unknown language resolves to the base set, so the door still refuses.

    The per-language override is optional, so ``load_dimensions_for_lang``
    resolves any language name to the shared base dimensions. A name the
    base set does not contain is therefore refused even when the language
    itself cannot be routed; only a blank name yields an empty set.
    """
    base = scored_dimensions_for_lang("no_such_language")
    assert "naming_quality" in base
    assert "comment_quality" not in base
    assert "authorization_coherence" not in base
    assert scored_dimensions_for_lang("") == []
