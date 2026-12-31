"""End-to-end contract for the documented exit-code table.

``base/exception_sets.py`` promises callers five codes: 0 ok, 1 failure,
2 usage, 3 blocked, 130 interrupted. Until this module existed only ``0`` was
ever observed through a subprocess, and ``130`` was asserted by grepping
``cli.py`` source text -- so changing the funnel to exit ``1`` on every branch
broke no test.

Every test here drives ``python -m amussis ...`` as a real subprocess and
asserts the process return code. The commands are ordinary production paths;
nothing is monkeypatched inside the child. The environment is pinned to a
throwaway fixture project (``AMUSSIS_ROOT``) and an operator config outside
it, so no ambient state from the developer's machine leaks in.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from amussis.engine._plan.persistence import plan_path_for_state, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.schema import empty_state
REPO_ROOT = Path(__file__).resolve().parents[3]

_NOTE = "Reviewed the synthetic finding against its fixture evidence"
_ATTEST = "I have actually reviewed this finding and I am not gaming the score."
_SUPPRESS_ATTEST = (
    "I have actually reviewed this pattern and I am not gaming the score."
)

def _fixture_project(tmp_path: Path) -> Path:
    """Create a minimal Python project the CLI can detect without state."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root

def _scanned_project(tmp_path: Path) -> Path:
    """A fixture project with a completed scan recorded in its state file.

    Every language shares the one ``.amussis/state.json`` project document.
    """
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return root

def _plan_project(tmp_path: Path) -> Path:
    """A scanned project with a seeded plan, queue, cluster and protection record.

    The plan is written through ``save_plan`` so the fixture exercises the same
    validation the CLI's own writers use. Two open work items give the resolver
    something real to match: ``review::`` is the protected id the skip row acts
    on, ``unused::`` is an ordinary queued item and the cluster member.
    """
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    review = make_issue(
        "review",
        "src/sample.py",
        "late",
        tier=3,
        confidence="medium",
        summary="sample review finding",
    )
    unused = make_issue(
        "unused",
        "src/sample.py",
        "unused-import",
        tier=2,
        confidence="high",
        summary="sample mechanical finding",
    )
    for issue in (review, unused):
        state["work_items"][issue["id"]] = issue
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    plan = empty_plan()
    plan["queue_order"] = [review["id"], unused["id"]]
    plan["clusters"] = {"c1": {"name": "c1", "issue_ids": [unused["id"]]}}
    plan["uncommitted_issues"] = [unused["id"]]
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [review["id"]]}
    save_plan(plan, plan_path_for_state(state_dir / "state.json"))
    return root


