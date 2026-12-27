"""Config screening and outcome helpers for the import-linter adapter.

Kept beside ``import_linter_adapter`` so the adapter module stays within the
production module size limit. The adapter composes these predicates into its
refusal decisions and re-exports them for its monkeypatch seams.
"""

import configparser
import tomllib
from pathlib import Path

from amussis.base.output.terminal import safe_display
from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages.python.detectors.import_linter_toml import (
    toml_config_section,
    toml_has_importlinter_section,
)

_IMPORT_LINTER_TIMEOUT_SECONDS = 60

_BUILTIN_CONTRACT_TYPES = frozenset({
    "forbidden",
    "layers",
    "independence",
    "protected",
    "private_modules",
    "acyclic_siblings",
})

_STARTUP_HOOK_MODULES = ("sitecustomize", "usercustomize")

_REFUSED_REMEDIATIONS = {
    "refused_custom_contract": (
        "Remove `contract_types` and custom contract `type` values from the "
        "import-linter config, or run `lint-imports` manually outside the scan."
    ),
    "refused_unsafe_root_package": (
        "Use top-level package names in `root_packages` (import-linter rejects "
        "dotted names anyway), or run `lint-imports` manually outside the scan."
    ),
    "refused_untrusted_tool": (
        "Remove the repo-shipped `lint-imports` from PATH and install "
        "import-linter outside the scanned tree."
    ),
    "refused_startup_hook": (
        "Remove the top-level `sitecustomize`/`usercustomize` module from the "
        "scanned tree, or run `lint-imports` manually outside the scan."
    ),
    "refused_unparseable_config": (
        "Fix the import-linter config syntax, then rerun the scan."
    ),
}

_LAYER_VIOLATION_IMPACT = (
    "Layer and architecture contract violations are missing from this scan, so "
    "an empty layer_violation result does not mean the contracts hold."
)


def _ini_has_importlinter_section(file_path: Path) -> bool:
    """Whether an INI file declares an ``[importlinter]`` section."""
    parser = configparser.ConfigParser()
    try:
        parser.read_string(file_path.read_text(encoding="utf-8", errors="replace"))
    except (configparser.Error, OSError):
        return False
    return "importlinter" in parser.sections()


def _directory_has_importlinter_config(directory: Path) -> bool:
    """Whether ``lint-imports`` would find contracts in this directory.

    import-linter reads four locations (``importlinter/cli.py``): ``setup.cfg``
    and ``.importlinter`` (INI), ``pyproject.toml`` (``[tool.importlinter]``),
    and ``importlinter.toml`` (flat config or ``[tool.importlinter]``).

    ``setup.cfg`` and ``pyproject.toml`` exist in most projects for unrelated
    reasons, so their *section* must be present. ``.importlinter`` and
    ``importlinter.toml`` are dedicated files, so their presence alone counts:
    treating an unparseable one as absent would silently restore the hole this
    check exists to close.
    """
    if (directory / ".importlinter").is_file():
        return True
    setup_cfg = directory / "setup.cfg"
    if setup_cfg.is_file() and _ini_has_importlinter_section(setup_cfg):
        return True
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file() and toml_has_importlinter_section(pyproject):
        return True
    return (directory / "importlinter.toml").is_file()


def _ini_multiline(value: str) -> list[str]:
    """Split an INI option the way the tool's reader does, stripped.

    The tool keeps a single-line value whole and splits a multi-line one on
    newlines; stripping each line can only add refusals (whitespace never
    makes an unsafe value safe), never remove one.
    """
    if "\n" in value:
        return [line.strip() for line in value.strip().split("\n") if line.strip()]
    cleaned = value.strip()
    return [cleaned] if cleaned else []


def _dotted_root_name_hazard(
    name: object, filename: str
) -> tuple[str, str] | None:
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if "." not in cleaned:
        return None
    return (
        "refused_unsafe_root_package",
        f"{filename} lists dotted root package '{safe_display(cleaned, limit=60)}'",
    )


def _ini_contract_types_hazard(
    session: dict[str, str], filename: str
) -> tuple[str, str] | None:
    custom = _ini_multiline(session.get("contract_types", ""))
    if not custom:
        return None
    names = ", ".join(safe_display(name, limit=60) for name in custom)
    return (
        "refused_custom_contract",
        f"{filename} registers custom contract_types: {names}",
    )


def _ini_named_contract_hazard(
    parser: configparser.ConfigParser, section: str, filename: str
) -> tuple[str, str] | None:
    contract_type = dict(parser[section]).get("type", "").strip()
    if not contract_type or contract_type in _BUILTIN_CONTRACT_TYPES:
        return None
    return (
        "refused_custom_contract",
        f"{filename} uses non-builtin contract type "
        f"'{safe_display(contract_type, limit=60)}'",
    )


def _ini_contract_sections_hazard(
    parser: configparser.ConfigParser, filename: str
) -> tuple[str, str] | None:
    for section in parser.sections():
        if not section.startswith("importlinter:"):
            continue
        hazard = _ini_named_contract_hazard(parser, section, filename)
        if hazard is not None:
            return hazard
    return None


def _ini_root_package_hazard(
    session: dict[str, str], filename: str
) -> tuple[str, str] | None:
    for key in ("root_packages", "root_package"):
        for name in _ini_multiline(session.get(key, "")):
            hazard = _dotted_root_name_hazard(name, filename)
            if hazard is not None:
                return hazard
    return None


