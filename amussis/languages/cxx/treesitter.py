"""Compilation-aware Tree-sitter phases for the existing C/C++ plugin."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.engine.contracts.issues import Issue
from amussis.languages._framework import treesitter
from amussis.languages._framework.base.types import (
    DetectorPhase,
    LangRuntimeContract,
)
from amussis.languages._framework.treesitter import (
    C_SPEC,
    CPP_SPEC,
    TreeSitterLangSpec,
)
from amussis.languages._framework.treesitter.phases import (
    make_ast_smells_phase,
    make_cohesion_phase,
)
from amussis.languages.cxx.compile_commands import (
    CompileCommand,
    load_compile_commands,
)
from amussis.languages.cxx.extractors import CXX_SOURCE_EXTENSIONS

logger = logging.getLogger(__name__)

_CPP_DRIVER = re.compile(r"(?:^|-)(?:g\+\+|c\+\+|clang\+\+)(?:-\d+(?:\.\d+)*)?$")
_WRAPPERS = {"ccache", "sccache", "distcc"}
_LANGUAGES = {
    "c": "c",
    "c-header": "c",
    "cpp-output": "c",
    "c++": "cpp",
    "c++-header": "cpp",
    "c++-cpp-output": "cpp",
}
_OPTION_VALUES = {
    "-o",
    "-I",
    "-isystem",
    "-iquote",
    "-include",
    "-imacros",
    "-isysroot",
    "--sysroot",
    "-MF",
    "-MT",
    "-MQ",
    "-Xclang",
    "-target",
    "--target",
    "-arch",
    "-D",
    "-U",
}


def _command_path(value: str, directory: Path) -> str:
    path = Path(value.strip('"'))
    return os.path.normcase(str((directory / path).resolve()))


@dataclass
class _CommandLanguageState:
    language: str = "none"
    input_language: str | None = None
    msvc_global: str | None = None
    msvc_input: str | None = None
    default: str = "cpp"


def _driver_name(tokens: list[str]) -> str:
    drivers = iter(tokens)
    driver = Path(next(drivers, "").strip('"')).name.lower().removesuffix(".exe")
    while driver in _WRAPPERS:
        driver = Path(next(drivers, "").strip('"')).name.lower().removesuffix(".exe")
    return driver


def _default_language(command: CompileCommand, driver: str) -> str:
    if Path(command.source).suffix != ".c" or _CPP_DRIVER.search(driver):
        return "cpp"
    return "c"


def _apply_x_option(
    token: str, args: Iterator[str], state: _CommandLanguageState
) -> bool:
    if token == "-x":
        state.language = next(args, "none")
        return True
    if token.startswith("-x"):
        state.language = token[2:]
        return True
    return False


def _apply_msvc_global(token: str, state: _CommandLanguageState) -> bool:
    if token not in {"/TC", "-TC", "/TP", "-TP"}:
        return False
    state.msvc_global = "c" if token.endswith("C") else "cpp"
    return True


def _apply_msvc_input(
    token: str,
    args: Iterator[str],
    command: CompileCommand,
    source: str,
    state: _CommandLanguageState,
) -> bool:
    if not token.startswith(("/Tc", "-Tc", "/Tp", "-Tp")):
        return False
    target = token[3:] or next(args, "")
    if target and _command_path(target, command.directory) == source:
        state.msvc_input = "c" if token[2] == "c" else "cpp"
    return True


def _skip_option_value(
    token: str, args: Iterator[str]
) -> bool:
    if token in _OPTION_VALUES:
        next(args, None)
        return True
    return False


def _apply_driver_mode(
    token: str, command: CompileCommand, state: _CommandLanguageState
) -> bool:
    if not token.startswith("--driver-mode="):
        return False
    mode = token.partition("=")[2]
    if mode == "g++":
        state.default = "cpp"
    elif mode in {"gcc", "cl", "cpp"}:
        state.default = "c" if Path(command.source).suffix == ".c" else "cpp"
    return True


def _apply_positional_argument(
    token: str,
    command: CompileCommand,
    source: str,
    state: _CommandLanguageState,
) -> None:
    positional = not token.startswith(("-", "/")) or Path(token).is_absolute()
    if positional and _command_path(token, command.directory) == source:
        state.input_language = state.language


def _process_command_token(
    token: str,
    args: Iterator[str],
    command: CompileCommand,
    source: str,
    state: _CommandLanguageState,
) -> bool:
    if token == "--":
        if any(_command_path(arg, command.directory) == source for arg in args):
            state.input_language = state.language
        return False
    if _apply_x_option(token, args, state):
        return True
    if _apply_msvc_global(token, state):
        return True
    if _apply_msvc_input(token, args, command, source, state):
        return True
    if _skip_option_value(token, args):
        return True
    if _apply_driver_mode(token, command, state):
        return True
    _apply_positional_argument(token, command, source, state)
    return True


def _command_language(command: CompileCommand) -> str:
    """Interpret input language, not the language-standard warning option."""
    tokens = command.arguments
    driver = _driver_name(tokens)
    source = os.path.normcase(command.source)
    state = _CommandLanguageState(
        default=_default_language(command, driver)
    )
    args = iter(tokens[1:])
    for token in args:
        if not _process_command_token(token, args, command, source, state):
            break
    selected = (
        state.input_language
        if state.input_language is not None
        else state.language
    )
    return state.msvc_input or state.msvc_global or _LANGUAGES.get(selected, state.default)


def _compilation_specs(path: Path) -> tuple[dict[str, TreeSitterLangSpec], set[str]]:
    languages: dict[str, set[str]] = {}
    for command in load_compile_commands(path):
        if Path(command.source).suffix not in CXX_SOURCE_EXTENSIONS:
            continue
        languages.setdefault(os.path.normcase(command.source), set()).add(
            _command_language(command)
        )
    conflicts = {file for file, modes in languages.items() if len(modes) > 1}
    specs = {
        file: CPP_SPEC if "cpp" in modes else C_SPEC
        for file, modes in languages.items()
    }
    return specs, conflicts


def _compilation_aware_phase(factory: Callable[..., DetectorPhase]) -> DetectorPhase:
    base = factory(CPP_SPEC)

    def run(
        path: Path, lang: LangRuntimeContract
    ) -> tuple[list[Issue], dict[str, int]]:
        specs, conflicts = _compilation_specs(path)

        def select(filepath: str) -> TreeSitterLangSpec:
            file = os.path.normcase(resolve_path(filepath))
            if file in conflicts:
                logger.warning(
                    "Conflicting C/C++ compile languages for %s; retaining C++ parsing. "
                    "%s findings represent only that context and have low confidence.",
                    file,
                    base.label,
                )
            fallback = C_SPEC if Path(filepath).suffix == ".c" else CPP_SPEC
            return specs.get(file, fallback)

        issues, potentials = factory(CPP_SPEC, spec_for_file=select).run(path, lang)
        for issue in issues:
            if os.path.normcase(resolve_path(issue["file"])) in conflicts:
                issue["confidence"] = "low"
                issue["detail"]["compilation_languages"] = ["c", "cpp"]
        return issues, potentials

    return DetectorPhase(
        base.label,
        run,
        slow=base.slow,
        detector_ids=base.detector_ids,
    )


def make_cxx_treesitter_phases() -> list[DetectorPhase]:
    """Reuse shared AST phases with scan-local compilation context."""
    if not treesitter.is_available():
        return []
    return [
        _compilation_aware_phase(factory)
        for factory in (make_ast_smells_phase, make_cohesion_phase)
    ]