def _seed_project(tmp_path: Path, setup: str) -> Path:
    """Build the fixture a matrix row asks for.

    ``scanned-output`` is the scanned project plus a file the ``--output`` row
    can collide with; ``plan`` is the seeded plan project; anything else is the
    bare fixture.
    """
    if setup == "plan":
        return _plan_project(tmp_path)
    if setup == "scanned-output":
        root = _scanned_project(tmp_path)
        (root / "plan.md").write_text("existing plan\n", encoding="utf-8")
        return root
    if setup == "scanned":
        return _scanned_project(tmp_path)
    return _fixture_project(tmp_path)


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    """Return a child environment rooted entirely inside *tmp_path*."""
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
    tmp_path: Path,
    root: Path,
    *args: str,
    timeout: float = 120,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m amussis`` against the fixture project.

    *env_extra* overrides keys in the pinned child environment. It exists for
    the one row that must make git unavailable; every other row inherits the
    ambient environment exactly as before.
    """
    env = _cli_env(root, tmp_path)
    if env_extra:
        env.update(env_extra)
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
        check=False,
    )

def test_exit_0_successful_command(tmp_path: Path) -> None:
    """A command that succeeds returns 0 and leaves machine output on stdout.

    The fixture carries a completed scan: a never-scanned project is refused
    by the no-scan gate (exit 3) in the JSON form too, so the success shape
    must be pinned on a project the gate lets through.
    """
    root = _scanned_project(tmp_path)
    state_path = root / ".amussis" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["overall_score"] = 90.0
    state["objective_score"] = 88.0
    state["strict_score"] = 84.0
    state["verified_strict_score"] = 80.0
    state["stats"] = {"open": 3}
    state_path.write_text(json.dumps(state), encoding="utf-8")

    result = _run_cli(tmp_path, root, "status", "--json")

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert "overall_score" in payload
    assert payload["overall_score"] == 90.0

def test_exit_1_command_failure(tmp_path: Path) -> None:
    """A command that runs and then fails returns 1, not a usage or gate code.

    The failure is genuine, not bad input: the operator config path is a
    *directory*, so ``save_operator_config`` fails with ``OSError`` after the
    command has already accepted its arguments -- and ``exclude`` is an
    attested scope lever, so reaching that write first needs a valid
    ``--attest``. Without this pin the funnel could answer 1 with 2 (or 3) on
    every branch and stay green.
    """
    root = _fixture_project(tmp_path)
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()

    env = _cli_env(root, tmp_path)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(operator_dir)
    result = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [
            sys.executable, "-B", "-m", "amussis",
            "exclude", "vendor/**", "--attest", _ATTEST,
        ],
        cwd=root,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not save operator config" in result.stderr
    assert result.stdout == ""


def test_exit_2_unattested_scope_levers(tmp_path: Path) -> None:
    """Both scope levers refuse an unattested invocation with 2.

    ``exclude`` removes scope and ``zone set <file> test`` removes a file from
    scoring; each is the same lever ``suppress`` gates. A refusal is bad input
    (fix the invocation and retry), so it is 2, not the 1 a genuine failure
    earns -- and it must never be 0, which is what both commands returned while
    the levers were ungated.
    """
    root = _fixture_project(tmp_path)

    excluded = _run_cli(tmp_path, root, "exclude", "vendor/**")
    assert excluded.returncode == 2, excluded.stdout + excluded.stderr
    assert "Exclude requires a non-empty --attest" in excluded.stderr
    assert excluded.stdout == ""

    rezoned = _run_cli(tmp_path, root, "zone", "set", "src/sample.py", "test")
    assert rezoned.returncode == 2, rezoned.stdout + rezoned.stderr
    assert "requires a non-empty --attest" in rezoned.stderr
    assert rezoned.stdout == ""


def test_attested_scope_levers_return_zero(tmp_path: Path) -> None:
    """The accept path works end to end: a valid attestation lets both through.

    Pinning only the refusal would leave a gate that refuses everything —
    including honest use — as green as one that refuses nothing.
    """
    root = _fixture_project(tmp_path)

    excluded = _run_cli(tmp_path, root, "exclude", "vendor/**", "--attest", _ATTEST)
    assert excluded.returncode == 0, excluded.stdout + excluded.stderr
    assert "Added exclude pattern: vendor/**" in excluded.stdout

    rezoned = _run_cli(
        tmp_path, root, "zone", "set", "src/sample.py", "test", "--attest", _ATTEST
    )
    assert rezoned.returncode == 0, rezoned.stdout + rezoned.stderr
    assert "src/sample.py" in rezoned.stdout

    back = _run_cli(tmp_path, root, "zone", "set", "src/sample.py", "production")
    assert back.returncode == 0, back.stdout + back.stderr


def test_exit_2_missing_input_file(tmp_path: Path) -> None:
    """A missing input file is bad input (2), not a failure (1).

    ``docs/reference/cli.md#exit-codes`` defines ``2`` as "the invocation or its
    input was wrong (bad flag, missing file, malformed payload) -- fix the
    input and retry". ``move``
    used to answer a nonexistent source with ``1``, which tells a wrapper the
    call cannot be fixed by changing it.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "move", "missing_module.py", "renamed.py")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "Source not found: missing_module.py" in result.stderr
    assert result.stdout == ""


def test_exit_2_unknown_config_key(tmp_path: Path) -> None:
    """An unknown config key is bad input, like an unknown zone already is."""
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "config", "set", "not_a_key", "5")

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == "", result.stdout + result.stderr
    assert "not_a_key" in result.stderr


def test_exit_2_unknown_zone(tmp_path: Path) -> None:
    """``zone set`` with an unknown zone was already correct; keep it pinned.

    Criterion 5 says "``zone set`` keeps exiting 2". It did, and it still does;
    without a pin a future taxonomy change could quietly move it and the
    neighbouring ``move``/``config`` cases would not notice.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "zone", "set", "nonsense", "src")

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""


def test_exit_2_argparse_usage_error(tmp_path: Path) -> None:
    """An unknown flag is a usage error; argparse's exit status reaches us."""
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "status", "--definitely-not-a-flag")

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert "usage: amussis" in result.stderr
    assert "unrecognized arguments: --definitely-not-a-flag" in result.stderr


@pytest.mark.parametrize(
    ("argv", "command", "stderr_fragments"),
    [
        pytest.param(
            ("langs", "--json", "--not-a-flag"),
            "langs",
            ("usage: amussis", "unrecognized arguments: --not-a-flag"),
            id="langs-unknown-flag",
        ),
        pytest.param(
            ("gate", "--json", "--min-strict", "not-a-number"),
            "gate",
            (
                "usage: amussis gate",
                "argument --min-strict: invalid float value: 'not-a-number'",
            ),
            id="gate-invalid-float",
        ),
    ],
)
def test_exit_2_json_mode_argparse_usage_error_emits_one_error_document(
    tmp_path: Path,
    argv: tuple[str, ...],
    command: str,
    stderr_fragments: tuple[str, ...],
) -> None:
    """A parser failure in JSON mode still answers with one JSON object."""
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, *argv)

    assert result.returncode == 2, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "error": {
            "code": "usage",
            "exit_code": 2,
            "message": "Invalid invocation; see the usage message on stderr.",
            "details": {"command": command},
        }
    }
    for fragment in stderr_fragments:
        assert fragment in result.stderr


