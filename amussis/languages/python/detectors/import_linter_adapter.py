"""Detect architectural layer violations via import-linter.

Finds import-linter config by walking up from the scan path to the first
directory holding one, stopping at `.git` boundaries. All four locations the
tool itself reads are recognised (see ``_directory_has_importlinter_config``):
`setup.cfg` and `.importlinter` (INI), `pyproject.toml` with a
`[tool.importlinter]` section, and `importlinter.toml` (a flat TOML config or a
`[tool.importlinter]` section). A config file passed explicitly on the command
line, or one in a non-standard path such as this repo's
`.github/importlinter.ini`, is not discovered.

Every invocation reports a typed outcome instead of a bare ``None``: ``ran``
(with zero or more entries), ``no_config`` (no contracts found in the standard
locations, so nothing to check), or one of the failure states ``missing_tool``,
``timeout``, ``error``, ``parse_error`` and ``refused``. Only ``ran`` may be
read as "the contracts were checked"; the failure states map to a
``DetectorCoverageStatus`` so a detector that never executed cannot be
mistaken for a clean architecture.

Security model: ``lint-imports`` executes repository code three ways — it
prepends the working directory to ``sys.path`` (``cli.py``), it
``import_module``s every ``contract_types`` entry before validating it, and
``find_spec`` on a dotted root package imports the parent. This adapter
therefore never runs the tool in the repository: the selected config (plus
any sibling import-linter file) is read once and refused unless every
contract type is builtin, no ``contract_types`` are registered, and every
root package is a top-level name; the tool resolves to an absolute path
outside the scanned tree over a cleaned PATH; and it runs with cwd in an
operator-owned staging directory, the staged config passed explicitly,
caching disabled (``--no-cache``), and the scanned tree appended *last* on
``sys.path`` via a generated startup hook — so repository modules can
neither shadow the tool nor run at startup (see ``_staging_hook_source``).

Residuals (also carried on ``ImportLinterResult.residual_risks`` whenever
the tool executed): grimp walks package directories with
``followlinks=True`` (read-only; a symlink loop surfaces as a timeout,
never as execution), and a root package that is also installed in the
tool's environment resolves to the installed copy, not the scanned tree.

See https://import-linter.readthedocs.io for config format.
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import shutil
import subprocess  # nosec B404
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from amussis.base.discovery.paths import is_within
from amussis.base.process_runner import UnsafeToolInvocationError, run_bounded
from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND, tool_execution_refusal
from amussis.base.output.terminal import safe_block, safe_display, strip_terminal_controls
from amussis.languages._framework.base.types import DetectorCoverageStatus

logger = logging.getLogger(__name__)

# lint-imports interprets project contracts and imports the project's
# packages; screening/staging already refuse configs executing repo code.
IMPORT_LINTER_CAPABILITIES = ("reads_project_config", "executes_project_tool")

_IMPORT_LINTER_TIMEOUT_SECONDS = 60
_DETAIL_LIMIT = 160

_IMPORT_LINTER_COLUMNS = "10000"

_BUILTIN_CONTRACT_TYPES = frozenset({
    "forbidden",
    "layers",
    "independence",
    "protected",
    "private_modules",
    "acyclic_siblings",
})

_STARTUP_HOOK_MODULES = ("sitecustomize", "usercustomize")

_STAGING_PREFIX = "amussis-import-linter-"

_SITE_HOOK_FILENAME = "sitecustomize.py"

_RESIDUAL_RISKS = (
    "grimp walks package directories with followlinks=True (read-only: "
    "outside-tree modules may appear in the graph; a symlink loop surfaces "
    "as a timeout, never as execution)",
    "a root package that is also installed in the tool's environment "
    "resolves to the installed copy rather than the scanned tree",
)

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


_RULE_RE = re.compile(r"^-{3,}$")

_NON_CONTRACT_HEADINGS = frozenset({"Contracts", "Broken contracts"})

_BROKEN_CONTRACT_RE = re.compile(r"Broken contract '([^']+)'")

_LEGACY_IMPORTS_RE = re.compile(r"^\s+(\S+)\s+imports\s+(\S+)\s*$")
_LEGACY_ARROW_RE = re.compile(r"^\s+(\S+)\s+->\s+(\S+)\s*$")

_VIOLATION_HOP_RE = re.compile(
    r"^\s*(?:[-&]\s+)?"
    r"(?P<importer>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)"
    r"\s+->\s+"
    r"(?P<imported>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)"
    r"\s+\((?P<lines>l\.[^)]*)\)\s*$"
)

_VIOLATION_IMPORTER_ONLY_RE = re.compile(
    r"^\s*-\s+"
    r"(?P<importer>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)"
    r"\s+\((?P<lines>l\.[^)]*)\)\s*$"
)

_FORBIDDEN_HEADER_RE = re.compile(
    r"^(?P<downstream>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*) is not allowed to import "
    r"(?P<upstream>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):\s*$"
)

_FIRST_LINE_NUMBER_RE = re.compile(r"l\.(\d+)")

_LAYER_VIOLATION_IMPACT = (
    "Layer and architecture contract violations are missing from this scan, so "
    "an empty layer_violation result does not mean the contracts hold."
)

ImportLinterRunState = Literal[
    "ran",
    "no_config",
    "missing_tool",
    "timeout",
    "error",
    "parse_error",
    "refused",
]

def _ini_has_importlinter_section(file_path: Path) -> bool:
    """Whether an INI file declares an ``[importlinter]`` section."""
    parser = configparser.ConfigParser()
    try:
        parser.read_string(file_path.read_text(encoding="utf-8", errors="replace"))
    except (configparser.Error, OSError):
        return False
    return "importlinter" in parser.sections()

def _toml_session_section(
    data: dict[str, Any], filename: str
) -> dict[str, Any] | None:
    """Return the import-linter mapping a TOML file exposes, if any.

    Mirrors import-linter 2.18's TOML reader: ``pyproject.toml`` and
    ``importlinter.toml`` may use ``[tool.importlinter]``; only
    ``importlinter.toml`` may also use a flat top-level config.
    """
    tool = data.get("tool")
    if isinstance(tool, dict) and "importlinter" in tool:
        section = tool.get("importlinter")
        return section if isinstance(section, dict) and section else None
    if filename == "pyproject.toml":
        return None
    if "root_package" in data or "root_packages" in data:
        return data
    return None


def _toml_has_importlinter_section(file_path: Path) -> bool:
    """Whether a TOML config file declares import-linter options."""
    try:
        data = tomllib.loads(file_path.read_text(encoding="utf-8", errors="replace"))
    except (tomllib.TOMLDecodeError, OSError):
        return False
    return _toml_session_section(data, file_path.name) is not None


def _directory_has_importlinter_config(directory: Path) -> bool:
    """Whether ``lint-imports`` would find contracts in this directory.

    import-linter reads four locations (``importlinter/cli.py``): ``setup.cfg``
    and ``.importlinter`` (INI), ``pyproject.toml`` (``[tool.importlinter]``),
    and ``importlinter.toml`` (flat config or ``[tool.importlinter]``).
    Recognising only ``.importlinter`` made every project that keeps its
    contracts in another location look like it had none — the same
    "zero violations reads clean" failure, one config format over.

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
    if pyproject.is_file() and _toml_has_importlinter_section(pyproject):
        return True
    return (directory / "importlinter.toml").is_file()

