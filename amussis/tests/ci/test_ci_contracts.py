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
MAKEFILE = REPO_ROOT / "Makefile"
README = REPO_ROOT / "README.md"
PYPROJECT = REPO_ROOT / "pyproject.toml"
CODEQL_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "codeql.yml"
DEPENDABOT = REPO_ROOT / ".github" / "dependabot.yml"
CI_REQUIREMENTS = REPO_ROOT / "requirements" / "ci.txt"

SETUP_PYTHON_PIN = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
SETUP_DOTNET_PIN = "actions/setup-dotnet@0f4a354dd5547a28c70b7853dbd95d5b67886e73"


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _on_block(data: dict) -> dict:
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
        "tests-py313": "make tests-py313 PYTEST_XML=pytest-py313.xml",
        "package-smoke": "make package-smoke",
    }

    assert set(expected).issubset(jobs), "CI workflow missing required jobs."

    for job_name, expected_cmd in expected.items():
        job = jobs[job_name]
        runs = _run_commands(job)
        assert any(expected_cmd in run for run in runs), (
            f"{job_name} must execute `{expected_cmd}` for local/CI parity."
        )
        assert any(step.get("uses") == SETUP_PYTHON_PIN for step in job["steps"]), (
            f"{job_name} should use the pinned actions/setup-python reference."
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
    assert any(step.get("uses") == SETUP_DOTNET_PIN for step in job["steps"])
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


def _workflow_files() -> list[Path]:
    return sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))


def _pip_install_argsets(command: str) -> list[list[str]]:
    """Return one argument list per ``pip install`` invocation on a line.

    A line may chain several commands (``&&``/``||``/``;``); each segment is
    scanned independently, so ``pip install -r f && pip install requests``
    reports the bare second install instead of hiding behind the first.
    """
    normalized = command.replace("$(PIP)", "python -m pip").rstrip().removesuffix("\\")
    argsets: list[list[str]] = []
    for segment in re.split(r"&&|\|\||;|\||&", normalized):
        segment = segment.strip()
        if "pip install" not in segment:
            continue
        try:
            tokens = shlex.split(segment)
        except ValueError:
            continue
        tokens = [token.strip("()") for token in tokens]
        if "pip" not in tokens or "install" not in tokens:
            continue
        install_at = tokens.index("install")
        if tokens.index("pip") > install_at:
            continue
        argsets.append(tokens[install_at + 1 :])
    return argsets


def _pip_install_args(command: str) -> list[str] | None:
    """Return the first ``pip install`` argument list on a line, if any."""
    argsets = _pip_install_argsets(command)
    return argsets[0] if argsets else None


def _bare_packages(args: list[str]) -> list[str]:
    """Return package specs installed without a requirements/constraints file.

    Presence of ``-r``/``-c`` no longer excuses the whole line: a mixed line
    such as ``pip install -r requirements/ci.txt some-bare-package`` installs
    the bare package unpinned even though a requirements file is present, so
    bare tokens are reported regardless. The sole exempted bootstrap is a
    bound ``pip`` spec on an ``--upgrade`` line (``pip==…``/``pip<…``) — the
    frozen ``pip==`` pin normally travels via ``-r requirements/ci.txt``, so
    this exemption exists only for an environment that must self-bootstrap
    pip. A bare ``pip``/``setuptools``/``wheel`` token is never exempt.
    """
    upgrading = bool({"-U", "--upgrade"} & set(args))
    bare: list[str] = []
    skip_next = False
    for token in args:
        if skip_next:
            skip_next = False
            continue
        if token in {"-e", "--editable", "-r", "--requirement", "-c", "--constraint"}:
            skip_next = True
            continue
        if token in {"&&", "||", ";", "|"}:
            break
        if token.startswith("-") or token.startswith(".") or token in {"<", ">"}:
            continue
        if token.startswith("dist/") or "=+" in token or token.startswith("$"):
            continue
        if upgrading and re.fullmatch(r"pip(==|~=|<)[^\s]+", token):
            continue
        bare.append(token)
    return bare