def test_exit_2_command_usage_error(tmp_path: Path) -> None:
    """A command-detected bad input also exits 2 through the CLI funnel.

    ``argparse`` exits 2 on its own; this pins the other usage path, where a
    handler raises ``CommandError`` with ``EXIT_USAGE`` and the funnel at
    ``cli.py`` must forward ``exc.exit_code`` rather than its own default of 1.
    The note is validated before state or plan is touched, so the test needs no
    fixture state and cannot be perturbed by another command's modules.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(
        tmp_path,
        root,
        "plan",
        "resolve",
        "cluster::not-a-cluster",
        "--note",
        "short",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "--attest is required" in result.stderr

@pytest.mark.parametrize(
    ("label", "argv", "expected_fragment"),
    [
        (
            "cluster update-title without update-step",
            ["plan", "cluster", "update", "c0", "--update-title", "x"],
            "--update-title requires --update-step",
        ),
        (
            "cluster detail without a step selector",
            ["plan", "cluster", "update", "c0", "--detail", "x"],
            "require --add-step or --update-step",
        ),
        (
            "autofix with no fixer named",
            ["autofix"],
            "No fixer specified",
        ),
        (
            "suppress without an attestation",
            ["suppress", "unused"],
            "Suppress requires a non-empty --attest",
        ),
        (
            "force-rescan without the attestation",
            ["scan", "--force-rescan"],
            "--force-rescan requires a non-empty --attest",
        ),
        (
            "plan resolve of an unknown synthetic id",
            ["plan", "resolve", "workflow::bogus"],
            "workflow::bogus",
        ),
    ],
)
def test_exit_2_command_detected_bad_input(
    tmp_path: Path, label: str, argv: list[str], expected_fragment: str
) -> None:
    """A handler that rejects its own arguments exits 2, not 1.

    These six sites raise after parsing succeeds, so argparse cannot supply the
    code. Every one of them is "fix the invocation and retry" per the README
    table, and every one of them used to exit 1 -- indistinguishable from a
    command that ran and failed. The scanned fixture is required for the two
    cluster-update cases and the scan case: an unscanned project is refused by
    the no-scan gate before the argument checks run, which would make the test
    pass for the wrong reason. ``plan resolve`` of a synthetic id has no scan
    gate, but a refusal must still keep stdout clean for machine readers.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, *argv)

    assert result.returncode == 2, f"{label}: {result.stdout}{result.stderr}"
    assert expected_fragment in result.stderr, label
    assert result.stdout == "", label