def _find_importlinter_root(path: Path) -> Path | None:
    """Walk up from path to find the directory holding import-linter config.

    Stops when a .git boundary or the filesystem root is encountered.
    """
    candidate = path.resolve()
    for directory in [candidate, *candidate.parents]:
        if _directory_has_importlinter_config(directory):
            return directory
        if (directory / ".git").exists() or directory.parent == directory:
            break
    return None

_PACKAGE_ROOTS = ("", "src")

def _module_to_file(module: str, config_dir: Path | None = None) -> str:
    """Resolve a dotted module name to the file that would be reported.

    A module that is a *package* has no ``<dotted>.py`` file: its code lives in
    ``<dotted>/__init__.py``. Layer contracts commonly flag a package-level
    importer (``pkg.engine`` importing ``pkg.ui``), so a blind dots-to-slashes
    mapping would report the violation against a path that does not exist.

    The result is **absolute** when the config root is known. The config root is
    the directory holding the contracts, which can be a subdirectory of the
    project root (``services/api/.importlinter``); a bare relative path would be
    anchored at the *project* root by ``make_issue`` -> ``rel_to_project`` and
    silently lose the ``services/api/`` prefix. Absolute input is explicitly
    supported by that helper and yields the same issue ID.
    """
    module_path = module.replace(".", "/")
    if config_dir is not None:
        for prefix in _PACKAGE_ROOTS:
            base = config_dir / prefix if prefix else config_dir
            as_module = base / f"{module_path}.py"
            if as_module.is_file():
                return str(as_module.resolve())
            as_package = base / module_path / "__init__.py"
            if as_package.is_file():
                return str(as_package.resolve())
    return f"{module_path}.py"