def _pin_offenders(path: Path, label: str) -> list[str]:
    offenders = []
    physical = path.read_text(encoding="utf-8").splitlines()
    logical: list[tuple[int, str]] = []
    for offset, line in enumerate(physical, 1):
        if logical and logical[-1][1].rstrip().endswith("\\"):
            start, previous = logical[-1]
            logical[-1] = (start, previous.rstrip().removesuffix("\\") + " " + line.strip())
        else:
            logical.append((offset, line))
    for line_no, line in logical:
        for args in _pip_install_argsets(line):
            for package in _bare_packages(args):
                offenders.append(f"{label}:{line_no} installs bare {package!r}")
    return offenders


def test_every_workflow_pins_its_pip_installs() -> None:
    """No workflow may install bare packages; pins live in ``requirements/``.

    The check walks the directory rather than a hard-coded list, so a new
    workflow cannot stay invisible to it. A line mixing ``-r``/``-c`` with a
    bare package still offends: the bare package resolves unpinned.
    """
    offenders: list[str] = []
    for workflow in _workflow_files():
        offenders.extend(_pin_offenders(workflow, workflow.name))
    assert offenders == [], "pin dependencies in requirements/ and install with -r"


def test_makefile_pins_its_pip_installs() -> None:
    """The Makefile's install lines obey the same pin discipline as CI.

    Local onboarding (`make setup`) and the packaging smoke install are the
    installs a contributor actually runs; leaving them outside the walk let
    them drift to bare, unpinned packages while CI stayed strict.
    """
    offenders = _pin_offenders(MAKEFILE, "Makefile")
    assert offenders == [], "pin dependencies in requirements/ and install with -r"


def test_bare_packages_rejects_mixed_requirement_lines() -> None:
    """Proof the mixed-line hole is closed: ``-r`` plus a bare package fails."""
    args = ["-r", "requirements/ci.txt", "some-bare-package"]
    assert _bare_packages(args) == ["some-bare-package"]
    assert _bare_packages(["--upgrade", "pip==26.3.1"]) == []
    assert _bare_packages(["--upgrade", "pip"]) == ["pip"]


def test_pin_contract_catches_chained_second_install(tmp_path: Path) -> None:
    """A bare install chained after a pinned one must not evade the walk.

    Regression pin: the walker once scanned only the first invocation on a
    line, so ``pip install -r f && pip install requests`` passed.
    """
    probe = tmp_path / "probe.yml"
    probe.write_text(
        "jobs:\n"
        "  x:\n"
        "    steps:\n"
        "      - run: |\n"
        "          python -m pip install -r requirements/ci.txt && python -m pip install requests\n",
        encoding="utf-8",
    )
    offenders = _pin_offenders(probe, "probe.yml")
    assert offenders and "requests" in offenders[0], offenders


def test_pin_contract_catches_piped_and_subshell_installs(tmp_path: Path) -> None:
    """Regression pins for the remaining chaining shapes.

    The walker splits on ``|`` and ``&`` and strips subshell parentheses,
    so piped (``… | pip install requests``) and parenthesized
    (``(pip install requests)``) bare installs are caught. An ``xargs pip
    install`` indirection carries no ``pip install`` segment at all and is
    deliberately not claimed covered — see the module contract's scope note.
    """
    for label, line in (
        ("pipe", "python -m pip install -r requirements/ci.txt | pip install requests"),
        ("subshell", "(pip install requests)"),
        ("background", "pip install -r requirements/ci.txt & pip install requests"),
    ):
        probe = tmp_path / f"{label}.yml"
        probe.write_text(
            "jobs:\n"
            "  x:\n"
            "    steps:\n"
            "      - run: |\n"
            f"          {line}\n",
            encoding="utf-8",
        )
        offenders = _pin_offenders(probe, f"{label}.yml")
        assert offenders and "requests" in offenders[0], (label, offenders)


