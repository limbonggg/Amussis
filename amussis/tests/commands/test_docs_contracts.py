"""High-signal documentation contracts for CLI, CI, trust, and capability truth.

These tests pin the statements operators rely on when wiring Amussis into CI
or reviewing its trust boundary. They intentionally assert a small set of
semantic phrases and parsed recipes rather than whole-file snapshots.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from amussis.app.skill_docs import SKILL_VERSION, SKILL_VERSION_RE

REPO_ROOT = Path(__file__).resolve().parents[3]
README = REPO_ROOT / "README.md"
SKILL = REPO_ROOT / "docs" / "SKILL.md"
SCORING = REPO_ROOT / "docs" / "scoring.md"
CLI_DOC = REPO_ROOT / "reference" / "cli.md"
CI_DOC = REPO_ROOT / "reference" / "ci.md"
TRUST_DOC = REPO_ROOT / "reference" / "trust.md"
CHANGELOG = REPO_ROOT / "CHANGELOG.md"
LANGUAGES_README = REPO_ROOT / "amussis" / "languages" / "README.md"
RUST_README = REPO_ROOT / "amussis" / "languages" / "rust" / "README.md"
DOCS_DIR = REPO_ROOT / "docs"
BUNDLED_DIR = REPO_ROOT / "amussis" / "data" / "global"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _fenced_blocks(text: str, language: str) -> list[str]:
    pattern = re.compile(
        rf"```{re.escape(language)}[^\n]*\n(.*?)```", re.DOTALL
    )
    return pattern.findall(text)


def _readme_ci_yaml() -> str:
    section = _text(README).split("## CI", 1)[1].split("\n## ", 1)[0]
    blocks = _fenced_blocks(section, "yaml")
    assert blocks, "README CI section lost its workflow YAML"
    return blocks[0]


def _assert_ci_recipe_contract(yaml_text: str, label: str) -> None:
    assert re.search(
        r"(?m)^permissions:\s*\n\s+contents:\s*read\s*$", yaml_text
    ), f"{label}: workflow must grant only read contents permission"
    assert re.search(r"(?m)^\s+health:\s*$", yaml_text), (
        f"{label}: workflow lost its health job"
    )
    assert ": write" not in yaml_text, f"{label}: write permission is not needed"

    uses = re.findall(r"(?m)^\s*(?:-\s*)?uses:\s*(\S+)", yaml_text)
    assert uses, f"{label}: workflow has no pinned actions"
    for action in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action), (
            f"{label}: action must be pinned to a full 40-char SHA: {action}"
        )

    commit_match = re.search(
        r'(?m)^\s*AMUSSIS_COMMIT:\s*"([0-9a-f]{40})"', yaml_text
    )
    assert commit_match is not None, (
        f"{label}: AMUSSIS_COMMIT must be a full 40-char commit SHA"
    )
    assert "pip install -e" not in yaml_text, (
        f"{label}: consumer recipe must not use pip install -e"
    )
    install_index = yaml_text.find("python -m venv")
    assert install_index != -1, f"{label}: recipe must create an isolated venv"
    assert (
        '"$RUNNER_TEMP/amussis-venv/bin/python" -m pip install \\\n'
        '            "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@${AMUSSIS_COMMIT}"'
        in yaml_text
    ), f"{label}: install must use pinned Amussis inside the isolated venv"
    scan_command = (
        "$RUNNER_TEMP/amussis-venv/bin/amussis scan "
        "--path . --profile ci --no-badge"
    )
    check_command = (
        "$RUNNER_TEMP/amussis-venv/bin/amussis check --policy mechanical-only"
    )
    scan_index = yaml_text.find(scan_command)
    check_index = yaml_text.find(check_command)
    assert scan_index != -1 and check_index != -1, (
        f"{label}: recipe must run scan and check from the isolated venv"
    )
    assert install_index < scan_index < check_index, (
        f"{label}: steps must install, scan, then check"
    )


def test_readme_ci_recipe_installs_pinned_amussis_and_gates_with_check() -> None:
    workflow = _readme_ci_yaml()
    _assert_ci_recipe_contract(workflow, "README CI")
    readme = _text(README)
    flat = _flat(readme)
    assert "There is no package-index release yet" in flat
    assert "amussis check" in flat
    assert "amussis check --policy mechanical-only" in flat
    assert "mechanical-only" in flat
    assert "Stored scores are never authority" in flat
    assert "there is no mid-cycle scan queue gate" in flat
    assert "3 while other items remain" not in flat
    assert "bypasses the scan queue gate" not in flat
    assert "bypasses the mid-cycle scan queue gate" not in flat


def test_ci_reference_recipe_matches_readme_and_truth() -> None:
    text = _text(CI_DOC)
    flat = _flat(text)
    blocks = _fenced_blocks(text, "yaml")
    assert blocks, "reference/ci.md must carry a minimal workflow recipe"
    _assert_ci_recipe_contract(blocks[0], "reference/ci.md")
    assert "python -m venv" in flat
    assert "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@" in flat
    assert "amussis check" in flat
    assert "amussis check --policy mechanical-only" in flat
    assert "mechanical-only" in flat
    assert "Every shipped language plugin defaults to `objective`" in flat
    assert "there is no mid-cycle scan queue gate" in flat
    assert "full` for Python, Rust, TypeScript, Go" not in flat
    assert "bypasses the mid-cycle scan queue gate" not in flat
    assert "bypasses the scan queue gate" not in flat
    assert "Stored scores are never authority" in flat
    assert "exits `0` regardless of findings" in flat


def test_cli_command_table_matches_registered_commands_and_drops_directives() -> None:
    from amussis.cli import create_parser

    parser = create_parser()
    subparsers = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    registered = set(subparsers.choices)

    text = _text(CLI_DOC)
    commands_section = text.split("## Commands", 1)[1].split("\n## ", 1)[0]
    documented: set[str] = set()
    for line in commands_section.splitlines():
        if not line.startswith("| `"):
            continue
        cell = line.split("|")[1].strip().strip("`")
        if re.fullmatch(r"[a-z][a-z0-9_-]*", cell):
            documented.add(cell)
    assert documented == registered, (
        "reference/cli.md command table drifted from the parser: "
        f"missing={sorted(registered - documented)}, "
        f"extra={sorted(documented - registered)}"
    )
    assert "`directives`" not in text


def test_cli_reference_exit_profile_and_by_language_truth() -> None:
    text = _text(CLI_DOC)
    flat = _flat(text)
    assert "there is no mid-cycle scan queue gate" in flat
    assert "scan exit `3` means no supported code under the scan path" in flat
    assert "Every shipped language plugin defaults to `objective`" in flat
    assert "amussis check" in flat
    assert "--policy certified|mechanical-only" in flat
    target_row = next(
        line for line in text.splitlines() if line.startswith("| `status --json` target")
    )
    for field in ("met", "certified", "policy", "blockers"):
        assert field in target_row
    assert "top-level `certification`" in flat
    assert "--by-language" in flat
    assert "refusing `--lang` and `--state`" in flat
    assert "AMUSSIS_ROOT" in flat
    assert "one project state document" in flat


def test_cli_reference_attestation_expiry_and_overwrite_truth() -> None:
    text = _text(CLI_DOC)
    flat = _flat(text)
    assert "presence-only" in flat
    assert "no magic phrase" in flat
    assert "scan_count + 2" in flat
    assert "second scan after import" in flat
    assert "`--scan-after-import` follow-up is scan `N+1`" in flat
    assert "Provisional expiry runs on every genuine scan" in flat
    assert "--no-retrospective" in flat
    assert "not blind" in flat
    assert "operator_attested_unverified" in flat
    assert "never certified or independent" in flat
    assert "reviewers use the immutable blind packet" in flat

    overwrite_paragraph = text.split("**Document outputs and `--output`:**", 1)[1]
    overwrite_paragraph = _flat(overwrite_paragraph.split("\n\n", 1)[0])
    for command in ("`plan`", "`export`", "`next`", "`backlog`", "`show`"):
        assert command in overwrite_paragraph
    assert "refuse to overwrite an existing `--output` file" in overwrite_paragraph
    assert "there is no `--force`" in overwrite_paragraph


def test_trust_reference_review_and_attestation_contract() -> None:
    text = _text(TRUST_DOC)
    flat = _flat(text)
    assert "Thirteen settings" in flat
    assert "`certification_policy`" in flat
    assert "Stored state is input, not authority" in flat
    assert "presence-only" in flat
    assert "no magic phrase" in flat
    assert "operator_attested_unverified" in flat
    assert "verified_blind_packet" in flat
    assert "self_declared" in flat
    assert "never certified" in flat
    assert "--no-retrospective" in flat
    assert "not blind" in flat
    assert "query.json" in flat and "mutable" in flat
    assert "stored scores are never authority" in flat.lower()
    assert "No automatic target-match reset exists" in flat


def test_forbidden_magic_attestation_phrases_are_gone_from_operating_docs() -> None:
    for path in (README, SKILL, CLI_DOC, TRUST_DOC):
        text = _text(path)
        for phrase in (
            "without awareness",
            "unbiased",
            "not gaming",
            "i have actually",
        ):
            assert phrase not in text.lower(), (
                f"{path.name} still requires or teaches the removed phrase {phrase!r}"
            )


def test_skill_version_markers_and_resolve_examples() -> None:
    text = _text(SKILL)
    flat = _flat(text)
    stamp = SKILL_VERSION_RE.search(text)
    assert stamp is not None and int(stamp.group(1)) == SKILL_VERSION
    assert "<!-- amussis-begin -->" in text
    assert "<!-- amussis-end -->" in text

    resolve_lines: list[str] = []
    for block in _fenced_blocks(text, ""):
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith("amussis plan resolve"):
                resolve_lines.append(stripped)
    assert resolve_lines, "SKILL.md must show concrete plan resolve examples"
    for line in resolve_lines:
        assert "--note" in line, f"resolve example lacks required --note: {line}"
        assert "--attest" in line or "--confirm" in line, (
            f"resolve example lacks required attestation/confirm: {line}"
        )

    assert "--confirm-existing" in flat
    assert "plan queue --top 0" in flat
    assert "amussis check" in flat
    assert "mechanical-only" in flat
    assert "No automatic target-match reset exists" in flat
    assert "presence-only" in flat
    assert "--no-retrospective" in flat
    assert "not blind" in flat
    assert "query.json" in flat and "mutable" in flat
    assert "operator_attested_unverified" in flat
    assert "never certified or independent evidence" in flat
    assert "unverified" in flat
    for path in (README, SKILL, CLI_DOC, TRUST_DOC):
        text = _flat(_text(path)).lower()
        assert "target-matching scores trigger auto-reset" not in text
        assert "will be reset to 0.0" not in text


def test_language_capability_and_scoring_doc_truth() -> None:
    readme = _text(README)
    languages = _text(LANGUAGES_README)
    for label, text in (("README", readme), ("languages/README", languages)):
        assert "6 auto-fixers" in text, f"{label} must state TypeScript's 6 fixers"
        assert "7 auto-fixers" not in text, f"{label} still claims 7 fixers"
        assert "3 auto-fixers" in text or "Rust 3" in text, (
            f"{label} must state Rust's 3 fixers"
        )
        assert re.search(r"Python[^\n]{0,80}(?:none|no auto-fixers)", text), (
            f"{label} must state Python ships no auto-fixers today"
        )
        assert "fix_cmd" in text, f"{label} must note generic adapters can fix"
        assert "amussis langs" in text, f"{label} must point to live language depth"
        assert "presentation" in text.lower(), (
            f"{label} must distinguish presentation tiers from runtime depth"
        )
    rust_readme = _text(RUST_README)
    assert '`default_scan_profile`: `"full"`' not in rust_readme
    assert '`default_scan_profile`: `"objective"`' in rust_readme

    scoring = _text(SCORING)
    code_quality = next(
        line for line in scoring.splitlines() if line.startswith("| **Code quality**")
    )
    assert "cppcheck_issue" in code_quality
    assert "**Code quality** | 1.0 |" in code_quality


def test_bundled_docs_match_sources_and_skill_version() -> None:
    for filename in ("SKILL.md", "scoring.md"):
        source = (DOCS_DIR / filename).read_text(encoding="utf-8")
        bundled = (BUNDLED_DIR / filename).read_text(encoding="utf-8")
        assert bundled == source, f"bundled {filename} drifted; run make sync-docs"
    stamp = SKILL_VERSION_RE.search(_text(SKILL))
    assert stamp is not None and int(stamp.group(1)) == SKILL_VERSION