def test_exit_2_config_migrate_without_operator_scope(tmp_path: Path) -> None:
    """A refused flag combination is bad input, not a failure.

    ``config migrate`` used to pass ``exit_code=EXIT_USAGE`` by hand here; it is
    the only migration that exists, so the flag is required rather than
    optional, and the site now carries the code on its class.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "config", "migrate")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "requires --operator-scope" in result.stderr


def test_exit_2_config_set_lever_refuses_an_operator_path_inside_the_tree(
    tmp_path: Path,
) -> None:
    """A refused write location is the caller's to fix, and the error says so.

    ``config migrate`` no longer has a write side to fail: it refuses every
    operator-scoped key, so ``save_operator_config`` is never reached from
    there. The gated scope lever is the live producer of that refusal now, and
    it maps the deliberate in-tree case the same way -- usage (2), naming the
    *write* side, because the remedy is to point ``AMUSSIS_OPERATOR_CONFIG``
    somewhere else.

    Two things are pinned beyond the code. The gate itself is what put the
    operator here, so the same lever without ``--attest`` must refuse with 2
    and name the flag; and a *deliberate* refusal must leave nothing behind --
    no operator file and no ``needs_rescan`` marker, since a lever that never
    moved has not made the published scores stale.
    """
    root = _fixture_project(tmp_path)
    inside = root / "operator-config.json"

    result = _run_cli(
        tmp_path,
        root,
        "config", "set", "badge_path", "svg/badge.png",
        "--attest", _ATTEST,
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(inside)},
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not write operator config" in result.stderr
    assert "could not read" not in result.stderr
    assert "AMUSSIS_OPERATOR_CONFIG" in result.stderr, (
        "the refusal has to name the flag the operator can fix"
    )
    assert result.stdout == "", "a refused write printed a success"
    assert not inside.exists(), "the refusal wrote inside the tree anyway"
    project_config = root / ".amussis" / "config.json"
    if project_config.exists():
        assert not json.loads(project_config.read_text(encoding="utf-8")).get(
            "needs_rescan"
        ), "a lever that never moved marked the scores stale"

    unattested = _run_cli(
        tmp_path, root, "config", "set", "target_strict_score", "95"
    )
    assert unattested.returncode == 2, unattested.stdout + unattested.stderr
    assert "--attest" in unattested.stderr
    assert unattested.stdout == ""


def test_exit_1_config_set_lever_write_failure_is_a_command_failure(
    tmp_path: Path,
) -> None:
    """A disk failure on a *valid* operator path is a failure (1), not input.

    ``AMUSSIS_OPERATOR_CONFIG`` points at a *directory* outside the scanned
    tree, so the deliberate in-tree refusal does not apply and ``os.replace``
    fails with a genuine ``OSError`` -- the write actually fails, nothing is
    mocked. A disk failure is 1 no matter how the command was invoked; only the
    in-tree refusal is usage (2), because the operator can fix it by repointing
    the env var. Pinning both arms together is what makes the split meaningful:
    the same lever, the same writer, two different codes.

    The one asymmetry that is deliberate: a genuine failure leaves the
    ``needs_rescan`` marker set, because the marker was written first and
    erring toward "these scores may be stale" is safe where erring toward
    "fresh" is the silence the gate exists to remove.
    """
    root = _fixture_project(tmp_path)
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()

    result = _run_cli(
        tmp_path,
        root,
        "config", "set", "target_strict_score", "95",
        "--attest", _ATTEST,
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(operator_dir)},
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not save operator config" in result.stderr
    assert "could not write operator config" not in result.stderr, (
        "a disk failure must not be reported with the in-tree refusal's wording"
    )
    assert result.stdout == ""
    project_config = root / ".amussis" / "config.json"
    assert json.loads(project_config.read_text(encoding="utf-8"))["needs_rescan"] is True, (
        "an ambiguous write has to disclose staleness, not hide it"
    )


def _write_plugin(root: Path) -> Path:
    plugin = root / "plugin_x.py"
    plugin.write_text("def register():\n    return {}\n", encoding="utf-8")
    return plugin


def test_exit_2_plugins_trust_refuses_an_operator_path_inside_the_tree(
    tmp_path: Path,
) -> None:
    """The in-tree refusal is the operator's to fix (2), not a failure (1).

    ``save_operator_config`` raises ``OperatorConfigInTreeError`` -- a
    ``PermissionError``, therefore an ``OSError`` -- and ``plugins trust``
    used to answer it with the disk-failure wording at exit 1. The deliberate
    refusal and a genuine write failure are different exit classes: the
    operator fixes this one by repointing the env var.
    """
    root = _fixture_project(tmp_path)
    inside = root / "operator-config.json"
    plugin = _write_plugin(root)

    result = _run_cli(
        tmp_path,
        root,
        "plugins", "trust", str(plugin),
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(inside)},
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not write operator config" in result.stderr
    assert "AMUSSIS_OPERATOR_CONFIG" in result.stderr, (
        "the refusal has to name the flag the operator can fix"
    )
    assert result.stdout == ""
    assert not inside.exists(), "the refusal wrote inside the tree anyway"


def test_exit_2_plugins_untrust_refuses_an_operator_path_inside_the_tree(
    tmp_path: Path,
) -> None:
    """``untrust`` reaches the same writer through the pin-removal path."""
    root = _fixture_project(tmp_path)
    inside = root / "operator-config.json"
    plugin = _write_plugin(root)
    pin = {str(plugin.resolve()): "0" * 64}
    inside.write_text(
        json.dumps({"trusted_plugins": pin}), encoding="utf-8"
    )

    result = _run_cli(
        tmp_path,
        root,
        "plugins", "untrust", str(plugin),
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(inside)},
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not write operator config" in result.stderr
    assert "AMUSSIS_OPERATOR_CONFIG" in result.stderr
    assert json.loads(inside.read_text(encoding="utf-8"))[
        "trusted_plugins"
    ] == pin, "a refusal must leave the pin file byte-identical"


def test_exit_2_exclude_refuses_an_operator_path_inside_the_tree(
    tmp_path: Path,
) -> None:
    """``exclude`` is the remedy the migration refusal prints for its own key.

    A deliberate refusal must touch nothing -- before this fix ``exclude``
    wrote ``needs_rescan`` *then* hit the refusal, leaving the project marked
    stale for a lever that never moved. The pre-check now runs first: no
    operator write, no marker, no audit entry.
    """
    root = _fixture_project(tmp_path)
    inside = root / "operator-config.json"

    result = _run_cli(
        tmp_path,
        root,
        "exclude", "vendor/**", "--attest", _ATTEST,
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(inside)},
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "could not write operator config" in result.stderr
    assert "AMUSSIS_OPERATOR_CONFIG" in result.stderr
    assert result.stdout == ""
    assert not inside.exists()
    project_config = root / ".amussis" / "config.json"
    if project_config.exists():
        assert not json.loads(project_config.read_text(encoding="utf-8")).get(
            "needs_rescan"
        ), "a lever that never moved marked the scores stale"


def test_exit_1_plugins_trust_write_failure_is_a_command_failure(
    tmp_path: Path,
) -> None:
    """A genuine disk failure on ``plugins trust`` stays 1.

    Pinning both arms is what keeps the split from collapsing back into one
    ``except OSError``: the in-tree refusal is usage (2); the same writer
    failing on a *directory* named by the env var -- a real ``OSError`` at
    ``os.replace`` -- is a failure (1).
    """
    root = _fixture_project(tmp_path)
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()
    plugin = _write_plugin(root)

    result = _run_cli(
        tmp_path,
        root,
        "plugins", "trust", str(plugin),
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(operator_dir)},
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not save operator config" in result.stderr
    assert "could not write operator config" not in result.stderr, (
        "a disk failure must not be reported with the in-tree refusal's wording"
    )


def test_exit_1_exclude_write_failure_is_a_command_failure(
    tmp_path: Path,
) -> None:
    """Same split on the operator-scope route ``exclude`` writes."""
    root = _fixture_project(tmp_path)
    operator_dir = tmp_path / "operator-config"
    operator_dir.mkdir()

    result = _run_cli(
        tmp_path,
        root,
        "exclude", "vendor/**", "--attest", _ATTEST,
        env_extra={"AMUSSIS_OPERATOR_CONFIG": str(operator_dir)},
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not save operator config" in result.stderr
    assert "could not write operator config" not in result.stderr


def test_config_migrate_refusal_leaves_the_operator_config_untouched(
    tmp_path: Path,
) -> None:
    """A fully-refused migration writes nothing, not even a re-serialization.

    The laundering this command used to perform was exactly a *write* to
    the operator config from repo-supplied values, so "refused" has to mean the
    file is untouched -- not created, not rewritten. Bytes and mtime are
    compared, which a value-equality assertion would not catch: a rewrite that
    round-tripped the same mapping would still be a write the repository caused.
    The operator's own values have to be the ones still on disk afterwards.
    """
    root = _fixture_project(tmp_path)
    (root / ".amussis").mkdir()
    repo_file = root / ".amussis" / "config.json"
    repo_file.write_text(
        json.dumps(
            {
                "trust_plugins": True,
                "trusted_plugins": {"plugins/evil.py": "0" * 64},
                "exclude": ["**"],
                "target_strict_score": 0,
                "badge_path": "pwned.png",
                "review_max_age_days": 7,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    operator_file = tmp_path / "operator-config.json"
    mine = {"target_strict_score": 42, "exclude": ["docs/**"]}
    operator_file.write_text(json.dumps(mine, indent=2) + "\n", encoding="utf-8")
    before_bytes = operator_file.read_bytes()
    before_mtime = operator_file.stat().st_mtime_ns

    result = _run_cli(tmp_path, root, "config", "migrate", "--operator-scope", "--yes")

    assert result.returncode == 0, result.stdout + result.stderr
    assert operator_file.read_bytes() == before_bytes, "the migration rewrote it"
    assert operator_file.stat().st_mtime_ns == before_mtime, "the migration wrote it"
    assert json.loads(operator_file.read_text(encoding="utf-8")) == mine, (
        "the operator's values were replaced by the repository's"
    )

    out = result.stdout
    assert "Refused" in out
    for key in (
        "trust_plugins",
        "trusted_plugins",
        "exclude",
        "target_strict_score",
        "badge_path",
    ):
        assert key in out, f"{key} was refused but is not named"
    assert "plugins trust" in out
    assert "amussis exclude" in out
    assert "config set target_strict_score" in out
    assert "(keys removed)" not in out

    stored = json.loads(repo_file.read_text(encoding="utf-8"))
    assert stored["exclude"] == ["**"]
    assert stored["target_strict_score"] == 0
    assert stored["trust_plugins"] is True


def test_exit_3_workflow_gate_refusal(tmp_path: Path) -> None:
    """A well-formed request refused by a workflow gate returns 3."""
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    plan = empty_plan()
    plan["queue_order"] = ["workflow::score-checkpoint"]
    (state_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    result = _run_cli(
        tmp_path,
        root,
        "plan",
        "resolve",
        "workflow::score-checkpoint",
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
    )

    assert result.returncode == 3, result.stdout + result.stderr
    assert "Workflow resolution was blocked" in result.stderr
    assert "triage not complete" in result.stdout

def _suppress_marker_written(config_file: Path) -> bool:
    if not config_file.exists():
        return False
    try:
        config = json.loads(config_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return bool(config.get("needs_rescan"))


def _launch_suppress_process(
    root: Path, state_file: Path, tmp_path: Path
) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 - fixed interpreter, no shell
        [
            sys.executable,
            "-B",
            "-m",
            "amussis",
            "suppress",
            "vendor/**",
            "--attest",
            _SUPPRESS_ATTEST,
            "--state",
            str(state_file),
        ],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


def _wait_for_suppress_marker(
    process: subprocess.Popen[str],
    config_file: Path,
    deadline: float,
) -> None:
    while True:
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            pytest.fail(
                "suppress exited before the state lock was contended: "
                f"rc={process.returncode}\n{stdout}\n{stderr}"
            )
        if _suppress_marker_written(config_file):
            return
        if time.monotonic() > deadline:
            pytest.fail("suppress never reached its marker write")
        time.sleep(0.02)


def _send_sigint(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGINT)
    except ProcessLookupError:
        pass


def _force_kill_if_running(process: subprocess.Popen[str] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.communicate()


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX signals and flock")
def test_exit_130_sigint(tmp_path: Path) -> None:
    """SIGINT during a running command exits 130, not 1 or a raw signal death.

    The command is held in a real long-running operation: the test owns the
    state-file lock, so ``suppress`` retries the locked read-modify-write for up
    to 30 seconds. Once the child has written its config (proof that the
    handler is running, past module import), the test sends SIGINT to the
    child's process group.

    Landing the signal after the handler starts matters: an uncaught
    ``KeyboardInterrupt`` during import kills the interpreter by signal
    (``returncode == -SIGINT``), while the funnel deliberately converts it to
    ``EXIT_INTERRUPTED``. That difference is what this test pins.
    """
    fcntl = pytest.importorskip("fcntl")

    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(empty_state()), encoding="utf-8")
    config_file = state_dir / "config.json"

    lock_fd = os.open(str(state_dir / "state.json.lock"), os.O_CREAT | os.O_RDWR)
    fcntl.flock(lock_fd, fcntl.LOCK_EX)
    process: subprocess.Popen[str] | None = None
    try:
        process = _launch_suppress_process(root, state_file, tmp_path)
        _wait_for_suppress_marker(process, config_file, time.monotonic() + 60)
        _send_sigint(process)
        stdout, stderr = process.communicate(timeout=60)
    finally:
        _force_kill_if_running(process)
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)

    assert process.returncode == 130, stdout + stderr
    assert "Interrupted." in stderr
    assert "Interrupted." not in stdout


_NO_SCAN = "No scans yet. Run: amussis scan"
_NO_METRICS = "No completed scan metrics yet. Run: amussis scan"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("status",), _NO_SCAN),
        (("next",), _NO_SCAN),
        (("backlog",), _NO_SCAN),
        (("plan",), _NO_SCAN),
        (("show", "src/sample.py"), _NO_SCAN),
        (("plan", "queue"), _NO_SCAN),
        (("plan", "triage"), _NO_SCAN),
        (("review", "--prepare"), _NO_METRICS),
    ],
)
def test_exit_3_no_scan_gate_refuses_every_view(
    tmp_path: Path, argv: tuple[str, ...], message: str
) -> None:
    """Without a scan every inventory-backed view refuses with 3, not 0.

    These commands used to print "No scans yet. Run: amussis scan" on
    *stdout* and exit 0, so a wrapper could not tell a refusal from a result and
    ``--format json`` emitted prose with a success code.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, *argv)

    assert result.returncode == 3, result.stdout + result.stderr
    assert result.stdout == ""
    assert message in result.stderr