def test_every_workflow_action_is_sha_pinned() -> None:
    """Every ``uses:`` reference is an immutable full-length commit SHA.

    A floating tag such as ``@v7`` can be re-pointed upstream, so the commit
    a run executes could change between two runs of the same workflow. The
    version tag survives as a trailing comment for readability; Dependabot
    (.github/dependabot.yml) keeps the SHAs current.
    """
    offenders = []
    for workflow in _workflow_files():
        for line_no, line in enumerate(workflow.read_text(encoding="utf-8").splitlines(), 1):
            match = re.search(r"uses:\s*(\S+)", line)
            if match is None:
                continue
            ref = match.group(1)
            action, _, revision = ref.partition("@")
            if not re.fullmatch(r"[0-9a-f]{40}", revision):
                offenders.append(f"{workflow.name}:{line_no} uses floating {action}@{revision}")
            if not re.search(r"#\s*v\d+\.\d+\.\d+\s*$", line):
                offenders.append(f"{workflow.name}:{line_no} SHA pin without a version comment")
    assert offenders == [], "SHA-pin every action with a trailing version comment"


def test_ci_requirements_are_exact_pins() -> None:
    """Every line of requirements/ci.txt is an exact ``==`` pin.

    A ranged pin re-resolves to whatever is newest on the day a run happens,
    so a red build cannot be bisected against the committed file. The frozen
    closure includes ``pip`` itself, which is how bootstrap stops floating.
    """
    offenders = []
    for line_no, line in enumerate(CI_REQUIREMENTS.read_text(encoding="utf-8").splitlines(), 1):
        spec = line.strip()
        if not spec or spec.startswith("#"):
            continue
        if "==" not in spec:
            offenders.append(f"requirements/ci.txt:{line_no} is not exact: {spec!r}")
    assert offenders == [], "freeze requirements/ci.txt to == pins"
    assert any(
        line.strip().startswith("pip==")
        for line in CI_REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    ), "requirements/ci.txt must pin pip itself so bootstrap installs the frozen pip"


def test_dependabot_covers_actions_and_pip() -> None:
    """Weekly grouped updates for both ecosystems; nothing auto-merges."""
    config = _load_yaml(DEPENDABOT)
    entries = config.get("updates", [])
    updates = {entry["package-ecosystem"]: entry for entry in entries}
    assert {"github-actions", "pip"} <= set(updates)
    pip_directories = {
        entry.get("directory") for entry in entries if entry["package-ecosystem"] == "pip"
    }
    assert "/requirements" in pip_directories, (
        "pip updates must target /requirements so requirements/ci.txt is "
        "scanned directly, not inferred from a root configuration"
    )
    for ecosystem in ("github-actions", "pip"):
        entry = updates[ecosystem]
        assert entry.get("schedule", {}).get("interval") == "weekly"
        assert entry.get("groups"), f"{ecosystem} updates must be grouped"
        assert "auto-merge" not in str(entry).lower()


def test_codeql_workflow_has_automatic_triggers() -> None:
    """CodeQL runs on push, pull_request and a weekly schedule.

    The repository is public, where code scanning needs no paid plan, so a
    manual-only trigger would leave the dangerous-pattern reader dark.
    """
    on_block = _on_block(_load_yaml(CODEQL_WORKFLOW))
    assert "push" in on_block
    assert "pull_request" in on_block
    assert "schedule" in on_block
    assert "workflow_dispatch" in on_block


