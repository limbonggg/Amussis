"""Detect architectural layer violations via import-linter.

Finds import-linter config by walking up from the scan path to the first
directory holding one, stopping at `.git` boundaries. All four locations the
tool itself reads are recognised (see ``_directory_has_importlinter_config``):
`setup.cfg` and `.importlinter` (INI), `pyproject.toml` and `importlinter.toml`
(TOML; `[tool.importlinter]`, plus flat config in the latter). A config file
passed explicitly on the command line, or one in a non-standard path such as
this repo's `.github/importlinter.ini`, is not discovered.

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

import logging
import os
import re
import shutil
import subprocess  # nosec B404
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from amussis.base.discovery.paths import is_within
from amussis.base.process_runner import (
    BoundedCompletedProcess,
    UnsafeToolInvocationError,
    run_bounded,
)
from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND, tool_execution_refusal
from amussis.base.output.terminal import safe_block, safe_display, strip_terminal_controls
from amussis.languages._framework.base.types import DetectorCoverageStatus
from amussis.languages.python.detectors.import_linter_adapter_helpers import (
    _IMPORT_LINTER_TIMEOUT_SECONDS,
    _directory_has_importlinter_config,
    _execution_error_coverage,
    _ini_config_hazard,
    _ini_has_importlinter_section,
    _missing_tool_coverage,
    _parse_error_coverage,
    _refused_coverage,
    _startup_hook_hazard,
    _timeout_coverage,
    _toml_config_hazard,
)
from amussis.languages.python.detectors.import_linter_toml import (
    toml_has_importlinter_section,
)

logger = logging.getLogger(__name__)

# lint-imports interprets project contracts and imports the project's
# packages; screening/staging already refuse configs executing repo code.
IMPORT_LINTER_CAPABILITIES = ("reads_project_config", "executes_project_tool")

_DETAIL_LIMIT = 160

_IMPORT_LINTER_COLUMNS = "10000"

_STAGING_PREFIX = "amussis-import-linter-"

_SITE_HOOK_FILENAME = "sitecustomize.py"

_RESIDUAL_RISKS = (
    "grimp walks package directories with followlinks=True (read-only: "
    "outside-tree modules may appear in the graph; a symlink loop surfaces "
    "as a timeout, never as execution)",
    "a root package that is also installed in the tool's environment "
    "resolves to the installed copy rather than the scanned tree",
)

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

ImportLinterRunState = Literal[
    "ran",
    "no_config",
    "missing_tool",
    "timeout",
    "error",
    "parse_error",
    "refused",
]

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


def _out_of_tree_path_entry(entry: str, root: Path) -> str | None:
    if not entry or entry == ".":
        return None
    candidate = Path(entry)
    if not candidate.is_absolute():
        return None
    try:
        resolved_entry = candidate.resolve()
    except OSError:
        return None
    if is_within(resolved_entry, root):
        return None
    return str(candidate)


def _out_of_tree_path_entries(root: Path) -> list[str]:
    entries: list[str] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        candidate = _out_of_tree_path_entry(entry, root)
        if candidate is not None:
            entries.append(candidate)
    return entries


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
    entries = _out_of_tree_path_entries(root)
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


def _first_recognized_ini_config(config_dir: Path) -> Path | None:
    for filename in ("setup.cfg", ".importlinter"):
        candidate = config_dir / filename
        if candidate.is_file() and _ini_has_importlinter_section(candidate):
            return candidate
    return None


def _first_recognized_toml_config(config_dir: Path) -> Path | None:
    for filename in ("pyproject.toml", "importlinter.toml"):
        candidate = config_dir / filename
        if candidate.is_file() and toml_has_importlinter_section(candidate):
            return candidate
    return None


def _select_config_file(config_dir: Path) -> Path | None:
    """The config file ``lint-imports`` would read, in its own precedence.

    The tool tries its INI reader (``setup.cfg``, then ``.importlinter``)
    before its TOML reader (``pyproject.toml``, then ``importlinter.toml``),
    skipping files without a recognized section. A bare ``.importlinter`` or
    ``importlinter.toml`` is selected last: presence alone counts as config
    (see ``_directory_has_importlinter_config``), and the tool reports the
    missing section itself.
    """
    selected = _first_recognized_ini_config(config_dir)
    if selected is None:
        selected = _first_recognized_toml_config(config_dir)
    if selected is not None:
        return selected
    for filename in (".importlinter", "importlinter.toml"):
        candidate = config_dir / filename
        if candidate.is_file():
            return candidate
    return None


def _read_config_bytes(file_path: Path) -> bytes | None:
    """Single read of a config file: ``None`` when it cannot be read."""
    try:
        return file_path.read_bytes()
    except OSError:
        return None


def _config_hazard(config_file: Path, text: str) -> tuple[str, str] | None:
    """Dispatch to the INI or TOML hazard check, as the tool's readers do."""
    if config_file.suffix == ".toml":
        return _toml_config_hazard(text, config_file.name)
    return _ini_config_hazard(text, config_file.name)