def _resolve_import_linter_command(scan_root: Path) -> str | None:
    """Absolute ``lint-imports`` path outside the scanned tree, else ``None``.

    PATH is rebuilt from absolute entries outside ``scan_root`` only: empty,
    dot, and relative entries — which resolve against the process cwd (the
    Windows F4 arm: a cwd-relative lookup finds a repo-shipped executable) —
    and entries inside the scanned tree are dropped. The hit is resolved and
    re-checked, so a symlink hop back into the tree cannot smuggle a repo
    binary through. Returns ``None`` for both "absent" and "inside the
    tree"; callers use ``_lint_imports_blocked_inside_scan_root`` to tell
    the attack signal apart from a genuinely missing tool.
    """
    root = scan_root.resolve()
    entries: list[str] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or entry == ".":
            continue
        candidate = Path(entry)
        if not candidate.is_absolute():
            continue
        try:
            resolved_entry = candidate.resolve()
        except OSError:
            continue
        if is_within(resolved_entry, root):
            continue
        entries.append(str(candidate))
    if not entries:
        return None
    found = shutil.which("lint-imports", path=os.pathsep.join(entries))
    if found is None:
        return None
    try:
        resolved_tool = Path(found).resolve()
    except OSError:
        return None
    if is_within(resolved_tool, root):
        return None
    return str(resolved_tool)


def _lint_imports_blocked_inside_scan_root(scan_root: Path) -> bool:
    """Whether the raw-PATH lookup lands inside the scanned tree.

    Only consulted when the contained resolution found nothing, to report a
    repo-shipped executable as the refusal it is instead of a missing tool.
    """
    try:
        root = scan_root.resolve()
    except OSError:
        return False
    found = shutil.which("lint-imports")
    if found is None:
        return False
    try:
        return is_within(Path(found).resolve(), root)
    except OSError:
        return False


def _select_config_file(config_dir: Path) -> Path | None:
    """The config file ``lint-imports`` would read, in its own precedence.

    The tool tries its INI reader (``setup.cfg``, then ``.importlinter``)
    before its TOML reader (``pyproject.toml``, then ``importlinter.toml``),
    skipping files without the tool's section. A bare ``.importlinter`` or
    ``importlinter.toml`` with no recognized config is still selected last:
    presence alone counts as config (see ``_directory_has_importlinter_config``),
    and the tool reports the missing section itself.
    """
    setup_cfg = config_dir / "setup.cfg"
    if setup_cfg.is_file() and _ini_has_importlinter_section(setup_cfg):
        return setup_cfg
    dotfile = config_dir / ".importlinter"
    if dotfile.is_file() and _ini_has_importlinter_section(dotfile):
        return dotfile
    pyproject = config_dir / "pyproject.toml"
    if pyproject.is_file() and _toml_has_importlinter_section(pyproject):
        return pyproject
    importlinter_toml = config_dir / "importlinter.toml"
    if importlinter_toml.is_file() and _toml_has_importlinter_section(
        importlinter_toml
    ):
        return importlinter_toml
    if dotfile.is_file():
        return dotfile
    if importlinter_toml.is_file():
        return importlinter_toml
    return None


def _read_config_bytes(file_path: Path) -> bytes | None:
    """Single read of a config file: ``None`` when it cannot be read."""
    try:
        return file_path.read_bytes()
    except OSError:
        return None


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


def _ini_config_hazard(text: str, filename: str) -> tuple[str, str] | None:
    """``(reason, cause)`` refusing this INI config, or ``None`` when safe."""
    parser = configparser.ConfigParser()
    try:
        parser.read_string(text)
        if "importlinter" not in parser.sections():
            return None
        session = dict(parser["importlinter"])
        custom = _ini_multiline(session.get("contract_types", ""))
        if custom:
            names = ", ".join(safe_display(name, limit=60) for name in custom)
            return (
                "refused_custom_contract",
                f"{filename} registers custom contract_types: {names}",
            )
        for section in parser.sections():
            if not section.startswith("importlinter:"):
                continue
            contract_type = dict(parser[section]).get("type", "").strip()
            if contract_type and contract_type not in _BUILTIN_CONTRACT_TYPES:
                return (
                    "refused_custom_contract",
                    f"{filename} uses non-builtin contract type "
                    f"'{safe_display(contract_type, limit=60)}'",
                )
        for key in ("root_packages", "root_package"):
            for name in _ini_multiline(session.get(key, "")):
                if "." in name:
                    return (
                        "refused_unsafe_root_package",
                        f"{filename} lists dotted root package "
                        f"'{safe_display(name, limit=60)}'",
                    )
    except configparser.Error:
        return ("refused_unparseable_config", f"{filename} is not parseable as INI")
    return None