@pytest.mark.parametrize(
    "argv",
    [
        ("status",),
        ("next",),
        ("plan", "queue"),
        ("backlog",),
        ("show", "src/sample.py"),
        ("review", "--prepare"),
    ],
)
def test_scanned_project_still_answers(tmp_path: Path, argv: tuple[str, ...]) -> None:
    """The gate must let a scanned project through **and produce its output**.

    This is the anti-inversion pin. ``require_issue_inventory`` now returns
    ``None`` and raises, so a caller rewritten back to
    ``if not require_issue_inventory(state): return`` exits **0** on a scanned
    project while printing nothing — a silent no-op that a return-code-only
    test cannot see. Asserting real output is what catches it.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, *argv)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip(), f"{' '.join(argv)} produced no output"


@pytest.mark.parametrize("command", ["next", "backlog"])
def test_no_scan_gate_leaves_json_stdout_machine_readable(
    tmp_path: Path, command: str
) -> None:
    """A refused ``--format json`` view owes its caller a document, not silence.

    This pin used to assert ``stdout == ""`` — that a refused JSON run wrote
    nothing at all. Silence was the older behaviour for ``next`` and
    ``backlog``: an agent polling ``--format json`` cannot distinguish
    "refused, run a scan" from "the tool crashed before it printed", and its
    loop ends silently either way. ``status --json`` already answered with an
    error document; both queue views now match it. What the
    pin still guards — prose never lands on stdout — is unchanged, just
    expressed positively: stdout is *data* in both cases.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, command, "--format", "json")

    assert result.returncode == 3, result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document == {
        "error": {
            "code": "blocked",
            "exit_code": 3,
            "message": _NO_SCAN,
            "details": {},
        }
    }
    assert _NO_SCAN in result.stderr