def test_windows_pytest_invocation_matches_makefile_tests() -> None:
    """The Windows job's pytest line equals the Makefile `tests` invocation.

    Windows bypasses `make` deliberately, so nothing but this contract stops
    drift: a flag added to the Makefile target must appear on Windows too,
    modulo the JUnit XML filename. `blob-scan`'s command is bound here for
    the same reason — it was previously pinned nowhere.
    """
    ci = _load_yaml(CI_WORKFLOW)
    windows_job = ci["jobs"]["tests-windows"]
    windows_runs = [run.strip() for run in _run_commands(windows_job)]
    windows_pytest = [run for run in windows_runs if "pytest" in run and "junitxml" in run]
    assert len(windows_pytest) == 1, f"tests-windows pytest runs: {windows_pytest}"

    makefile = MAKEFILE.read_text(encoding="utf-8")
    flag_match = re.search(r"^PYTEST_XML_FLAG\s*:?=.*--junitxml=", makefile, flags=re.MULTILINE)
    assert flag_match, "Makefile must define PYTEST_XML_FLAG as a --junitxml flag"
    tests_match = re.search(
        r"^tests:[^\n]*\n((?:\t[^\n]*\n?)+)", makefile, flags=re.MULTILINE
    )
    assert tests_match, "Makefile tests target not found"
    make_tests = tests_match.group(1).strip().splitlines()[0].strip()

    def normalize(command: str) -> tuple[str, ...]:
        return tuple(
            re.sub(
                r"--junitxml=\S+|--junitxml\s+\S+|PYTEST_XML=\S+|\$\(PYTEST_XML_FLAG\)",
                "--junitxml=REPORT",
                token,
            )
            for token in command.split()
        )

    assert normalize(windows_pytest[0]) == normalize(f"python -m {make_tests}")


def test_extras_assert_blocks_are_identical() -> None:
    """Every extras-resolution guard stays identical modulo its report name.

    The full job, the py313 lane and the Windows job each carry a copy of
    the same guard; a fix applied to one copy and not the others is the
    classic drift shape. The walk collects every job that carries the
    guard, so a future copy cannot stay invisible to this pin.
    """
    ci = _load_yaml(CI_WORKFLOW)
    blocks = {}
    for job_name, job in ci["jobs"].items():
        guards = [
            step["run"]
            for step in job.get("steps", [])
            if "Assert the full extras" in step.get("name", "")
        ]
        if not guards:
            continue
        assert len(guards) == 1, f"{job_name} extras guard count: {len(guards)}"
        blocks[job_name] = guards[0]
    assert {"tests-full", "tests-py313", "tests-windows"} <= set(blocks), (
        f"extras guard jobs: {sorted(blocks)}"
    )
    normalized = {
        name: re.sub(r"pytest-[a-z0-9-]+\.xml", "REPORT.xml", block)
        for name, block in blocks.items()
    }
    reference = normalized["tests-full"]
    for name, block in normalized.items():
        assert block == reference, f"{name} extras guard drifted from tests-full"


def test_blob_scan_job_command_is_bound() -> None:
    """blob-scan runs the documented scan target and installs nothing."""
    ci = _load_yaml(CI_WORKFLOW)
    job = ci["jobs"]["blob-scan"]
    assert any("make scan-blobs" in run for run in _run_commands(job))
    assert not any("pip install" in run for run in _run_commands(job))


def _jobs_without_timeout(workflows: list[Path]) -> list[str]:
    """Return ``workflow:job`` labels for jobs with no ``timeout-minutes``."""
    missing = []
    for workflow in workflows:
        for name, job in _load_yaml(workflow).get("jobs", {}).items():
            if "timeout-minutes" not in job:
                missing.append(f"{workflow.name}:{name}")
    return missing


def test_every_ci_job_declares_a_timeout() -> None:
    """A hung job otherwise burns GitHub's 360-minute default ceiling.

    The contract walks every workflow in the directory, not just ``ci.yml``:
    ``integration.yml``'s roslyn job once ran with no timeout, invisible to a
    ci.yml-only check.  Same discipline as the pip-pin contract above.
    """
    missing = _jobs_without_timeout(_workflow_files())
    assert missing == [], f"CI jobs without timeout-minutes: {missing}"


def test_timeout_contract_covers_workflows_outside_ci_yml(tmp_path: Path) -> None:
    """Proof the walk is directory-wide: a probe workflow with a hung job fails."""
    probe = tmp_path / "integration-probe.yml"
    probe.write_text(
        "jobs:\n"
        "  roslyn:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps: []\n",
        encoding="utf-8",
    )

    assert _jobs_without_timeout([probe]) == ["integration-probe.yml:roslyn"]