def _toml_config_hazard(text: str, filename: str) -> tuple[str, str] | None:
    """``(reason, cause)`` refusing this TOML config, or ``None`` when safe."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return ("refused_unparseable_config", f"{filename} is not parseable as TOML")
    section = _toml_session_section(data, filename)
    if section is None:
        return None
    if section.get("contract_types"):
        return (
            "refused_custom_contract",
            f"{filename} registers custom contract_types",
        )
    contracts = section.get("contracts", [])
    if isinstance(contracts, list):
        for contract in contracts:
            if not isinstance(contract, dict):
                continue
            contract_type = contract.get("type", "")
            if (
                isinstance(contract_type, str)
                and contract_type.strip()
                and contract_type.strip() not in _BUILTIN_CONTRACT_TYPES
            ):
                return (
                    "refused_custom_contract",
                    f"{filename} uses non-builtin contract type "
                    f"'{safe_display(contract_type.strip(), limit=60)}'",
                )
    for key in ("root_packages", "root_package"):
        value = section.get(key, [])
        names = [value] if isinstance(value, str) else value
        if not isinstance(names, list):
            continue
        for name in names:
            if isinstance(name, str) and "." in name.strip():
                return (
                    "refused_unsafe_root_package",
                    f"{filename} lists dotted root package "
                    f"'{safe_display(name.strip(), limit=60)}'",
                )
    return None


def _config_hazard(config_file: Path, text: str) -> tuple[str, str] | None:
    """Dispatch to the INI or TOML hazard check, as the tool's readers do."""
    if config_file.suffix == ".toml":
        return _toml_config_hazard(text, config_file.name)
    return _ini_config_hazard(text, config_file.name)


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


def _refusal_cause(
    config_dir: Path, selected_file: Path, selected_raw: bytes
) -> tuple[str, str] | None:
    """``(reason, cause)`` when the tool must not run, else ``None``.

    The selected config's bytes — the same bytes later staged for the tool,
    so there is no read-then-run gap — plus every sibling import-linter
    file (in case tool-version precedence ever drifts from
    ``_select_config_file``) must all be builtin-only.
    """
    try:
        selected_text = selected_raw.decode("utf-8")
    except UnicodeDecodeError:
        return (
            "refused_unparseable_config",
            f"{selected_file.name} is not valid UTF-8",
        )
    hazard = _config_hazard(selected_file, selected_text)
    if hazard is not None:
        return hazard
    for filename in (
        "setup.cfg",
        ".importlinter",
        "pyproject.toml",
        "importlinter.toml",
    ):
        candidate = config_dir / filename
        if candidate == selected_file or not candidate.is_file():
            continue
        raw = _read_config_bytes(candidate)
        if raw is None:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        hazard = _config_hazard(candidate, text)
        if hazard is not None:
            return hazard
    return _startup_hook_hazard(config_dir)


def _staging_hook_source(config_dir: Path) -> str:
    """Startup hook making the tree importable *last* on ``sys.path``.

    The hook lives in the operator-owned staging directory, which leads
    ``sys.path`` via ``PYTHONPATH``; the interpreter imports it at startup,
    before the tool imports anything. Appending (never prepending) the
    scanned tree means repository modules can neither shadow the tool, its
    dependencies, or the stdlib, nor run at startup — while ``find_spec``
    still locates the declared root packages for static analysis. The
    ``!r`` quoting keeps the embedded path inert.
    """
    return (
        "# Generated by amussis's import-linter adapter: append the scanned\n"
        "# tree LAST so its modules stay importable but can never shadow the\n"
        "# tool or run at interpreter startup.\n"
        "import sys\n"
        f"sys.path.append({str(config_dir)!r})\n"
    )