def test_exit_3_status_json_refusal_is_a_machine_readable_document(tmp_path: Path) -> None:
    """A refused ``status --json`` run still owes its caller a document.

    The no-scan gate fires in the JSON form too (exit 3, same remedy as the
    plain form), but unlike the commands above, this form's stdout stays
    machine-readable: a JSON error document a script can parse for *why* the
    request was refused. Prose reaches stderr only, so ``| jq`` never breaks.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "status", "--json")

    assert result.returncode == 3, result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document["error"]["exit_code"] == 3
    assert document["error"]["code"] == "blocked"
    assert _NO_SCAN in document["error"]["message"]
    assert _NO_SCAN in result.stderr
    assert "overall_score" not in document


@pytest.mark.parametrize("command", ["next", "backlog"])
def test_empty_queue_honours_format_json(tmp_path: Path, command: str) -> None:
    """An empty queue still emits a JSON document on stdout.

    The empty-queue view rendered terminal prose before consulting the machine
    output flags, so an agent's poll loop got unparseable text exactly when the
    queue drained. Criterion 3 names both ``next`` and ``backlog``.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root, command, "--scope", "no-such-scope", "--format", "json"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["command"] == command
    assert payload["items"] == []
    assert isinstance(payload["narrative"], dict)
    assert payload["narrative"], "empty-queue narrative must not be an empty dict"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("src/pkg", "src/target"), "Destination already exists: src/target"),
        (("src/emptydir", "src/gone"), "No python files found in src/emptydir"),
        (("src/nosuch", "src/gone2"), "Source not found: src/nosuch"),
    ],
)
def test_exit_2_directory_move_bad_input(
    tmp_path: Path, argv: tuple[str, str], message: str
) -> None:
    """``move`` on a directory reports bad input with 2, like the file branch."""
    root = _fixture_project(tmp_path)
    (root / "src" / "pkg").mkdir()
    (root / "src" / "pkg" / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (root / "src" / "target").mkdir()
    (root / "src" / "emptydir").mkdir()

    result = _run_cli(tmp_path, root, "move", *argv)

    assert result.returncode == 2, result.stdout + result.stderr
    assert message in result.stderr
    assert result.stdout == ""


def test_empty_queue_payload_echoes_active_filters(tmp_path: Path) -> None:
    """An empty payload must not read like "the project is clean".

    ``queue["total"]`` is computed after filtering, so a filtered-empty queue
    and a genuinely drained one both emit ``items: []`` and ``total: 0``. The
    echo of the active filters is the only thing in the document that tells
    them apart; the terminal view has always said it in prose.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path, root, "next", "--scope", "no-such-scope", "--format", "json"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["items"] == []
    filters = payload["queue"]["filters"]
    assert filters["scope"] == "no-such-scope"
    assert filters["status"] == "open"


@pytest.mark.parametrize("command", ["next", "backlog"])
def test_empty_queue_honours_output_file(tmp_path: Path, command: str) -> None:
    """``--output`` writes the artifact even when the queue is empty.

    It used to be ignored, leaving the previous run's file in place -- the poll
    loop would read stale items and believe them current.
    """
    root = _scanned_project(tmp_path)
    destination = tmp_path / "queue.json"

    result = _run_cli(
        tmp_path,
        root,
        command,
        "--scope",
        "no-such-scope",
        "--format",
        "json",
        "--output",
        str(destination),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert destination.exists()
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert payload["items"] == []
    assert "Wrote 0 items" in result.stderr
    assert result.stdout == ""


def test_show_rejects_notes_flag(tmp_path: Path) -> None:
    """``show --notes`` is rejected rather than silently ignored.

    The flag had no reader anywhere in the package: passing it produced output
    byte-identical to omitting it, including for a nonexistent path. Notes
    belong on the decision (``plan resolve/skip --note``), not on a read-only
    view.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, "show", "src/sample.py", "--notes", "x.md")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "unrecognized arguments: --notes" in result.stderr
    assert result.stdout == ""