_SIBLING_CONFIG_FILENAMES = (
    "setup.cfg",
    ".importlinter",
    "pyproject.toml",
    "importlinter.toml",
)


def _selected_config_hazard(
    selected_file: Path, selected_raw: bytes
) -> tuple[str, str] | None:
    try:
        selected_text = selected_raw.decode("utf-8")
    except UnicodeDecodeError:
        return (
            "refused_unparseable_config",
            f"{selected_file.name} is not valid UTF-8",
        )
    return _config_hazard(selected_file, selected_text)


def _read_config_hazard(candidate: Path) -> tuple[str, str] | None:
    raw = _read_config_bytes(candidate)
    if raw is None:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return _config_hazard(candidate, text)


def _sibling_config_hazard(
    config_dir: Path, selected_file: Path
) -> tuple[str, str] | None:
    for filename in _SIBLING_CONFIG_FILENAMES:
        candidate = config_dir / filename
        if candidate == selected_file or not candidate.is_file():
            continue
        hazard = _read_config_hazard(candidate)
        if hazard is not None:
            return hazard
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
    hazard = _selected_config_hazard(selected_file, selected_raw)
    if hazard is not None:
        return hazard
    hazard = _sibling_config_hazard(config_dir, selected_file)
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
            return _missing_tool_coverage(self.tool)
        if self.state == "timeout":
            return _timeout_coverage(self.tool)
        if self.state == "parse_error":
            return _parse_error_coverage(self.tool, self.detail)
        if self.state == "refused":
            return _refused_coverage(self.tool, self.detail, self.reason)
        return _execution_error_coverage(self.tool, self.detail)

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
    hop: tuple[str, str, str, int], config_dir: Path | None = None
) -> dict:
    """Build the normalized violation entry for one importer→imported hop.

    The summary embeds the contract name, which the report supplies verbatim
    (a ``Broken contract '…'`` marker or a heading), so it is the one field
    that can still carry repository-authored text. ``safe_block`` is the
    persistence floor here: the entry is written to the state file and echoed
    in reports, and an invisible character must be neutralised at that
    boundary rather than left for a reader to execute.
    """
    source_mod, target_mod, contract, line = hop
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

@dataclass
class _ViolationParseState:
    contract: str = ""
    current_target: str = ""
    legacy_body: bool = False


def _has_rule_above(lines: list[str], index: int) -> bool:
    if index == 0:
        return False
    return bool(_RULE_RE.match(lines[index - 1].strip()))