@dataclass(frozen=True)
class ImportLinterRunStatus:
    """Typed outcome of one ``lint-imports`` invocation."""

    state: ImportLinterRunState
    detail: str = ""
    tool: str = "import-linter"
    reason: str = ""

    @property
    def ran(self) -> bool:
        """Whether the contracts were actually checked this invocation."""
        return self.state == "ran"

    def coverage(self) -> DetectorCoverageStatus | None:
        """Coverage gap for a run that did not check the layer contracts.

        Returns ``None`` for ``ran`` (including a clean run with no entries) and
        for ``no_config`` — no contracts were found in any location the tool
        reads, so there is nothing whose absence could be reported.
        """
        if self.state in ("ran", "no_config"):
            return None

        if self.state == "missing_tool":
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
                tool=self.tool,
                reason="missing_dependency",
            )

        if self.state == "timeout":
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
                tool=self.tool,
                reason="timeout",
            )

        if self.state == "parse_error":
            detail = f" ({self.detail})" if self.detail else ""
            return DetectorCoverageStatus(
                detector="layer_violation",
                status="reduced",
                confidence=0.75,
                summary=(
                    "import-linter exited non-zero but its output could not be parsed "
                    f"— layer contract breaks may exist and were not reported{detail}."
                ),
                impact=_LAYER_VIOLATION_IMPACT,
                remediation=(
                    "Run `lint-imports` manually and report its output if it looks valid."
                ),
                tool=self.tool,
                reason="parse_error",
            )

        if self.state == "refused":
            reason = self.reason or "refused"
            detail = f" ({self.detail})" if self.detail else ""
            remediation = self.detail if reason == TOOL_EXECUTION_REFUSED_KIND and self.detail else _REFUSED_REMEDIATIONS.get(reason, "Run `lint-imports` manually outside the scan, then rerun.")
            return DetectorCoverageStatus(
                detector="layer_violation",
                status="reduced",
                confidence=0.75,
                summary=(
                    "import-linter refused to run rather than execute repository "
                    "code — architecture layer contracts were not checked"
                    f"{detail}."
                ),
                impact=_LAYER_VIOLATION_IMPACT,
                remediation=remediation,
                tool=self.tool,
                reason=reason,
            )

        detail = f" ({self.detail})" if self.detail else ""
        return DetectorCoverageStatus(
            detector="layer_violation",
            status="reduced",
            confidence=0.75,
            summary=(
                f"import-linter failed to execute — architecture layer contracts "
                f"were not checked{detail}."
            ),
            impact=_LAYER_VIOLATION_IMPACT,
            remediation="Verify `lint-imports` runs manually, then rerun scan.",
            tool=self.tool,
            reason="execution_error",
        )

@dataclass(frozen=True)
class ImportLinterResult:
    """Layer-violation entries plus the typed outcome of the invocation."""

    entries: list[dict]
    status: ImportLinterRunStatus
    residual_risks: tuple[str, ...] = ()

def _empty_result(
    state: ImportLinterRunState,
    detail: str = "",
    *,
    reason: str = "",
    residual_risks: tuple[str, ...] = (),
) -> ImportLinterResult:
    """Outcome with no violation entries; centralizes the empty-result shape."""
    return ImportLinterResult(
        [], ImportLinterRunStatus(state, detail, reason=reason), residual_risks
    )


def _first_line_number(lines_field: str) -> int:
    """Extract the first concrete line number from an ``(l.1, l.4)`` field."""
    match = _FIRST_LINE_NUMBER_RE.search(lines_field)
    return int(match.group(1)) if match else 0

def _make_entry(
    source_mod: str,
    target_mod: str,
    contract: str,
    line: int,
    config_dir: Path | None = None,
) -> dict:
    """Build the normalized violation entry for one importer→imported hop.

    The summary embeds the contract name, which the report supplies verbatim
    (a ``Broken contract '…'`` marker or a heading), so it is the one field
    that can still carry repository-authored text. ``safe_block`` is the
    persistence floor here: the entry is written to the state file and echoed
    in reports, and an invisible character must be neutralised at that
    boundary rather than left for a reader to execute.
    """
    source_pkg = source_mod.rsplit(".", 1)[-1] if "." in source_mod else source_mod
    return {
        "file": _module_to_file(source_mod, config_dir),
        "line": line,
        "summary": safe_block(
            f"Layer violation: {source_mod} -> {target_mod} (contract: {contract})"
        ),
        "confidence": "high",
        "source_pkg": source_pkg,
        "target_pkg": target_mod,
    }