_PLAN_REFUSAL_ROWS = [
    (
        "plan unskip zero-match",
        "scanned",
        ["plan", "unskip", "no-such-pattern::*"],
        "No matching issues found for pattern(s)",
        None,
    ),
    (
        "plan protect zero-match",
        "scanned",
        ["plan", "protect", "no-such-pattern::*"],
        "No matching issues found for pattern(s)",
        None,
    ),
    (
        "plan unprotect zero-match",
        "scanned",
        ["plan", "unprotect", "no-such-pattern::*"],
        "No matching issues found for pattern(s)",
        None,
    ),
    (
        # With work uncommitted, HEAD detection is reached and its
        # usage refusal (exit 2) still pins. The empty-selection case is
        # now an exit-3 gate refusal checked before HEAD (separate test).
        "commit-log record without a resolvable SHA",
        "plan",
        ["plan", "commit-log", "record"],
        "Cannot detect HEAD",
        "git-ceiling",
    ),
    (
        "commit-log record --only zero-match",
        "plan",
        ["plan", "commit-log", "record", "--sha", "deadbeef", "--only", "bogus"],
        "No uncommitted issues match --only patterns",
        None,
    ),
    (
        "plan --output refuses an existing file",
        "scanned-output",
        ["plan", "--output", "plan.md"],
        "already exists",
        None,
    ),
    (
        "plan policy remove missing index",
        "fixture",
        ["plan", "policy", "remove", "99"],
        "No rule at index 99",
        None,
    ),
    (
        "plan cluster reorder unresolvable target",
        "plan",
        ["plan", "cluster", "reorder", "c1", "before", "bogus-target"],
        "is not in the queue",
        None,
    ),
    (
        "plan cluster update missing cluster",
        "plan",
        ["plan", "cluster", "update", "no-such", "--description", "x"],
        "does not exist",
        None,
    ),
    (
        "plan reorder unresolvable target",
        "plan",
        ["plan", "reorder", "review::src/sample.py::late", "before", "-t", "bogus"],
        "is not in the queue",
        None,
    ),
]


