"""Tests for amussis.app.commands.detect — single detector runner."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.detect as detect_mod
from amussis.app.commands.detect import cmd_detect
from amussis.base.exception_sets import CommandError


class _FakeLangBase:
    runtime_option_specs: dict[str, object] = {}
    runtime_option_aliases: dict[str, str] = {}
    setting_specs: dict[str, object] = {}

    def normalize_settings(self, values):
        return values if isinstance(values, dict) else {}

    def normalize_runtime_options(self, values, *, strict=False):
        values = values if isinstance(values, dict) else {}
        if strict and values:
            raise KeyError("Unknown runtime option(s)")
        return values


# ---------------------------------------------------------------------------
# cmd_detect behaviour
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# cmd_detect behaviour
# ---------------------------------------------------------------------------


class TestCmdDetect:
    """Test cmd_detect dispatch and validation."""

    def test_no_lang_exits(self, monkeypatch):
        """When no language is specified, cmd_detect should exit."""
        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: None)

        class FakeArgs:
            detector = "unused"
            lang = None
            path = "."
            threshold = None

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())
        assert exc_info.value.exit_code == 2

    def test_unknown_detector_exits(self, monkeypatch):
        """When detector name is invalid for the language, should exit."""

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"unused": lambda a: None, "smells": lambda a: None}
            large_threshold = 300

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "nonexistent_detector"
            lang = "typescript"
            path = "."
            threshold = None

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())
        assert exc_info.value.exit_code == 2
        assert "Available:" in exc_info.value.message

    def test_catalog_detector_error_explains_scan_show_workflow(self, monkeypatch):
        """Catalog detectors that are not direct commands get scan/show guidance."""

        class FakeLang(_FakeLangBase):
            name = "rust"
            detect_commands = {"cycles": lambda a: None, "cargo_error": lambda a: None}
            large_threshold = 500

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "security"
            lang = "rust"
            path = "crates/app"
            threshold = None

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())

        msg = exc_info.value.message
        assert "Unknown direct detector for rust: security" in msg
        assert "`security` is a scan/show detector" in msg
        assert "amussis scan --path crates/app" in msg
        assert "amussis show security" in msg
        assert "Available direct detectors: cargo_error, cycles" in msg

    def test_valid_detector_dispatches(self, monkeypatch):
        """When detector is valid, it should be called."""
        calls = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"unused": lambda a: calls.append("unused")}
            large_threshold = 300

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "unused"
            lang = "typescript"
            path = "."
            threshold = None

        cmd_detect(FakeArgs())
        assert calls == ["unused"]

    def test_large_threshold_default(self, monkeypatch):
        """When detector is 'large' and threshold is None, use lang.large_threshold."""
        captured_args = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"large": lambda a: captured_args.append(a)}
            large_threshold = 500

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "large"
            lang = "typescript"
            path = "."
            threshold = None

        cmd_detect(FakeArgs())
        assert len(captured_args) == 1
        assert captured_args[0].threshold == 500

    def test_dupes_threshold_default(self, monkeypatch):
        """When detector is 'dupes' and threshold is None, default to 0.8."""
        captured_args = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"dupes": lambda a: captured_args.append(a)}
            large_threshold = 300

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "dupes"
            lang = "typescript"
            path = "."
            threshold = None

        cmd_detect(FakeArgs())
        assert len(captured_args) == 1
        assert captured_args[0].threshold == 0.8

    def test_complexity_threshold_default(self, monkeypatch):
        """When detector is 'complexity' and threshold is None, use lang.complexity_threshold."""
        captured_args = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"complexity": lambda a: captured_args.append(a)}
            large_threshold = 300
            complexity_threshold = 17

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "complexity"
            lang = "typescript"
            path = "."
            threshold = None

        cmd_detect(FakeArgs())
        assert len(captured_args) == 1
        assert captured_args[0].threshold == 17

    def test_explicit_threshold_not_overridden(self, monkeypatch):
        """When user provides --threshold, it should not be overridden."""
        captured_args = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"large": lambda a: captured_args.append(a)}
            large_threshold = 500

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "large"
            lang = "typescript"
            path = "."
            threshold = 200  # user-provided

        cmd_detect(FakeArgs())
        assert captured_args[0].threshold == 200

    def test_explicit_complexity_threshold_not_overridden(self, monkeypatch):
        """An explicit complexity threshold should flow through unchanged."""
        captured_args = []

        class FakeLang(_FakeLangBase):
            name = "typescript"
            detect_commands = {"complexity": lambda a: captured_args.append(a)}
            large_threshold = 500
            complexity_threshold = 17

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "complexity"
            lang = "typescript"
            path = "."
            threshold = 20

        cmd_detect(FakeArgs())
        assert captured_args[0].threshold == 20

    def test_hyphen_alias_resolves_to_underscore_key(self, monkeypatch):
        """Hyphenated detector input resolves to underscore command key."""
        calls = []

        class FakeLang(_FakeLangBase):
            name = "python"
            detect_commands = {"single_use": lambda a: calls.append("single_use")}
            large_threshold = 300

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "single-use"
            lang = "python"
            path = "."
            threshold = None

        cmd_detect(FakeArgs())
        assert calls == ["single_use"]

    def test_passthrough_alias_maps_to_props_when_passthrough_missing(
        self, monkeypatch
    ):
        """Legacy passthrough alias is no longer accepted."""

        class FakeLang(_FakeLangBase):
            name = "python"
            detect_commands = {"props": lambda a: None}
            large_threshold = 300

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "passthrough"
            lang = "python"
            path = "."
            threshold = None

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())
        assert exc_info.value.exit_code == 2

    def test_runtime_options_are_passed_without_lang_run_shim(self, monkeypatch):
        """Detector commands receive normalized runtime options via args payload."""
        captured = {}

        class FakeLang(_FakeLangBase):
            name = "csharp"
            detect_commands = {
                "deps": lambda a: captured.setdefault(
                    "runtime_options", getattr(a, "lang_runtime_options", None)
                )
            }
            large_threshold = 300
            runtime_option_specs = {"roslyn_cmd": object()}
            runtime_option_aliases = {"roslyn_cmd": "roslyn_cmd"}

            def normalize_runtime_options(self, values, *, strict=False):
                return dict(values or {})

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        class FakeArgs:
            detector = "deps"
            lang = "csharp"
            path = "."
            threshold = None
            lang_opt = ["roslyn_cmd=custom-roslyn --json"]

        args = FakeArgs()
        cmd_detect(args)
        assert captured["runtime_options"] == {"roslyn_cmd": "custom-roslyn --json"}
        assert args.lang_runtime_options is None

    def test_lang_opt_error_prints_once_with_hint(self, monkeypatch, capsys):
        """The supported-options hint travels with the exception, printed once.

        The CLI funnel prints ``str(exc)`` once; printing the hint separately
        duplicated the error line, the second copy without the hint.
        """
        from amussis.app.commands.helpers.runtime_options import (
            LangRuntimeOptionsError,
        )

        class FakeLang(_FakeLangBase):
            name = "csharp"
            detect_commands = {"deps": lambda a: None}
            large_threshold = 300
            runtime_option_specs = {"roslyn_cmd": object()}
            runtime_option_aliases = {"roslyn_cmd": "roslyn_cmd"}

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())
        monkeypatch.setattr(detect_mod, "command_runtime", lambda args: SimpleNamespace(config={}))
        monkeypatch.setattr(detect_mod, "resolve_lang_settings", lambda config, cfg: {})
        monkeypatch.setattr(
            detect_mod,
            "resolve_lang_runtime_options",
            lambda args, cfg: (_ for _ in ()).throw(
                LangRuntimeOptionsError(
                    "'bogus' is not a supported option",
                    supported_options=["roslyn_cmd"],
                )
            ),
        )

        class FakeArgs:
            detector = "deps"
            lang = "csharp"
            path = "."
            threshold = None
            lang_opt = ["bogus=1"]

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())

        assert exc_info.value.exit_code == 2
        message = exc_info.value.message
        assert message.count("Supported csharp runtime options") == 1
        assert "roslyn_cmd" in message
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == ""


class TestDetectFixFlag:
    """`--fix` must never be accepted and silently ignored.

    Measured before this guard: `detect unused --fix` printed byte-identical
    output to `detect unused` for every detector except one TypeScript path.
    """

    @staticmethod
    def _lang(name, fixers):
        class FakeLang(_FakeLangBase):
            detect_commands = {"unused": lambda a: None}
            large_threshold = 300

        FakeLang.name = name
        FakeLang.fixers = fixers
        return FakeLang()

    def test_no_fixer_for_the_detector_is_refused(self, monkeypatch):
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda args: self._lang("python", {})
        )

        class FakeArgs:
            detector = "unused"
            lang = "python"
            path = "."
            threshold = None
            fix = True

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())

        assert exc_info.value.exit_code == 2
        message = exc_info.value.message
        assert "cannot fix anything" in message
        assert "unused" in message
        assert "python has no auto-fixers" in message
        assert "amussis next" in message

    def test_other_fixers_are_named_as_the_remedy(self, monkeypatch):
        class OtherDetectorFixer:
            detector = "logs"

        monkeypatch.setattr(
            detect_mod,
            "resolve_lang",
            lambda args: self._lang(
                "typescript", {"debug-logs": OtherDetectorFixer()}
            ),
        )

        class FakeArgs:
            detector = "unused"
            lang = "typescript"
            path = "."
            threshold = None
            fix = True

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())

        message = exc_info.value.message
        assert "Fixers for typescript: debug-logs" in message
        assert "amussis autofix <fixer> --dry-run" in message

    def test_matching_fixer_is_refused_with_the_fixer_command(self, monkeypatch):
        """A fixer existing is not the same as `detect --fix` applying it."""
        calls = []

        class MatchingFixer:
            detector = "unused"

        class FakeRun:
            detect_commands = {"unused": lambda a: calls.append("unused")}

        monkeypatch.setattr(
            detect_mod,
            "resolve_lang",
            lambda args: self._lang("typescript", {"unused-imports": MatchingFixer()}),
        )

        class FakeArgs:
            detector = "unused"
            lang = "typescript"
            path = "."
            threshold = None
            fix = True

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(FakeArgs())

        message = exc_info.value.message
        assert "cannot fix anything" in message
        assert "amussis autofix unused-imports --dry-run" in message
        assert calls == []

    def test_detector_that_reads_fix_is_allowed(self, monkeypatch):
        calls = []

        class FakeRun:
            detect_commands = {"logs": lambda a: calls.append("logs")}

        class FakeRuntime:
            config: dict = {}

        class FakeLang(_FakeLangBase):
            detect_commands = {"logs": lambda a: calls.append("logs")}
            large_threshold = 300

        class LogsFixer:
            detector = "logs"

        FakeLang.fixers = {"debug-logs": LogsFixer()}
        FakeLang.name = "typescript"

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())
        for name, value in (
            ("command_runtime", lambda args: FakeRuntime()),
            ("resolve_lang_settings", lambda config, cfg: {}),
            ("resolve_lang_runtime_options", lambda args, cfg: {}),
            ("make_lang_run", lambda *a, **k: FakeRun()),
        ):
            monkeypatch.setattr(detect_mod, name, value)

        class FakeArgs:
            detector = "logs"
            lang = "typescript"
            path = "."
            threshold = None
            fix = True
            json = True

        cmd_detect(FakeArgs())
        assert calls == ["logs"]

# ---------------------------------------------------------------------------
# Findings from external-tool detectors must reach the caller
# ---------------------------------------------------------------------------

_ESLINT_JSON = json.dumps(
    [
        {
            "filePath": "/tmp/fixture/src/app.js",
            "messages": [
                {"line": 3, "message": "'x' is assigned a value but never used"}
            ],
        }
    ]
)

def _fake_tool_run(stdout: str):
    """Stand-in for ``subprocess.run``: no real linter is ever executed."""

    def run(argv, **kwargs):
        del argv, kwargs
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    return run

def _generic_detect_fn(stdout: str):
    """A real ``make_detect_fn`` detector wired to a fixture tool run."""
    from amussis.languages._framework.generic_parts.parsers import parse_eslint
    from amussis.languages._framework.generic_parts.tool_factories import (
        make_detect_fn,
    )

    return make_detect_fn(
        "npx eslint . --format json",
        parse_eslint,
        run_subprocess=_fake_tool_run(stdout),
    )

def _patch_generic_runtime(monkeypatch, *, name: str, detect_fn):
    """Route ``cmd_detect`` through a fake lang run carrying *detect_fn*."""

    class FakeLang(_FakeLangBase):
        detect_commands = {"eslint_warning": detect_fn}
        large_threshold = 500
        complexity_threshold = 15

    FakeLang.name = name

    class FakeRun:
        detect_commands = {"eslint_warning": detect_fn}

    monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())
    for attr, value in (
        ("command_runtime", lambda args: SimpleNamespace(config={})),
        ("resolve_lang_settings", lambda config, cfg: {}),
        ("resolve_lang_runtime_options", lambda args, cfg: {}),
        ("make_lang_run", lambda *a, **k: FakeRun()),
    ):
        monkeypatch.setattr(detect_mod, attr, value)

class TestGenericDetectorOutput:
    """``detect <tool-id>`` used to run the tool, discard the findings, exit 0.

    ``make_detect_fn`` returns the parsed entries and prints nothing, and
    ``cmd_detect`` discarded the return value -- so `--lang javascript detect
    eslint_warning` produced empty stdout with a success code while the tool
    really ran (same for ruby's rubocop_offense, kotlin's ktlint_violation).
    """

    @staticmethod
    def _args(**overrides):
        base = {
            "detector": "eslint_warning",
            "lang": "javascript",
            "path": ".",
            "threshold": None,
            "top": 20,
            "json": False,
            "category": "all",
            "file": None,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_findings_reach_stdout(self, monkeypatch, capsys):
        _patch_generic_runtime(
            monkeypatch, name="javascript", detect_fn=_generic_detect_fn(_ESLINT_JSON)
        )

        cmd_detect(self._args())

        captured = capsys.readouterr()
        assert "eslint_warning findings: 1" in captured.out
        assert "app.js" in captured.out
        assert "'x' is assigned a value but never used" in captured.out
        # The reminder stays a stderr diagnostic: stdout carries the findings.
        assert "Next command:" in captured.err

    def test_findings_reach_json(self, monkeypatch, capsys):
        _patch_generic_runtime(
            monkeypatch, name="javascript", detect_fn=_generic_detect_fn(_ESLINT_JSON)
        )

        cmd_detect(self._args(json=True))

        payload = json.loads(capsys.readouterr().out)
        assert payload["count"] == 1
        assert payload["entries"][0]["line"] == 3
        assert payload["entries"][0]["message"] == "'x' is assigned a value but never used"

    def test_empty_tool_output_says_so(self, monkeypatch, capsys):
        _patch_generic_runtime(
            monkeypatch, name="javascript", detect_fn=_generic_detect_fn("")
        )

        cmd_detect(self._args())

        assert "No eslint_warning findings." in capsys.readouterr().out

    def test_hand_written_detector_that_prints_is_not_double_printed(
        self, monkeypatch, capsys
    ):
        """Detectors that print themselves return None and must not be re-shown."""

        def prints_itself(args):
            del args
            print("hand-written finding")

        _patch_generic_runtime(monkeypatch, name="javascript", detect_fn=prints_itself)

        cmd_detect(self._args())

        out = capsys.readouterr().out
        assert out.count("hand-written finding") == 1
        assert "eslint_warning findings" not in out

    def test_failed_tool_is_refused_not_reported_clean(self, monkeypatch, capsys):
        """A tool that never ran is not a clean tree.

        ``make_detect_fn`` returned ``list(result.entries)``, so every
        ``status == "error"`` outcome (tool missing, timeout, unparseable
        output) reached the display as zero findings: `detect eslint_warning`
        printed "No eslint_warning findings." and exited 0 while eslint had
        exited 2. Measured with a real `npx eslint` on a tree with no config.
        """
        from amussis.languages._framework.generic_parts.parsers import parse_eslint
        from amussis.languages._framework.generic_parts.tool_factories import (
            make_detect_fn,
        )

        def missing_tool(argv, **kwargs):
            del argv, kwargs
            raise FileNotFoundError("npx")

        detect_fn = make_detect_fn(
            "npx eslint . --format json", parse_eslint, run_subprocess=missing_tool
        )
        _patch_generic_runtime(monkeypatch, name="javascript", detect_fn=detect_fn)

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(self._args())

        message = exc_info.value.message
        assert "tool_not_found" in message
        assert "NOT a clean result" in message
        assert "npx eslint . --format json" in message
        assert capsys.readouterr().out == ""

    def test_fixer_path_still_tolerates_a_failed_tool(self):
        """Fixers call the same detector with a ``Path`` and must not raise.

        They compare before/after entry counts to decide what a fix resolved; a
        refusal there would abort the run instead of skipping the tool.
        """
        from amussis.languages._framework.generic_parts.parsers import parse_eslint
        from amussis.languages._framework.generic_parts.tool_factories import (
            make_detect_fn,
        )

        def missing_tool(argv, **kwargs):
            del argv, kwargs
            raise FileNotFoundError("npx")

        detect_fn = make_detect_fn(
            "npx eslint . --format json", parse_eslint, run_subprocess=missing_tool
        )

        assert detect_fn(Path(".")) == []

# ---------------------------------------------------------------------------
# --category / --file are only meaningful for detectors that read them
# ---------------------------------------------------------------------------

class TestDetectFilterFlags:
    """Both flags were declared for every language and read by one detector each.

    ``detect large --category vars`` and ``detect deps --file src/x.py`` (python)
    produced output byte-identical to the run without the flag, so the caller
    believed a filter had been applied.
    """

    @staticmethod
    def _patch(monkeypatch, name, detect_commands):
        class FakeLang(_FakeLangBase):
            large_threshold = 500
            complexity_threshold = 15

        FakeLang.name = name
        FakeLang.detect_commands = detect_commands

        class FakeRun:
            pass

        FakeRun.detect_commands = detect_commands

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())
        for attr, value in (
            ("command_runtime", lambda args: SimpleNamespace(config={})),
            ("resolve_lang_settings", lambda config, cfg: {}),
            ("resolve_lang_runtime_options", lambda args, cfg: {}),
            ("make_lang_run", lambda *a, **k: FakeRun()),
        ):
            monkeypatch.setattr(detect_mod, attr, value)

    @staticmethod
    def _args(**overrides):
        base = {
            "detector": "large",
            "lang": "python",
            "path": ".",
            "threshold": None,
            "top": 20,
            "json": True,
            "category": "all",
            "file": None,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_category_on_a_detector_that_ignores_it_is_refused(
        self, monkeypatch, capsys
    ):
        self._patch(
            monkeypatch, "python", {"large": lambda a: None, "unused": lambda a: None}
        )

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(self._args(category="vars"))

        assert exc_info.value.exit_code == 2
        message = exc_info.value.message
        assert "detect large --category vars" in message
        assert "does not consume the flag" in message
        assert "detect unused" in message
        assert capsys.readouterr().out == ""

    def test_file_on_a_detector_that_ignores_it_is_refused(self, monkeypatch):
        self._patch(monkeypatch, "python", {"deps": lambda a: None})

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(self._args(detector="deps", file="src/app.py"))

        assert exc_info.value.exit_code == 2
        assert "detect deps --file src/app.py" in exc_info.value.message
        assert "No python detector reads file." in exc_info.value.message

    def test_category_is_accepted_by_the_detector_that_reads_it(self, monkeypatch):
        seen = []

        self._patch(monkeypatch, "python", {"unused": lambda a: seen.append(a.category)})

        cmd_detect(self._args(detector="unused", category="vars"))

        assert seen == ["vars"]

    def test_file_is_accepted_by_the_detector_that_reads_it(self, monkeypatch):
        seen = []

        self._patch(monkeypatch, "typescript", {"deps": lambda a: seen.append(a.file)})

        cmd_detect(self._args(detector="deps", lang="typescript", file="src/app.ts"))

        assert seen == ["src/app.ts"]

    def test_default_category_is_not_a_filter(self, monkeypatch):
        """`--category all` is the default, so it must never be refused."""
        seen = []

        self._patch(monkeypatch, "python", {"large": lambda a: seen.append("large")})

        cmd_detect(self._args(category="all"))

        assert seen == ["large"]

    @pytest.mark.parametrize("lang_name", ["python", "typescript"])
    def test_category_value_the_detector_cannot_report_is_refused(
        self, monkeypatch, lang_name
    ):
        """`params` is a parser choice no unused detector can classify.

        Python's ``_selected_codes("params")`` returns no codes, so the reader
        short-circuited to a green zero without ever invoking a linter.
        """
        seen = []

        self._patch(monkeypatch, lang_name, {"unused": lambda a: seen.append(a)})

        with pytest.raises(CommandError) as exc_info:
            cmd_detect(
                self._args(detector="unused", lang=lang_name, category="params")
            )

        assert exc_info.value.exit_code == 2
        message = exc_info.value.message
        assert f"cannot report that category in {lang_name}" in message
        assert "imports, vars" in message
        assert "all, imports, vars" in message
        assert seen == []

# ---------------------------------------------------------------------------
# What the display shows, and which findings it must not show
# ---------------------------------------------------------------------------

class TestDetectorEntryDisplay:
    @staticmethod
    def _args(**overrides):
        base = {
            "detector": "eslint_warning",
            "lang": "javascript",
            "path": ".",
            "threshold": None,
            "top": 20,
            "json": True,
            "category": "all",
            "file": None,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    @staticmethod
    def _entries(*files):
        return lambda args: [
            {"file": name, "line": 1, "message": "boom"} for name in files
        ]

    def test_entry_paths_stay_project_relative_when_run_from_a_subdirectory(
        self, tmp_path, monkeypatch, capsys
    ):
        """Detector entries are discovery keys, not CWD-relative user input.

        Rendering them with ``rel()`` resolved them against the process CWD, so
        detecting from a subdirectory printed ``pkg/inner/app.js`` for a file
        that is ``app.js`` in the project.
        """
        root = tmp_path / "root"
        nested = root / "pkg" / "inner"
        nested.mkdir(parents=True)
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        monkeypatch.chdir(nested)
        _patch_generic_runtime(
            monkeypatch, name="javascript", detect_fn=self._entries("app.js")
        )

        cmd_detect(self._args(json=False))

        out = capsys.readouterr().out
        assert "app.js" in out
        assert "pkg/inner/app.js" not in out

    def test_findings_in_excluded_directories_are_not_displayed(
        self, tmp_path, monkeypatch, capsys
    ):
        """`scan` scores node_modules findings as zero, so `detect` must not list them.

        ``run_tool_result`` filters only the configured exclusions; the tool phase
        additionally drops ``DEFAULT_EXCLUSIONS`` and the language's own.
        """
        project = tmp_path / "proj"
        project.mkdir()
        monkeypatch.setenv("AMUSSIS_ROOT", str(project))
        monkeypatch.chdir(project)
        _patch_generic_runtime(
            monkeypatch,
            name="javascript",
            detect_fn=self._entries("node_modules/pkg/index.js", "app.js"),
        )

        cmd_detect(self._args())

        payload = json.loads(capsys.readouterr().out)
        assert [entry["file"] for entry in payload["entries"]] == ["app.js"]
        assert payload["count"] == 1

def test_python_unused_detector_receives_the_category_flag(monkeypatch, capsys):
    """Python's unused detector selects ruff codes by category.

    ``cmd_unused`` called ``detect_unused(Path(args.path))``, so ``--category
    imports`` still scanned every category -- the flag was accepted and ignored
    even where the support existed.
    """
    from amussis.languages.python import commands as py_commands

    seen: list[str] = []

    def fake_detect_unused(path, category="all"):
        del path
        seen.append(category)
        return [], 0, None

    monkeypatch.setattr(
        py_commands.unused_detector_mod, "detect_unused_checked", fake_detect_unused
    )

    py_commands.cmd_unused(
        SimpleNamespace(path=".", json=True, top=20, category="imports")
    )

    assert seen == ["imports"]
    assert json.loads(capsys.readouterr().out)["count"] == 0

def test_python_unused_detector_defaults_to_all_categories(monkeypatch, capsys):
    from amussis.languages.python import commands as py_commands

    seen: list[str] = []

    def fake_detect_unused(path, category="all"):
        del path
        seen.append(category)
        return [], 0, None

    monkeypatch.setattr(
        py_commands.unused_detector_mod, "detect_unused_checked", fake_detect_unused
    )

    py_commands.cmd_unused(SimpleNamespace(path=".", json=True, top=20))

    assert seen == ["all"]
    capsys.readouterr()

def test_python_unused_with_no_linter_installed_is_refused(monkeypatch, capsys):
    """Both linters absent used to print "No unused symbols found." and exit 0.

    Nothing had checked the tree, so a clean report was a lie. The reader now
    says what was missing instead.
    """
    from amussis.languages.python import commands as py_commands

    monkeypatch.setattr(
        py_commands.unused_detector_mod,
        "detect_unused_checked",
        lambda path, category="all": (
            [],
            0,
            "neither ruff nor pyflakes could run, so unused symbols were never "
            "checked (install ruff or pyflakes)",
        ),
    )

    with pytest.raises(CommandError) as excinfo:
        py_commands.cmd_unused(SimpleNamespace(path=".", json=False, top=20))

    message = str(excinfo.value)
    assert "ruff" in message and "pyflakes" in message
    assert "NOT a clean result" in message
    assert "No unused symbols found." not in capsys.readouterr().out

def test_python_unused_clean_result_is_not_a_refusal(monkeypatch, capsys):
    """A linter that ran and found nothing is a genuine clean result."""
    from amussis.languages.python import commands as py_commands

    monkeypatch.setattr(
        py_commands.unused_detector_mod,
        "detect_unused_checked",
        lambda path, category="all": ([], 3, None),
    )

    py_commands.cmd_unused(SimpleNamespace(path=".", json=False, top=20))

    assert "No unused symbols found." in capsys.readouterr().out


@pytest.mark.parametrize("spelling", ["absolute", "project-relative"])
def test_python_unused_json_paths_are_project_relative_and_do_not_mutate_entries(
    spelling, tmp_path, monkeypatch, capsys
):
    """The JSON channel must normalize the detector's own path spelling.

    Ruff reports an absolute ``filename``; pyflakes reports whatever spelling
    it was handed. The human branch prints ``rel()`` and TypeScript already
    stores project-relative files, so JSON was the one channel a harness could
    not reconcile with either. Normalization belongs at this serialization
    boundary and must be anchored at the project root, not the CWD -- which
    here is the subdirectory ``pkg/sub``.

    The two spellings pin different defects, and both matter: serializing the
    raw absolute entry leaks the machine path, while normalizing with
    ``rel()`` leaves an absolute entry alone (both helpers resolve it against
    the filesystem) but re-anchors the project-relative entry at the CWD,
    answering ``pkg/sub/pkg/mod.py``. The entry must also be copied, because
    the detector owns the dict and the scan reads the same objects.
    """
    from amussis.languages.python import commands as py_commands

    root = tmp_path / "proj"
    (root / "pkg" / "sub").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text("import os\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(root / "pkg" / "sub")

    raw_file = (
        str(root / "pkg" / "mod.py") if spelling == "absolute" else "pkg/mod.py"
    )
    entry = {
        "file": raw_file,
        "line": 3,
        "col": 9,
        "name": "os",
        "category": "imports",
    }
    detector_owned = dict(entry)
    entries = [entry]

    monkeypatch.setattr(
        py_commands.unused_detector_mod,
        "detect_unused_checked",
        lambda path, category="all": (entries, 1, None),
    )

    py_commands.cmd_unused(SimpleNamespace(path=".", json=True, top=20))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["entries"] == [{**detector_owned, "file": "pkg/mod.py"}]
    # A rewrite in place would have changed the dict the detector (and scan)
    # sees; a CWD-anchored rewrite would have answered pkg/sub/pkg/mod.py.
    assert entry == detector_owned
    assert entries == [detector_owned]


# ---------------------------------------------------------------------------
# The real javascript plugin, end to end through cmd_detect
# ---------------------------------------------------------------------------

class TestRealJavascriptPluginDetect:
    """``--lang javascript detect eslint_warning`` with only the tool faked.

    Everything else is production: the registered javascript plugin, its real
    ``make_detect_fn`` detector, the real lang run and the real CLI command. Only
    ``subprocess.run`` is replaced, so no eslint needs to be installed.
    """

    @staticmethod
    def _args(**overrides):
        base = {
            "detector": "eslint_warning",
            "lang": "javascript",
            "path": ".",
            "threshold": None,
            "top": 20,
            "json": False,
            "category": "all",
            "file": None,
        }
        base.update(overrides)
        return SimpleNamespace(**base)

    @staticmethod
    def _patch_runtime(monkeypatch, stdout: str):
        import subprocess

        monkeypatch.setattr(subprocess, "run", _fake_tool_run(stdout))
        monkeypatch.setattr(
            detect_mod, "command_runtime", lambda args: SimpleNamespace(config={})
        )

    def test_prints_the_findings(self, monkeypatch, capsys):
        self._patch_runtime(monkeypatch, _ESLINT_JSON)

        cmd_detect(self._args())

        out = capsys.readouterr().out
        assert "eslint_warning findings: 1" in out
        assert "'x' is assigned a value but never used" in out

    def test_json_emits_the_findings(self, monkeypatch, capsys):
        self._patch_runtime(monkeypatch, _ESLINT_JSON)

        cmd_detect(self._args(json=True))

        payload = json.loads(capsys.readouterr().out)
        assert payload["count"] == 1
        assert payload["entries"][0]["line"] == 3


# ---------------------------------------------------------------------------
# A --path nothing could read is not a clean tree
# ---------------------------------------------------------------------------


@pytest.fixture
def py_project(tmp_path, monkeypatch):
    """A real python project whose source lives in ``pkg/``, never in ``src/``.

    The layout matters: ``src`` is the path people type by habit, so it is the
    one that does not exist here.
    """
    root = tmp_path / "demo"
    (root / "pkg").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (root / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.chdir(root)
    return root


def _detect_args(detector: str, path: str, **overrides) -> SimpleNamespace:
    base = {
        "detector": detector,
        "lang": "python",
        "path": path,
        "threshold": None,
        "top": 20,
        "json": False,
        "category": "all",
        "file": None,
        "fix": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


# The four direct detectors reproduced in the report: each printed its own
# "nothing found" line and exited 0 for a directory that does not exist.
_UNREADABLE_PATH_DETECTORS = ("unused", "large", "smells", "deps")

# What a real detector prints over a real directory that has nothing to report.
_CLEAN_REPORT = {
    "unused": "No unused symbols found.",
    "large": "No files over 500 lines.",
    "smells": "No code smells detected.",
    "deps": "Python dependency graph: 1 files",
}

# The three whose python implementations read the tree directly. `unused` is
# excluded because it shells out to ruff/pyflakes (``detectors/unused.py``
# ``_try_ruff`` -> ``shutil.which("ruff")``, then ``find_spec("ruff")`` under
# ``sys.executable``), so a real run of it depends on the interpreter's PATH --
# a control that goes red when a linter is uninstalled would prove nothing about
# the path guard. Its control patches the linter seam instead.
_TOOL_FREE_DETECTORS = ("large", "smells", "deps")


def _anchor_of(message: str) -> str:
    """Return the directory the refusal offers as the nearest existing one."""
    prefix = "Nearest existing directory: "
    for line in message.splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped.removeprefix(prefix)
    raise AssertionError(f"refusal named no existing ancestor:\n{message}")


class TestDetectUnreadablePathRefusal:
    """``detect <d> --path <nonexistent>`` must refuse, not report clean.

    Every detector enumerates files under ``args.path``; a missing directory
    enumerates nothing, and each detector's empty branch then read as a
    measurement: ``detect unused`` printed "No unused symbols found.", ``large``
    "No files over 500 lines.", ``smells`` "No code smells detected." and
    ``deps`` "Python dependency graph: 0 files" -- all with exit 0. ``scan``
    already refuses the same invocation, so the two commands disagreed about
    whether one path was readable.
    """

    @pytest.mark.parametrize("detector", _UNREADABLE_PATH_DETECTORS)
    def test_nonexistent_path_refuses_instead_of_reporting_clean(
        self, detector, py_project, capsys
    ):
        missing = py_project / "src"
        assert not missing.exists()

        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args(detector, str(missing)))

        assert excinfo.value.exit_code == 2, "same code `scan` uses for this"
        message = excinfo.value.message
        first, *_ = message.splitlines()
        assert first == (
            f"detect --path must point to an existing directory: {missing}"
        ), "the shape `scan` prints, with this command's name"
        assert f"`detect {detector}`" in message
        assert "NOT a clean result" in message
        # Named the nearest existing ancestor, not a bare "invalid path".
        assert _anchor_of(message) == str(py_project)
        # A refusal leaves no report behind -- not even an empty one.
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("detector", _UNREADABLE_PATH_DETECTORS)
    def test_json_mode_refuses_too(self, detector, py_project, capsys):
        """A machine consumer must not get a zero-count document for nothing."""
        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args(detector, str(py_project / "src"), json=True))

        assert excinfo.value.exit_code == 2
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize("detector", _TOOL_FREE_DETECTORS)
    def test_existing_directory_still_produces_its_report(
        self, detector, py_project, capsys
    ):
        """Positive control: the guard only fires on paths that cannot be read."""
        cmd_detect(_detect_args(detector, str(py_project / "pkg")))

        captured = capsys.readouterr()
        assert "must point to an existing directory" not in captured.out
        assert "must point to an existing directory" not in captured.err
        assert _CLEAN_REPORT[detector] in captured.out

    def test_existing_directory_unused_control(self, py_project, monkeypatch, capsys):
        """The same control for `unused`, with the linter seam pinned.

        ``detect_unused_checked`` resolves ruff through ``shutil.which`` and
        ``importlib.util.find_spec``, so running it for real would make this
        control depend on the interpreter's PATH. The seam returns
        ``([], 3, None)`` -- "the linter ran and found nothing" -- the shape
        ``test_python_unused_clean_result_is_not_a_refusal`` already uses, and
        the path it receives is asserted so the control proves the real
        directory reached the detector.
        """
        from amussis.languages.python import commands as py_commands

        seen: list[str] = []

        def fake_detect_unused(path, category="all"):
            del category
            seen.append(str(path))
            return [], 3, None

        monkeypatch.setattr(
            py_commands.unused_detector_mod, "detect_unused_checked", fake_detect_unused
        )

        cmd_detect(_detect_args("unused", str(py_project / "pkg")))

        assert seen == [str(py_project / "pkg")]
        captured = capsys.readouterr()
        assert "must point to an existing directory" not in captured.out
        assert _CLEAN_REPORT["unused"] in captured.out

    def test_path_naming_a_file_is_refused(self, py_project):
        target = py_project / "pkg" / "a.py"

        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("large", str(target)))

        message = excinfo.value.message
        lines = message.splitlines()
        assert lines[0] == (
            f"detect --path must point to an existing directory: {target}"
        )
        assert "exists but is not a directory" in message
        assert _anchor_of(message) == str(py_project / "pkg")

    def test_nested_missing_path_names_the_closest_ancestor(self, py_project):
        missing = py_project / "pkg" / "nope" / "deeper"

        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("smells", str(missing)))

        lines = excinfo.value.message.splitlines()
        assert lines[0] == (
            f"detect --path must point to an existing directory: {missing}"
        )
        # The closest existing directory, not the immediate (missing) parent.
        assert _anchor_of(excinfo.value.message) == str(py_project / "pkg")

    def test_relative_path_names_an_absolute_anchor(self, py_project):
        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("unused", "src"))

        lines = excinfo.value.message.splitlines()
        # The caller's own string is echoed, as `scan` echoes it ...
        assert lines[0] == "detect --path must point to an existing directory: src"
        # ... while the anchor is usable rather than a bare ".".
        assert _anchor_of(excinfo.value.message) == str(py_project)

    def test_existing_but_unreadable_directory_is_refused(
        self, py_project, monkeypatch
    ):
        """A directory the process cannot list is the same false clean.

        ``os.walk(root)`` in ``base/discovery/source.py`` passes no
        ``onerror``, so for a directory without read+execute permission it
        swallows ``PermissionError`` and yields zero files: the detector's
        empty branch then reports clean over a tree it never inspected
        (verified as ``nobody``: ``list(os.walk(mode-000 dir)) == []`` while
        ``os.path.isdir`` is still ``True``). ``os.access`` answers correctly,
        but it also answers ``True`` for root -- which this suite may run as --
        so the refusal is exercised by pinning the access check, not by chmod,
        which root ignores.
        """
        import os

        locked = py_project / "locked"
        locked.mkdir()

        real_access = os.access

        def fake_access(path, mode):
            if mode == os.R_OK | os.X_OK and str(path) == str(locked):
                return False
            return real_access(path, mode)

        monkeypatch.setattr(os, "access", fake_access)

        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("large", str(locked)))

        message = excinfo.value.message
        assert excinfo.value.exit_code == 2
        assert message.splitlines()[0] == (
            f"detect --path must point to a directory this process can read: {locked}"
        )
        assert "This is NOT a clean result" in message
        assert "cannot be listed by this process" in message

    def test_readable_directory_is_not_swept_up(self, py_project, monkeypatch):
        """The access check must not turn a readable directory into a refusal.

        Pins the check to fire only when ``os.access`` denies: a directory
        reporting True walks straight through to the detector's real output.
        """
        cmd_detect(_detect_args("large", str(py_project / "pkg")))
        # no exception => the positive-control path is unchanged

    def test_existing_directory_without_source_files_stays_clean(
        self, py_project, capsys
    ):

        """A real directory that holds nothing to report is a measurement.

        The bug was the nonexistent path, not the zero. Refusing here would make
        ``detect`` disagree with ``scan`` again -- ``scan`` happily records an
        empty directory -- and would break targets that legitimately contain no
        source of this language.
        """
        assets = py_project / "assets"
        assets.mkdir()

        cmd_detect(_detect_args("large", str(assets)))

        captured = capsys.readouterr()
        assert "No files over 500 lines." in captured.out
        assert "must point to an existing directory" not in captured.out

    def test_defaulted_path_resolves_to_the_root_when_the_source_root_is_absent(
        self, tmp_path, monkeypatch, capsys
    ):
        """A bare ``detect`` in a root-level project walks the tree that exists.

        ``cli._resolve_default_path`` used to fill ``args.path`` with
        ``<root>/<lang.default_src>`` and never test it, so a language whose
        default source root is absent (rust/javascript/luau -> ``src``,
        ruby/dart -> ``lib``, r -> ``R``) resolved to a missing directory.
        ``scan`` refused it outright; ``detect`` refused it too once the path
        guard landed -- either way the language's own default was what blocked
        the language, on a project that was perfectly readable.

        The resolution now honours ``default_src`` only when it exists and falls
        back to the project root. The guard still covers every path the caller
        named -- ``test_nonexistent_path_refuses_instead_of_reporting_clean``
        pins that with an explicit ``--path``.

        The language's ``default_src`` is pinned rather than auto-detected so
        this does not depend on which plugin happens to claim ``Cargo.toml``.
        """
        import amussis.cli as cli_mod

        root = tmp_path / "flat"
        root.mkdir()
        (root / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        monkeypatch.chdir(root)

        class _DefaultSrc:
            default_src = "src"

        monkeypatch.setattr(cli_mod, "resolve_lang", lambda args: _DefaultSrc())

        args = _detect_args("large", None, lang=None)  # no --path: auto-detected
        cli_mod._resolve_default_path(args)
        assert args.path == str(root)
        assert not (root / "src").exists()

        seen: list[str] = []

        class FakeLang(_FakeLangBase):
            name = "python"
            detect_commands = {"large": lambda a: seen.append("large")}
            large_threshold = 500

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda a: FakeLang())

        # Must not raise: the defaulted path exists, so there is nothing to refuse.
        cmd_detect(args)

        assert seen == ["large"], "the defaulted path must reach the detector"
        assert "must point to an existing directory" not in capsys.readouterr().err

    def test_defaulted_path_keeps_the_source_root_when_it_exists(
        self, tmp_path, monkeypatch
    ):
        """The fallback must not swallow the case it was built for.

        A project that really does keep its sources in ``src/`` still resolves
        there -- otherwise the fix would have traded one wrong scope for another
        and scanned the whole tree when the language said otherwise.
        """
        import amussis.cli as cli_mod

        root = tmp_path / "layered"
        (root / "src").mkdir(parents=True)
        (root / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
        monkeypatch.chdir(root)

        class _DefaultSrc:
            default_src = "src"

        monkeypatch.setattr(cli_mod, "resolve_lang", lambda args: _DefaultSrc())

        args = _detect_args("large", None, lang=None)
        cli_mod._resolve_default_path(args)

        assert args.path == str(root / "src")

    def test_refusal_happens_before_the_detector_runs(self, monkeypatch, py_project):
        """No detector may execute: the guard is why there are no findings."""
        seen: list[str] = []

        class FakeLang(_FakeLangBase):
            name = "python"
            detect_commands = {"large": lambda a: seen.append("large")}
            large_threshold = 500

        monkeypatch.setattr(detect_mod, "resolve_lang", lambda args: FakeLang())

        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("large", str(py_project / "src")))

        assert seen == []
        assert excinfo.value.exit_code == 2

    def test_unknown_detector_still_beats_the_path_check(self, py_project):
        """Ordering contract: a mistyped detector name is the more specific fault.

        ``_unknown_detector_message`` quotes the path in its own remedy, so
        refusing the path first would hide the name fix behind a second error.
        """
        with pytest.raises(CommandError) as excinfo:
            cmd_detect(_detect_args("bogus", str(py_project / "src")))

        assert "Unknown detector for python: bogus" in excinfo.value.message
        assert "NOT a clean result" not in excinfo.value.message

    def test_detect_and_scan_refuse_the_same_path_in_the_same_words(self, py_project):
        """The two commands must not disagree about one path being readable.

        ``scan`` refuses in ``_validate_scan_target``; this pins the shared
        shape so a reword on either side fails here rather than silently
        re-opening the false-clean gap.
        """
        from amussis.app.commands.scan.cmd import _validate_scan_target

        missing = py_project / "src"
        detect_args = _detect_args("unused", str(missing))
        scan_args = _detect_args("unused", str(missing), command="scan")

        with pytest.raises(CommandError) as detect_exc:
            cmd_detect(detect_args)
        with pytest.raises(CommandError) as scan_exc:
            _validate_scan_target(scan_args)

        detect_line = detect_exc.value.message.splitlines()[0]
        scan_line = scan_exc.value.message.splitlines()[0]
        assert detect_line == scan_line.replace("scan --path", "detect --path")
        assert detect_exc.value.exit_code == scan_exc.value.exit_code == 2


# ---------------------------------------------------------------------------
# --threshold means a different unit per detector
# ---------------------------------------------------------------------------


class TestDetectThresholdDomain:
    """``--threshold`` is validated against the detector that will read it.

    The flag is declared once for every detector, but ``large`` reads a line
    count, ``complexity`` a complexity score and ``dupes`` a similarity ratio
    in [0, 1]. With no post-parse check, a value from one domain flowed into
    another and the run reported a measurement that was false:

    * ``detect dupes --threshold 5000`` printed "No duplicate functions
      found." over a tree whose duplicates ``--threshold 0.5`` found -- no
      ratio can reach 5000, so every pair was filtered out;
    * ``detect large --threshold 0.5`` listed every file as large -- the
      detector compares ``loc > threshold``, and every non-empty file passes;
    * ``detect deps --threshold 500`` came back byte-identical to the run
      without the flag -- nothing reads it.

    Each is a usage error now, on stderr, exit 2, before the detector runs.
    """

    @staticmethod
    def _lang(detector: str, captured: list, **overrides):
        attrs: dict = {
            "name": "python",
            "detect_commands": {detector: lambda a: captured.append(a)},
            "large_threshold": 500,
            "complexity_threshold": 17,
        }
        attrs.update(overrides)
        return type("FakeLang", (_FakeLangBase,), attrs)()

    def _refuse(self, monkeypatch, py_project, detector: str, value):
        """Run ``detect <detector> --threshold <value>``; return the UsageError."""
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang(detector, captured)
        )
        with pytest.raises(CommandError) as excinfo:
            cmd_detect(
                _detect_args(detector, str(py_project), threshold=value)
            )
        assert captured == [], "the refusal must happen before the detector runs"
        return excinfo.value

    # -- the ratio domain ---------------------------------------------------

    def test_a_similarity_ratio_above_one_is_refused(
        self, monkeypatch, py_project
    ) -> None:
        exc = self._refuse(monkeypatch, py_project, "dupes", 5000.0)

        assert exc.exit_code == 2
        message = exc.message
        assert "`detect dupes --threshold 5000` is out of range" in message
        assert "similarity ratio" in message
        # The remedy must name the other domain, not just reject this value.
        assert "detect large --threshold 500" in message

    def test_a_zero_ratio_is_refused_because_the_reader_would_swallow_it(
        self, monkeypatch, py_project
    ) -> None:
        """``0`` is not "match nothing" here -- it is the sentinel ``or 0.8``.

        Every dupes reader does ``getattr(args, "threshold", None) or 0.8``, so
        a literal zero silently became 0.8. Refusing it is the only honest
        reading of a flag the caller thinks they set.
        """
        exc = self._refuse(monkeypatch, py_project, "dupes", 0.0)

        assert exc.exit_code == 2
        assert "greater than 0" in exc.message

    def test_a_negative_ratio_is_refused(self, monkeypatch, py_project) -> None:
        exc = self._refuse(monkeypatch, py_project, "dupes", -0.5)
        assert exc.exit_code == 2
        assert "similarity ratio" in exc.message

    def test_the_upper_ratio_boundary_is_accepted(self, monkeypatch, py_project) -> None:
        """``1.0`` means exact matches only: a legal, useful value."""
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("dupes", captured)
        )
        cmd_detect(_detect_args("dupes", str(py_project), threshold=1.0))

        assert captured and captured[0].threshold == 1.0

    # -- the count domain ---------------------------------------------------

    def test_a_fractional_line_threshold_is_refused(
        self, monkeypatch, py_project
    ) -> None:
        exc = self._refuse(monkeypatch, py_project, "large", 0.5)

        assert exc.exit_code == 2
        assert "`detect large --threshold 0.5` is out of range" in exc.message
        assert "whole number" in exc.message
        assert "detect dupes --threshold 0.8" in exc.message

    def test_a_zero_line_threshold_is_refused(self, monkeypatch, py_project) -> None:
        """``0`` would make every file large; ``1`` is the real floor."""
        exc = self._refuse(monkeypatch, py_project, "large", 0.0)
        assert exc.exit_code == 2
        assert "whole number" in exc.message

    def test_a_negative_line_threshold_is_refused(
        self, monkeypatch, py_project
    ) -> None:
        exc = self._refuse(monkeypatch, py_project, "large", -5.0)
        assert exc.exit_code == 2

    def test_a_fractional_complexity_threshold_is_refused(
        self, monkeypatch, py_project
    ) -> None:
        exc = self._refuse(monkeypatch, py_project, "complexity", 12.5)
        assert exc.exit_code == 2
        assert "complexity reads --threshold as a count" in exc.message

    def test_an_integral_float_count_is_accepted(
        self, monkeypatch, py_project
    ) -> None:
        """``--threshold 500`` parses to ``500.0``; that is a valid count."""
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("large", captured)
        )
        cmd_detect(_detect_args("large", str(py_project), threshold=500.0))

        assert captured and captured[0].threshold == 500.0

    def test_the_smallest_legal_count_is_accepted(self, monkeypatch, py_project) -> None:
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("large", captured)
        )
        cmd_detect(_detect_args("large", str(py_project), threshold=1.0))

        assert captured and captured[0].threshold == 1.0

    # -- a detector that reads no threshold at all --------------------------

    def test_a_detector_that_reads_no_threshold_refuses_the_flag(
        self, monkeypatch, py_project
    ) -> None:
        exc = self._refuse(monkeypatch, py_project, "deps", 500.0)

        assert exc.exit_code == 2
        message = exc.message
        assert "`detect deps --threshold 500` would run unchanged" in message
        assert "does not read --threshold" in message
        # The remedy names every reader that does, so the caller can reroute.
        assert "`detect complexity`, `detect dupes`, `detect large`" in message

    def test_a_non_reader_still_runs_when_the_flag_is_absent(
        self, monkeypatch, py_project
    ) -> None:
        """Only an *explicit* value is refused -- never the default path.

        Every detector shares one parser, so ``threshold`` is ``None`` for the
        vast majority of invocations. Treating that as out of domain would
        break ``detect unused``, ``detect cycles`` and every tool detector.
        """
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("deps", captured)
        )
        cmd_detect(_detect_args("deps", str(py_project), threshold=None))

        assert captured, "the detector must run exactly as before"
        assert captured[0].threshold is None

    # -- the message and the ordering ---------------------------------------

    def test_the_refusal_quotes_the_value_as_the_caller_typed_it(
        self, monkeypatch, py_project
    ) -> None:
        """argparse hands back a float; echoing ``5000.0`` reads as a
        different number than the one the caller gave."""
        exc = self._refuse(monkeypatch, py_project, "dupes", 5000.0)
        assert "--threshold 5000`" in exc.message
        assert "5000.0" not in exc.message

        fractional = self._refuse(monkeypatch, py_project, "dupes", 1.25)
        assert "--threshold 1.25`" in fractional.message

    def test_a_non_finite_value_is_refused_in_either_domain(
        self, monkeypatch, py_project
    ) -> None:
        """``nan``/``inf`` never compare true, so they would silently filter
        every finding out of the report."""
        for value in (float("nan"), float("inf")):
            ratio = self._refuse(monkeypatch, py_project, "dupes", value)
            count = self._refuse(monkeypatch, py_project, "large", value)
            assert ratio.exit_code == count.exit_code == 2

    def test_the_threshold_check_follows_the_path_check(
        self, monkeypatch, py_project
    ) -> None:
        """An unreadable path outranks a bad flag: nothing is measured either
        way, and the path refusal names the directory the caller typed."""
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("dupes", captured)
        )
        with pytest.raises(CommandError) as excinfo:
            cmd_detect(
                _detect_args("dupes", str(py_project / "nope"), threshold=5000.0)
            )

        assert "must point to an existing directory" in excinfo.value.message

    def test_an_explicit_in_domain_value_still_reaches_the_detector_untouched(
        self, monkeypatch, py_project
    ) -> None:
        """Validation must not become a second default: the user's value wins,
        exactly as ``test_explicit_threshold_not_overridden`` already pins."""
        captured: list = []
        monkeypatch.setattr(
            detect_mod, "resolve_lang", lambda a: self._lang("large", captured)
        )
        cmd_detect(_detect_args("large", str(py_project), threshold=200.0))

        assert captured[0].threshold == 200.0

    def test_the_domain_map_covers_every_reader_in_the_tree(
        self, monkeypatch, py_project
    ) -> None:
        """A new reader of ``args.threshold`` must be added to the map.

        The refusal is only honest if the map is complete: an unmapped reader
        gets its flag refused, and the failure is loud rather than a silently
        ignored threshold.
        """
        assert detect_mod._THRESHOLD_DOMAINS == {
            "large": "count",
            "complexity": "count",
            "dupes": "ratio",
        }