def _is_contract_heading(lines: list[str], index: int) -> bool:
    """Whether ``lines[index]`` is a contract-name heading.

    import-linter 2.x renders a contract name as a title underlined with dashes,
    inside the ``Broken contracts`` section. A *section* heading has a rule both
    above and below it, and the summary lines ("Contracts: 1 broken.",
    "Engine cannot import UI BROKEN") are excluded explicitly so they never
    become the contract name.
    """
    text = lines[index].strip()
    if not text or _RULE_RE.match(text):
        return False
    if index + 1 >= len(lines) or not _RULE_RE.match(lines[index + 1].strip()):
        return False
    if index > 0 and _RULE_RE.match(lines[index - 1].strip()):
        return False
    if text in _NON_CONTRACT_HEADINGS or text.startswith("Analyzed "):
        return False
    if text.endswith((" BROKEN", " KEPT")):
        return False
    return True

def _parse_violations(output: str, config_dir: Path | None = None) -> list[dict]:
    """Extract violation entries from lint-imports output.

    One pass handles both report dialects, because a caller may capture either:

    * import-linter 2.x — a contract-name heading, a
      ``X is not allowed to import Y:`` header, then
      ``-   importer -> imported (l.N)`` hops.
    * import-linter 1.x — a ``Broken contract '…'`` marker followed by
      indented ``a imports b`` / ``a -> b`` lines with no line number.

    They are mutually exclusive in practice (2.x never emits the legacy marker,
    1.x never emits the ``Broken contracts`` section), but the state machine is
    driven by whichever marker appears so a hybrid capture still parses. Every
    hop is reported because each names a distinct offending file.
    """
    lines = [
        safe_block(strip_terminal_controls(raw)).rstrip()
        for raw in output.splitlines()
    ]
    entries: list[dict] = []
    contract = ""
    current_target = ""
    legacy_body = False

    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue

        legacy = _BROKEN_CONTRACT_RE.search(line)
        if legacy:
            contract = legacy.group(1)
            current_target = ""
            legacy_body = True
            continue

        header = _FORBIDDEN_HEADER_RE.match(stripped)
        if header:
            current_target = header.group("upstream")
            legacy_body = False
            continue

        if _is_contract_heading(lines, index):
            contract = stripped
            current_target = ""
            legacy_body = False
            continue

        hop = _VIOLATION_HOP_RE.match(line)
        if hop:
            entries.append(
                _make_entry(
                    hop.group("importer"),
                    hop.group("imported"),
                    contract,
                    _first_line_number(hop.group("lines")),
                    config_dir,
                )
            )
            continue

        importer_only = _VIOLATION_IMPORTER_ONLY_RE.match(line)
        if importer_only and current_target:
            entries.append(
                _make_entry(
                    importer_only.group("importer"),
                    current_target,
                    contract,
                    _first_line_number(importer_only.group("lines")),
                    config_dir,
                )
            )
            continue

        if legacy_body and contract:
            legacy_pair = _LEGACY_IMPORTS_RE.match(line) or _LEGACY_ARROW_RE.match(line)
            if legacy_pair:
                entries.append(
                    _make_entry(
                        legacy_pair.group(1),
                        legacy_pair.group(2),
                        contract,
                        0,
                        config_dir,
                    )
                )

    return entries

