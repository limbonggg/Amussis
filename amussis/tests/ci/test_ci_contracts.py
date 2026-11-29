from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")


REPO_ROOT = Path(__file__).resolve().parents[3]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
INTEGRATION_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "integration.yml"
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
CI_PLAN = REPO_ROOT / "dev" / "ci_plan.md"
MAKEFILE = REPO_ROOT / "Makefile"
README = REPO_ROOT / "README.md"
PYPROJECT = REPO_ROOT / "pyproject.toml"


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _on_block(data: dict) -> dict:
    # PyYAML parses "on" as True under YAML 1.1 rules.
    return data.get("on", data.get(True, {}))


def _run_commands(job: dict) -> list[str]:
    return [step["run"] for step in job.get("steps", []) if "run" in step]


def _optional_dependencies() -> dict[str, list[str]]:
    doc = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    optional = doc.get("project", {}).get("optional-dependencies", {})
    return {str(key): list(value) for key, value in optional.items()}


def test_ci_workflow_jobs_are_bound_to_make_targets() -> None:
    ci = _load_yaml(CI_WORKFLOW)
    jobs = ci["jobs"]
    expected = {
        "lint": "make lint",
        "typecheck": "make typecheck",
        "arch-contracts": "make arch",
        "ci-contracts": "make ci-contracts",
        "tests-core": "make tests PYTEST_XML=pytest-core.xml",
        "tests-full": "make tests-full PYTEST_XML=pytest-full.xml",
        "package-smoke": "make package-smoke",
    }

    assert set(expected).issubset(jobs), "CI workflow missing required jobs."

    for job_name, expected_cmd in expected.items():
        job = jobs[job_name]
        runs = _run_commands(job)
        assert any(expected_cmd in run for run in runs), (
            f"{job_name} must execute `{expected_cmd}` for local/CI parity."
        )
        assert any(step.get("uses") == "actions/setup-python@v7" for step in job["steps"]), (
            f"{job_name} should use actions/setup-python@v7."
        )


def test_ci_workflow_has_expected_triggers() -> None:
    ci = _load_yaml(CI_WORKFLOW)
    on_block = _on_block(ci)
    assert "pull_request" in on_block
    assert on_block.get("push", {}).get("branches") == ["main"]


def test_integration_workflow_uses_deterministic_roslyn_path() -> None:
    wf = _load_yaml(INTEGRATION_WORKFLOW)
    on_block = _on_block(wf)
    assert "schedule" in on_block
    assert "workflow_dispatch" in on_block

    job = wf["jobs"]["roslyn-integration"]
    assert (
        job["env"]["AMUSSIS_TEST_CSHARP_ROSLYN_CMD"]
        == "python .github/scripts/roslyn_stub.py"
    )
    assert any(step.get("uses") == "actions/setup-dotnet@v6" for step in job["steps"])
    assert any("make integration-roslyn" in run for run in _run_commands(job))


def test_makefile_contains_ci_gate_targets() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    targets = set(re.findall(r"^([a-zA-Z0-9_-]+):", text, flags=re.MULTILINE))
    expected = {
        "lint",
        "typecheck",
        "arch",
        "ci-contracts",
        "integration-roslyn",
        "tests",
        "tests-full",
        "package-smoke",
        "ci-fast",
        "ci",
    }
    assert expected.issubset(targets)


def test_ci_contracts_target_includes_phase_order_invariant() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")
    assert (
        'pytest -q amussis/tests/commands/test_lifecycle_transitions.py '
        '-k "assessment_then_score_when_no_review_followup"'
    ) in text


def test_readme_optional_extras_exist_in_pyproject() -> None:
    readme = README.read_text(encoding="utf-8")
    referenced = set(re.findall(r"amussis\[([a-zA-Z0-9_-]+)\]", readme))
    optional = _optional_dependencies()
    missing = sorted(extra for extra in referenced if extra not in optional)
    assert not missing, (
        "README references optional extras that are not defined in pyproject.toml: "
        f"{missing}"
    )


def test_full_extra_includes_all_optional_dependency_groups() -> None:
    optional = _optional_dependencies()
    full = set(optional.get("full", []))
    missing_dependencies: dict[str, list[str]] = {}
    for extra, deps in optional.items():
        if extra == "full":
            continue
        extra_missing = sorted(dep for dep in deps if dep not in full)
        if extra_missing:
            missing_dependencies[extra] = extra_missing

    assert not missing_dependencies, (
        "Optional extras must stay represented in [full] so README install guidance "
        f"does not drift: {missing_dependencies}"
    )


def test_ci_plan_required_checks_match_ci_workflow() -> None:
    ci = _load_yaml(CI_WORKFLOW)
    expected_contexts = [
        f"CI / {name}"
        for name in (
            "lint",
            "typecheck",
            "arch-contracts",
            "ci-contracts",
            "blob-scan",
            "tests-core",
            "tests-full",
            "package-smoke",
        )
    ]

    doc = CI_PLAN.read_text(encoding="utf-8")
    section = doc.split("Required status checks:", 1)[1].split("Pull request policy:", 1)[0]
    documented = re.findall(r"- `([^`]+)`", section)

    assert documented == expected_contexts
    for context in expected_contexts:
        job_name = context.split("CI / ", 1)[1]
        assert job_name in ci["jobs"], f"{context} has no matching CI workflow job."


def _workflow_files() -> list[Path]:
    return sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))


def _pip_install_args(command: str) -> list[str] | None:
    """Return the argument list of a ``pip install`` invocation, if any."""
    if "pip install" not in command:
        return None
    tokens = shlex.split(command)
    if "pip" not in tokens or "install" not in tokens:
        return None
    install_at = tokens.index("install")
    if tokens.index("pip") > install_at:
        return None
    return tokens[install_at + 1 :]


def _bare_packages(args: list[str]) -> list[str]:
    """Return package specs installed without a requirements/constraints file."""
    if {"-r", "--requirement", "-c", "--constraint"} & set(args):
        return []
    upgrading = bool({"-U", "--upgrade"} & set(args))
    bare: list[str] = []
    skip_next = False
    for token in args:
        if skip_next:
            skip_next = False
            continue
        if token in {"-e", "--editable"}:
            skip_next = True
            continue
        if token.startswith("-") or token.startswith("."):
            # Flags, and project-local targets (`.`, `.[full]`, `./pkg`).
            continue
        if upgrading and token in {"pip", "setuptools", "wheel"}:
            # `pip install --upgrade pip` bootstraps the installer itself.
            continue
        bare.append(token)
    return bare


def test_every_workflow_pins_its_pip_installs() -> None:
    """No workflow may install bare packages; pins live in ``requirements/``.

    The check walks the directory rather than a hard-coded list, so a new
    workflow cannot stay invisible to it.
    """
    offenders = []
    for workflow in _workflow_files():
        for line_no, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
            args = _pip_install_args(line)
            if args is None:
                continue
            for package in _bare_packages(args):
                offenders.append(f"{workflow.name}:{line_no} installs bare {package!r}")
    assert offenders == [], "pin dependencies in requirements/ and install with -r"


def test_every_ci_job_declares_a_timeout() -> None:
    """A hung job otherwise burns GitHub's 360-minute default ceiling."""
    jobs = _load_yaml(CI_WORKFLOW)["jobs"]
    missing = sorted(name for name, job in jobs.items() if "timeout-minutes" not in job)
    assert missing == [], f"CI jobs without timeout-minutes: {missing}"
