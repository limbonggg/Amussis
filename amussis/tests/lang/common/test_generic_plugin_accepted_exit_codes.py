"""Shipped generic tool specs declare and honor accepted nonzero exit codes."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from amussis.base.exception_sets import CommandError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages import get_lang
from amussis.languages._framework.generic_parts import tool_runner as tool_runner_mod


class _Case(NamedTuple):
    language: str
    phase_label: str
    detector_id: str
    output: str
    accepted_codes: tuple[int, ...]
    probe_codes: tuple[int, ...]
    rejected_code: int


def _json(payload: object) -> str:
    return json.dumps(payload)


_CASES = (
    _Case(
        "javascript",
        "ESLint",
        "eslint_warning",
        _json(
            [
                {
                    "filePath": "src/sample.js",
                    "messages": [{"line": 1, "message": "problem"}],
                }
            ]
        ),
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "ruby",
        "rubocop",
        "rubocop_offense",
        _json(
            {
                "files": [
                    {
                        "path": "src/sample.rb",
                        "offenses": [
                            {"location": {"line": 1}, "message": "problem"}
                        ],
                    }
                ]
            }
        ),
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "php",
        "phpstan",
        "phpstan_error",
        _json(
            {
                "files": {
                    "src/sample.php": {
                        "messages": [{"line": 1, "message": "problem"}]
                    }
                }
            }
        ),
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "scss",
        "stylelint",
        "stylelint_issue",
        "src/sample.scss:1:1: problem\n",
        (0, 2),
        (2,),
        1,
    ),
    _Case(
        "swift",
        "swiftlint",
        "swiftlint_violation",
        _json([{"file": "src/sample.swift", "line": 1, "reason": "problem"}]),
        (0, 2),
        (2,),
        1,
    ),
    _Case(
        "kotlin",
        "ktlint",
        "ktlint_violation",
        _json(
            [
                {
                    "file": "src/sample.kt",
                    "errors": [
                        {
                            "line": 1,
                            "column": 1,
                            "message": "problem",
                            "rule": "standard:rule",
                        }
                    ],
                }
            ]
        ),
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "lua",
        "luacheck",
        "luacheck_warning",
        "src/sample.lua:1:1: problem\n",
        (0, 1, 2),
        (1, 2),
        4,
    ),
    _Case(
        "luau",
        "selene",
        "selene_warning",
        "src/sample.luau:1:1: problem\n",
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "perl",
        "perlcritic",
        "perlcritic_violation",
        "src/sample.pl:1:1:problem\n",
        (0, 2),
        (2,),
        1,
    ),
    _Case(
        "elixir",
        "mix credo",
        "credo_issue",
        _json(
            {
                "issues": [
                    {
                        "filename": "src/sample.ex",
                        "line_no": 1,
                        "category": "warning",
                        "message": "problem",
                    }
                ]
            }
        ),
        tuple(range(128)),
        (1, 64, 127),
        128,
    ),
    _Case(
        "erlang",
        "dialyzer",
        "dialyzer_warning",
        "src/sample.erl:1: problem\n",
        (0, 2),
        (2,),
        1,
    ),
    _Case(
        "java",
        "pmd",
        "pmd_violation",
        "src/sample.java:1: problem\n",
        (0, 4),
        (4,),
        1,
    ),
    _Case(
        "r",
        "lintr",
        "lintr_lint",
        "src/sample.R:1:1: warning: [linter] problem\n",
        (0, 31),
        (31,),
        1,
    ),
    _Case(
        "r",
        "air",
        "air_format",
        "Would reformat: src/sample.R\n",
        (0, 1),
        (1,),
        2,
    ),
    _Case(
        "r",
        "jarl",
        "jarl_lint",
        _json(
            {
                "diagnostics": [
                    {
                        "message": {
                            "name": "any_is_na",
                            "body": "problem",
                            "suggestion": None,
                        },
                        "filename": "src/sample.R",
                        "location": {"row": 1, "column": 0},
                    }
                ],
                "errors": [],
            }
        ),
        (0, 1),
        (1,),
        2,
    ),
)


_DIRECT_ARGV_CASES = tuple(
    case for case in _CASES if case.language in {"erlang", "java", "lua", "perl"}
)


def _lang_stub() -> SimpleNamespace:
    return SimpleNamespace(
        detector_coverage={},
        coverage_warnings=[],
        exclusions=(),
        zone_map=None,
        zone_rules=None,
        file_finder=None,
        runtime_cache={},
    )


def _install_runner(
    monkeypatch: pytest.MonkeyPatch,
    *,
    returncode: int,
    output: str,
    stderr: str = "",
    calls: list[list[str]],
) -> None:
    def fake_run(argv, **_kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv, returncode, stdout=output, stderr=stderr
        )

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    monkeypatch.setattr(
        tool_runner_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
    )


def _phase_freevar(phase, name: str):
    freevars = phase.run.__code__.co_freevars
    assert name in freevars
    cell = phase.run.__closure__[freevars.index(name)]
    return cell.cell_contents


def _declared_exit_codes(phase) -> tuple[int, ...]:
    return tuple(_phase_freevar(phase, "accepted_exit_codes") or ())


def _phase(case: _Case):
    cfg = get_lang(case.language)
    return next(phase for phase in cfg.phases if phase.label == case.phase_label)


def test_perlcritic_command_uses_gnu_compatible_verbose_format() -> None:
    case = next(case for case in _CASES if case.language == "perl")
    cmd = _phase_freevar(_phase(case), "cmd")
    assert "--verbose 1" in cmd


@pytest.mark.parametrize(
    "case",
    _DIRECT_ARGV_CASES,
    ids=lambda case: f"{case.language}:{case.detector_id}",
)
def test_builtin_tool_commands_spawn_direct_argv_and_preserve_stream_parsing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: _Case,
) -> None:
    phase = _phase(case)
    cmd = _phase_freevar(phase, "cmd")
    assert "2>&1" not in cmd
    accepted_code = case.probe_codes[-1]

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        calls: list[list[str]] = []
        _install_runner(
            monkeypatch,
            returncode=accepted_code,
            output="",
            stderr=case.output,
            calls=calls,
        )
        lang = _lang_stub()
        issues, _signals = phase.run(tmp_path, lang)

        assert calls
        argv = calls[0]
        assert argv[0] == "/usr/bin/tool"
        assert len(issues) == 1
        assert issues[0]["summary"] == "problem"

        calls = []
        _install_runner(
            monkeypatch,
            returncode=accepted_code,
            output=case.output,
            stderr="src/stderr_only.txt:99:1: stderr diagnostic\n",
            calls=calls,
        )
        lang = _lang_stub()
        issues, _signals = phase.run(tmp_path, lang)

        assert len(issues) == 1
        assert [issue["summary"] for issue in issues] == ["problem"]


@pytest.mark.parametrize(
    "case",
    _CASES,
    ids=lambda case: f"{case.language}:{case.detector_id}",
)
def test_generic_phase_declares_and_accepts_findings_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: _Case,
) -> None:
    phase = _phase(case)
    assert phase.detector_ids == (case.detector_id,)
    assert _declared_exit_codes(phase) == case.accepted_codes

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        for code in case.probe_codes:
            calls: list[list[str]] = []
            _install_runner(
                monkeypatch, returncode=code, output=case.output, calls=calls
            )
            lang = _lang_stub()
            issues, signals = phase.run(tmp_path, lang)

            assert calls
            assert issues
            assert lang.detector_coverage == {}
            assert lang.coverage_warnings == []
            assert signals.get(case.detector_id, 0) >= 0

        calls = []
        _install_runner(
            monkeypatch,
            returncode=case.rejected_code,
            output=case.output,
            calls=calls,
        )
        lang = _lang_stub()
        phase.run(tmp_path, lang)
        record = lang.detector_coverage[case.detector_id]
        assert record["status"] == "reduced"
        assert record["reason"] == "tool_failed"


@pytest.mark.parametrize(
    "case",
    [case for case in _CASES if case.language != "kotlin"],
    ids=lambda case: f"{case.language}:{case.detector_id}",
)
def test_generic_detect_command_accepts_and_rejects_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: _Case,
) -> None:
    detect = get_lang(case.language).detect_commands[case.detector_id]

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        calls: list[list[str]] = []
        _install_runner(
            monkeypatch,
            returncode=case.probe_codes[-1],
            output=case.output,
            calls=calls,
        )
        entries = detect(argparse.Namespace(path=str(tmp_path)))
        assert calls
        assert entries

        calls = []
        _install_runner(
            monkeypatch,
            returncode=case.rejected_code,
            output=case.output,
            calls=calls,
        )
        with pytest.raises(CommandError) as exc_info:
            detect(argparse.Namespace(path=str(tmp_path)))
        assert "tool_failed" in exc_info.value.message