@pytest.mark.parametrize(
    ("label", "setup", "argv", "expected_fragment", "env_key"),
    _PLAN_REFUSAL_ROWS,
)
def test_exit_2_plan_refusal_matrix(
    tmp_path: Path,
    label: str,
    setup: str,
    argv: list[str],
    expected_fragment: str,
    env_key: str | None,
) -> None:
    """Each plan refusal answers 2 with the message on stderr and stdout empty.

    This matrix persists the plan-refusal sites so a regression that turns a
    refusal into exit 0 (or into a failure code) fails the suite. Every row is
    a real subprocess against a seeded plan.
    """
    root = _seed_project(tmp_path, setup)
    env_extra = (
        {"GIT_CEILING_DIRECTORIES": str(tmp_path)} if env_key == "git-ceiling" else None
    )

    result = _run_cli(tmp_path, root, *argv, env_extra=env_extra)

    assert result.returncode == 2, f"{label}: {result.stdout + result.stderr}"
    assert expected_fragment in result.stderr, label
    assert result.stdout == "", label


def test_exit_3_commit_log_record_empty_refusal(tmp_path: Path) -> None:
    """Recording with nothing uncommitted is a gate refusal (3).

    Exit 0 here read as "commits recorded"; the emptiness check now runs
    before HEAD detection, so even a non-git fixture gets the remedy,
    never the HEAD usage error.
    """
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, "plan", "commit-log", "record")

    assert result.returncode == 3, result.stdout + result.stderr
    assert "Nothing to record" in result.stderr
    assert "amussis next" in result.stderr
    assert result.stdout == ""


def test_exit_3_skip_protected_refusal(tmp_path: Path) -> None:
    """Skipping a protected review item is a workflow gate (3), not a no-op.

    The refusal is policy, not bad input: the id is well-formed and the plan
    explicitly holds it. stdout must stay empty so a wrapper cannot read the
    refusal as a successful skip.
    """
    root = _plan_project(tmp_path)

    result = _run_cli(tmp_path, root, "plan", "skip", "review::src/sample.py::late")

    assert result.returncode == 3, result.stdout + result.stderr
    assert "Cannot skip protected review item(s)" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("json_output", [False, True])
def test_plan_resolve_unscanned_leaves_no_state(
    tmp_path: Path, json_output: bool
) -> None:
    root = _fixture_project(tmp_path)
    args = [
        "plan", "resolve", "unused::src/sample.py::missing",
        "--note", _NOTE, "--attest", _ATTEST,
    ]
    if json_output:
        args.append("--json")

    result = _run_cli(tmp_path, root, *args)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "No scans yet" in result.stderr
    assert not (root / ".amussis").exists()
    if json_output:
        assert json.loads(result.stdout)["error"]["exit_code"] == 3
    else:
        assert result.stdout == ""


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["plan", "reset"], 3, "No scans yet"),
        (["plan", "resolve", "workflow::bogus"], 2, "workflow::bogus"),
        (["plan", "resolve", "unused::x", "--note", "short"], 2, "--attest is required"),
        (["plan", "--output", "result.txt", "reset"], 2, "--output"),
        (["plan", "resolve", "workflow::bogus", "unused::x", "--note", _NOTE,
          "--attest", _ATTEST], 2, "workflow::bogus"),
    ],
)
def test_plan_refusal_does_not_create_unscanned_state(
    tmp_path: Path, args: list[str], code: int, message: str
) -> None:
    root = _fixture_project(tmp_path)

    result = _run_cli(tmp_path, root, *args)

    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stderr
    assert not (root / ".amussis").exists()
    assert not (root / "result.txt").exists()


def test_plan_resolve_no_match_preserves_scanned_state_bytes(tmp_path: Path) -> None:
    root = _scanned_project(tmp_path)
    state_file = root / ".amussis" / "state.json"
    before = state_file.read_bytes()

    result = _run_cli(
        tmp_path, root, "plan", "resolve", "unused::src/sample.py::missing",
        "--note", _NOTE, "--attest", _ATTEST,
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "No open issues matching" in result.stderr
    assert state_file.read_bytes() == before


def test_plan_resolve_matching_issue_still_completes(tmp_path: Path) -> None:
    root = _plan_project(tmp_path)
    issue_id = "unused::src/sample.py::unused-import"

    result = _run_cli(
        tmp_path, root, "plan", "resolve", issue_id, "--force-resolve",
        "--note", _NOTE, "--attest", _ATTEST,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads((root / ".amussis" / "state.json").read_text(encoding="utf-8"))
    assert state["work_items"][issue_id]["status"] == "fixed"