def detect_with_import_linter_result(path: Path) -> ImportLinterResult:
    """Run lint-imports and return violations plus a typed outcome.

    Never collapses distinct outcomes into ``None``: a clean run returns
    ``entries == []`` with status ``ran``, while a missing tool, a timeout,
    an execution failure, unparseable output — and a *refused* run, where
    the config would execute repository code — each return their own status
    so the caller can record why the contracts were not checked.

    The tool never executes with the repository as its working directory or
    leading its import path (see the module docstring): builtin-only
    configs run from an operator-owned staging directory with caching
    disabled; anything else is refused, never silently cleaned.
    """
    config_dir = _find_importlinter_root(path)
    if config_dir is None:
        logger.debug("import-linter: no .importlinter config found — not applicable")
        return _empty_result("no_config")

    config_file = _select_config_file(config_dir)
    if config_file is None:
        logger.debug("import-linter: config vanished between discovery and read")
        return _empty_result("no_config")

    config_bytes = _read_config_bytes(config_file)
    if config_bytes is None:
        return _empty_result(
            "refused",
            f"{config_file.name} could not be read",
            reason="refused_unparseable_config",
        )

    refusal = _refusal_cause(config_dir, config_file, config_bytes)
    if refusal is not None:
        reason, cause = refusal
        logger.debug("import-linter: refusing to run — %s", cause)
        return _empty_result("refused", cause, reason=reason)

    lint_imports_path = _resolve_import_linter_command(config_dir)
    if lint_imports_path is None:
        if _lint_imports_blocked_inside_scan_root(config_dir):
            cause = "lint-imports resolves to an executable inside the scanned tree"
            logger.debug("import-linter: refusing to run — %s", cause)
            return _empty_result("refused", cause, reason="refused_untrusted_tool")
        logger.debug("import-linter: lint-imports not found — not run")
        return _empty_result("missing_tool", "lint-imports is not on PATH")

    try:
        staging = tempfile.TemporaryDirectory(prefix=_STAGING_PREFIX)
    except OSError as exc:
        logger.debug("import-linter: could not create staging directory — %s", exc)
        return _empty_result("error", safe_display(str(exc), limit=_DETAIL_LIMIT))
    with staging:
        stage_dir = Path(staging.name)
        try:
            (stage_dir / _SITE_HOOK_FILENAME).write_text(
                _staging_hook_source(config_dir.resolve()), encoding="utf-8"
            )
            (stage_dir / config_file.name).write_bytes(config_bytes)
        except OSError as exc:
            logger.debug("import-linter: could not stage config — %s", exc)
            return _empty_result("error", safe_display(str(exc), limit=_DETAIL_LIMIT))

        existing_pythonpath = os.environ.get("PYTHONPATH", "")
        env = {"COLUMNS": _IMPORT_LINTER_COLUMNS, "PYTHONPATH": str(stage_dir) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")}
        if (consent_refusal := tool_execution_refusal(IMPORT_LINTER_CAPABILITIES)) is not None:
            logger.debug("import-linter: %s", consent_refusal)
            return _empty_result("refused", consent_refusal, reason=TOOL_EXECUTION_REFUSED_KIND)
        try:
            result = run_bounded(
                [lint_imports_path, str(stage_dir / config_file.name), "--no-cache"],
                capture_output=True,
                text=True,
                cwd=stage_dir,
                timeout=_IMPORT_LINTER_TIMEOUT_SECONDS,
                env=env,
                scan_root=config_dir,
            )
        except FileNotFoundError as exc:
            logger.debug("import-linter: lint-imports could not be executed — %s", exc)
            return _empty_result("missing_tool", safe_display(str(exc), limit=_DETAIL_LIMIT))
        except subprocess.TimeoutExpired:
            logger.debug(
                "import-linter: timed out after %ss", _IMPORT_LINTER_TIMEOUT_SECONDS
            )
            return _empty_result("timeout", residual_risks=_RESIDUAL_RISKS)
        except (OSError, UnsafeToolInvocationError) as exc:
            logger.debug("import-linter: execution failed — %s", exc)
            return _empty_result("error", safe_display(str(exc), limit=_DETAIL_LIMIT))

    if getattr(result, "output_truncated", False) is True or getattr(result, "stderr_truncated", False) is True or getattr(result, "truncated", False) is True:
        detail = f"lint-imports output exceeded the capture cap and was truncated (exit code {result.returncode})"
        logger.debug("import-linter: truncated output — %s", detail)
        return _empty_result("parse_error", detail, residual_risks=_RESIDUAL_RISKS)

    if result.returncode == 0:
        return _empty_result("ran", residual_risks=_RESIDUAL_RISKS)

    output = result.stdout + result.stderr
    entries = _parse_violations(output, config_dir)
    if entries:
        return ImportLinterResult(
            entries, ImportLinterRunStatus("ran"), _RESIDUAL_RISKS
        )

    detail = (
        f"exit code {result.returncode}, no output"
        if not output.strip()
        else f"exit code {result.returncode}: {safe_display(output, limit=_DETAIL_LIMIT)}"
    )
    logger.debug("import-linter: unparseable output — %s", detail)
    return _empty_result("parse_error", detail, residual_risks=_RESIDUAL_RISKS)

__all__ = [
    "ImportLinterResult",
    "ImportLinterRunState",
    "ImportLinterRunStatus",
    "detect_with_import_linter_result",
]