def _has_rule_below(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    return bool(_RULE_RE.match(lines[index + 1].strip()))


def _is_contract_heading_text(text: str) -> bool:
    if text in _NON_CONTRACT_HEADINGS:
        return False
    if text.startswith("Analyzed "):
        return False
    return not text.endswith((" BROKEN", " KEPT"))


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
    if _has_rule_above(lines, index):
        return False
    if not _has_rule_below(lines, index):
        return False
    return _is_contract_heading_text(text)


def _apply_report_marker(
    lines: list[str], index: int, state: _ViolationParseState
) -> bool:
    line = lines[index]
    legacy = _BROKEN_CONTRACT_RE.search(line)
    if legacy:
        state.contract = legacy.group(1)
        state.current_target = ""
        state.legacy_body = True
        return True
    header = _FORBIDDEN_HEADER_RE.match(line.strip())
    if header:
        state.current_target = header.group("upstream")
        state.legacy_body = False
        return True
    if _is_contract_heading(lines, index):
        state.contract = line.strip()
        state.current_target = ""
        state.legacy_body = False
        return True
    return False


def _legacy_violation_entry(
    line: str, state: _ViolationParseState, config_dir: Path | None
) -> dict | None:
    if not state.legacy_body or not state.contract:
        return None
    legacy_pair = _LEGACY_IMPORTS_RE.match(line) or _LEGACY_ARROW_RE.match(line)
    if legacy_pair is None:
        return None
    return _make_entry(
        (legacy_pair.group(1), legacy_pair.group(2), state.contract, 0),
        config_dir,
    )


def _violation_entry(
    line: str, state: _ViolationParseState, config_dir: Path | None
) -> dict | None:
    hop = _VIOLATION_HOP_RE.match(line)
    if hop:
        return _make_entry(
            (
                hop.group("importer"),
                hop.group("imported"),
                state.contract,
                _first_line_number(hop.group("lines")),
            ),
            config_dir,
        )
    importer_only = _VIOLATION_IMPORTER_ONLY_RE.match(line)
    if importer_only and state.current_target:
        return _make_entry(
            (
                importer_only.group("importer"),
                state.current_target,
                state.contract,
                _first_line_number(importer_only.group("lines")),
            ),
            config_dir,
        )
    return _legacy_violation_entry(line, state, config_dir)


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
    state = _ViolationParseState()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        if _apply_report_marker(lines, index, state):
            continue
        entry = _violation_entry(line, state, config_dir)
        if entry is not None:
            entries.append(entry)
    return entries


@dataclass(frozen=True)
class _PreparedRun:
    config_dir: Path
    config_file: Path
    config_bytes: bytes
    lint_imports_path: str


def _resolve_tool_or_refusal(config_dir: Path) -> str | ImportLinterResult:
    lint_imports_path = _resolve_import_linter_command(config_dir)
    if lint_imports_path is not None:
        return lint_imports_path
    if _lint_imports_blocked_inside_scan_root(config_dir):
        cause = "lint-imports resolves to an executable inside the scanned tree"
        logger.debug("import-linter: refusing to run — %s", cause)
        return _empty_result("refused", cause, reason="refused_untrusted_tool")
    logger.debug("import-linter: lint-imports not found — not run")
    return _empty_result("missing_tool", "lint-imports is not on PATH")


def _prepare_run(path: Path) -> _PreparedRun | ImportLinterResult:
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

    lint_imports_path = _resolve_tool_or_refusal(config_dir)
    if isinstance(lint_imports_path, ImportLinterResult):
        return lint_imports_path
    return _PreparedRun(config_dir, config_file, config_bytes, lint_imports_path)


def _stage_config(stage_dir: Path, prepared: _PreparedRun) -> None:
    (stage_dir / _SITE_HOOK_FILENAME).write_text(
        _staging_hook_source(prepared.config_dir.resolve()), encoding="utf-8"
    )
    (stage_dir / prepared.config_file.name).write_bytes(prepared.config_bytes)


def _staging_env(stage_dir: Path) -> dict[str, str]:
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    return {
        "COLUMNS": _IMPORT_LINTER_COLUMNS,
        "PYTHONPATH": str(stage_dir)
        + (os.pathsep + existing_pythonpath if existing_pythonpath else ""),
    }


def _execute_in_staging(
    prepared: _PreparedRun, stage_dir: Path
) -> BoundedCompletedProcess[str] | ImportLinterResult:
    try:
        _stage_config(stage_dir, prepared)
    except OSError as exc:
        logger.debug("import-linter: could not stage config — %s", exc)
        return _empty_result("error", safe_display(str(exc), limit=_DETAIL_LIMIT))

    env = _staging_env(stage_dir)
    if (consent_refusal := tool_execution_refusal(IMPORT_LINTER_CAPABILITIES)) is not None:
        logger.debug("import-linter: %s", consent_refusal)
        return _empty_result("refused", consent_refusal, reason=TOOL_EXECUTION_REFUSED_KIND)
    try:
        return run_bounded(
            [
                prepared.lint_imports_path,
                str(stage_dir / prepared.config_file.name),
                "--no-cache",
            ],
            capture_output=True,
            text=True,
            cwd=stage_dir,
            timeout=_IMPORT_LINTER_TIMEOUT_SECONDS,
            env=env,
            scan_root=prepared.config_dir,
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


def _output_was_truncated(result: object) -> bool:
    return (
        getattr(result, "output_truncated", False) is True
        or getattr(result, "stderr_truncated", False) is True
        or getattr(result, "truncated", False) is True
    )


def _interpret_run_result(
    result: BoundedCompletedProcess[str], config_dir: Path
) -> ImportLinterResult:
    if _output_was_truncated(result):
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


def _run_prepared(prepared: _PreparedRun) -> ImportLinterResult:
    try:
        staging = tempfile.TemporaryDirectory(prefix=_STAGING_PREFIX)
    except OSError as exc:
        logger.debug("import-linter: could not create staging directory — %s", exc)
        return _empty_result("error", safe_display(str(exc), limit=_DETAIL_LIMIT))
    with staging:
        stage_dir = Path(staging.name)
        outcome = _execute_in_staging(prepared, stage_dir)
    if isinstance(outcome, ImportLinterResult):
        return outcome
    return _interpret_run_result(outcome, prepared.config_dir)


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
    prepared = _prepare_run(path)
    if isinstance(prepared, ImportLinterResult):
        return prepared
    return _run_prepared(prepared)

__all__ = [
    "ImportLinterResult",
    "ImportLinterRunState",
    "ImportLinterRunStatus",
    "detect_with_import_linter_result",
]