def _ini_config_hazard(text: str, filename: str) -> tuple[str, str] | None:
    """``(reason, cause)`` refusing this INI config, or ``None`` when safe."""
    parser = configparser.ConfigParser()
    try:
        parser.read_string(text)
        if "importlinter" not in parser.sections():
            return None
        session = dict(parser["importlinter"])
        hazard = _ini_contract_types_hazard(session, filename)
        if hazard is not None:
            return hazard
        hazard = _ini_contract_sections_hazard(parser, filename)
        if hazard is not None:
            return hazard
        return _ini_root_package_hazard(session, filename)
    except configparser.Error:
        return ("refused_unparseable_config", f"{filename} is not parseable as INI")


def _toml_contract_type_hazard(
    contract: object, filename: str
) -> tuple[str, str] | None:
    if not isinstance(contract, dict):
        return None
    contract_type = contract.get("type", "")
    if not isinstance(contract_type, str):
        return None
    name = contract_type.strip()
    if not name or name in _BUILTIN_CONTRACT_TYPES:
        return None
    return (
        "refused_custom_contract",
        f"{filename} uses non-builtin contract type "
        f"'{safe_display(name, limit=60)}'",
    )


def _toml_contracts_hazard(
    contracts: object, filename: str
) -> tuple[str, str] | None:
    if not isinstance(contracts, list):
        return None
    for contract in contracts:
        hazard = _toml_contract_type_hazard(contract, filename)
        if hazard is not None:
            return hazard
    return None


def _toml_root_names(value: object) -> list[object] | None:
    if isinstance(value, str):
        return [value]
    return value if isinstance(value, list) else None


def _toml_root_package_hazard(
    section: dict[str, object], filename: str
) -> tuple[str, str] | None:
    for key in ("root_packages", "root_package"):
        names = _toml_root_names(section.get(key, []))
        if names is None:
            continue
        for name in names:
            hazard = _dotted_root_name_hazard(name, filename)
            if hazard is not None:
                return hazard
    return None


def _toml_config_hazard(text: str, filename: str) -> tuple[str, str] | None:
    """``(reason, cause)`` refusing this TOML config, or ``None`` when safe."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ("refused_unparseable_config", f"{filename} is not parseable as TOML")
    section = toml_config_section(data, filename)
    if section is None:
        return None
    if section.get("contract_types"):
        return (
            "refused_custom_contract",
            f"{filename} registers custom contract_types",
        )
    hazard = _toml_contracts_hazard(section.get("contracts", []), filename)
    if hazard is not None:
        return hazard
    return _toml_root_package_hazard(section, filename)


def _startup_hook_hazard(config_dir: Path) -> tuple[str, str] | None:
    """Refusal when the tree ships a module the interpreter auto-imports."""
    for name in _STARTUP_HOOK_MODULES:
        if (config_dir / f"{name}.py").is_file() or (
            config_dir / name / "__init__.py"
        ).is_file():
            return (
                "refused_startup_hook",
                f"repository ships a top-level `{name}` module",
            )
    return None


def _detail_suffix(detail: str) -> str:
    return f" ({detail})" if detail else ""


def _missing_tool_coverage(tool: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="layer_violation",
        status="reduced",
        confidence=0.6,
        summary=(
            "import-linter is not installed — architecture layer contracts "
            "were not checked."
        ),
        impact=_LAYER_VIOLATION_IMPACT,
        remediation="Install import-linter: pip install import-linter",
        tool=tool,
        reason="missing_dependency",
    )


def _timeout_coverage(tool: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="layer_violation",
        status="reduced",
        confidence=0.75,
        summary=(
            f"import-linter timed out after {_IMPORT_LINTER_TIMEOUT_SECONDS}s "
            "— architecture layer contracts were not checked this scan."
        ),
        impact=_LAYER_VIOLATION_IMPACT,
        remediation="Rerun scan or run `lint-imports` manually to see why it is slow.",
        tool=tool,
        reason="timeout",
    )


def _parse_error_coverage(tool: str, detail: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="layer_violation",
        status="reduced",
        confidence=0.75,
        summary=(
            "import-linter exited non-zero but its output could not be parsed "
            "— layer contract breaks may exist and were not reported"
            f"{_detail_suffix(detail)}."
        ),
        impact=_LAYER_VIOLATION_IMPACT,
        remediation=(
            "Run `lint-imports` manually and report its output if it looks valid."
        ),
        tool=tool,
        reason="parse_error",
    )


def _refused_coverage(
    tool: str, detail: str, refusal_reason: str
) -> DetectorCoverageStatus:
    reason = refusal_reason or "refused"
    remediation = (
        detail
        if reason == TOOL_EXECUTION_REFUSED_KIND and detail
        else _REFUSED_REMEDIATIONS.get(
            reason, "Run `lint-imports` manually outside the scan, then rerun."
        )
    )
    return DetectorCoverageStatus(
        detector="layer_violation",
        status="reduced",
        confidence=0.75,
        summary=(
            "import-linter refused to run rather than execute repository "
            "code — architecture layer contracts were not checked"
            f"{_detail_suffix(detail)}."
        ),
        impact=_LAYER_VIOLATION_IMPACT,
        remediation=remediation,
        tool=tool,
        reason=reason,
    )


def _execution_error_coverage(tool: str, detail: str) -> DetectorCoverageStatus:
    return DetectorCoverageStatus(
        detector="layer_violation",
        status="reduced",
        confidence=0.75,
        summary=(
            f"import-linter failed to execute — architecture layer contracts "
            f"were not checked{_detail_suffix(detail)}."
        ),
        impact=_LAYER_VIOLATION_IMPACT,
        remediation="Verify `lint-imports` runs manually, then rerun scan.",
        tool=tool,
        reason="execution_error",
    )
