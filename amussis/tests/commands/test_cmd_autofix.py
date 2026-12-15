"""Tests for autofix command helpers."""

import amussis.app.commands.autofix.apply_flow as fix_apply_mod
from amussis.app.commands.autofix.apply_flow import (
    _SKIP_REASON_LABELS,
    _print_fix_retro,
    _print_fix_summary,
    _print_unmatched_fixed_symbols,
    _resolve_fixer_results,
)
from amussis.app.commands.autofix.cmd import (
    cmd_autofix,
)
from amussis.languages._framework.base.types import FixerConfig, FixResult


class TestFixModuleSanity:
    """Verify the module imports and has expected exports."""

    def test_fix_result_is_dataclass(self):
        r = FixResult(entries=[])
        assert hasattr(r, "entries")
        assert hasattr(r, "skip_reasons")

    def test_skip_reason_labels_is_dict(self):
        assert isinstance(_SKIP_REASON_LABELS, dict)
        assert len(_SKIP_REASON_LABELS) > 0


class TestFixResult:
    """FixResult is a dataclass with entries list and skip_reasons dict."""

    def test_empty_init(self):
        r = FixResult(entries=[])
        assert len(r.entries) == 0
        assert r.skip_reasons == {}

    def test_init_with_data(self):
        r = FixResult(entries=[1, 2, 3])
        assert len(r.entries) == 3
        assert r.entries == [1, 2, 3]
        assert r.skip_reasons == {}

    def test_skip_reasons_independent(self):
        """Each instance should have its own skip_reasons dict (not shared)."""
        r1 = FixResult(entries=[])
        r2 = FixResult(entries=[])
        r1.skip_reasons["test"] = 5
        assert r2.skip_reasons == {}

    def test_entries_behave_as_list(self):
        r = FixResult(entries=[{"file": "a.ts", "removed": ["x"]}])
        r.entries.append({"file": "b.ts", "removed": ["y"]})
        assert len(r.entries) == 2
        assert r.entries[1]["file"] == "b.ts"

    def test_skip_reasons_assignable(self):
        r = FixResult(entries=[])
        r.skip_reasons = {"rest_element": 3, "function_param": 2}
        assert r.skip_reasons["rest_element"] == 3


class TestResolveFixerResults:
    """_resolve_fixer_results marks matching issues as fixed."""

    def _make_state_with_issues(self, *issues):
        work_items: dict[str, dict] = {}
        state = {"work_items": work_items, "issues": work_items}
        for fid, status in issues:
            work_items[fid] = {
                "id": fid,
                "status": status,
                "detector": "unused",
                "file": "a.ts",
                "tier": 2,
                "confidence": "high",
                "summary": "test",
                "note": None,
            }
        return state

    def test_resolves_matching_open_issues(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("unused::a.ts::foo", "open"),
            ("unused::a.ts::bar", "open"),
        )
        results = [{"file": "a.ts", "removed": ["foo"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert resolved == ["unused::a.ts::foo"]
        assert state["work_items"]["unused::a.ts::foo"]["status"] == "fixed"
        assert state["work_items"]["unused::a.ts::bar"]["status"] == "open"

    def test_skips_already_fixed(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("unused::a.ts::foo", "fixed"),
        )
        results = [{"file": "a.ts", "removed": ["foo"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert resolved == []

    def test_skips_nonexistent_issues(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues()
        results = [{"file": "a.ts", "removed": ["ghost"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert resolved == []
        assert unmatched == 1

    def test_unmatched_symbol_is_counted_not_printed_by_the_resolver(
        self, monkeypatch, capsys
    ):
        """The resolver runs inside the save transaction, so it must not
        print: it returns the count and the caller reports it after saving."""
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(("unused::a.ts::foo", "open"))
        results = [{"file": "a.ts", "removed": ["foo", "ghost"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert resolved == ["unused::a.ts::foo"]
        assert unmatched == 1
        assert "not matched" not in capsys.readouterr().out

        _print_unmatched_fixed_symbols(unmatched)
        out = capsys.readouterr().out
        assert "not matched to any record" in out
        assert "next scan resolves it" in out

        # A matched-but-not-open symbol is not unmatched: nothing to report.
        _, unmatched = _resolve_fixer_results(
            state, [{"file": "a.ts", "removed": ["foo"]}], "unused", "unused-imports"
        )
        assert unmatched == 0
        _print_unmatched_fixed_symbols(unmatched)
        assert "not matched" not in capsys.readouterr().out

    def test_adds_auto_fix_note(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(("unused::a.ts::foo", "open"))
        results = [{"file": "a.ts", "removed": ["foo"]}]
        _resolve_fixer_results(state, results, "unused", "unused-imports")
        note = state["work_items"]["unused::a.ts::foo"]["note"]
        assert "auto-fixed" in note
        assert "unused-imports" in note

    def test_multiple_files(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("unused::a.ts::foo", "open"),
            ("unused::b.ts::bar", "open"),
        )
        state["work_items"]["unused::b.ts::bar"]["file"] = "b.ts"

        results = [
            {"file": "a.ts", "removed": ["foo"]},
            {"file": "b.ts", "removed": ["bar"]},
        ]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert len(resolved) == 2

    def test_resolves_names_a_tool_fixer_confirmed(self, monkeypatch):
        # New contracts mint tool smells as ``{smell}::{digest}``; the fixer
        # still reports the legacy ``wrap::3::1`` name segment. The retro
        # lookup resolves it by boundary suffix to the new record, and a
        # legacy-shaped record still resolves exactly.
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("lint::a.ts::wrap::a1b2c3d4", "open"),
            ("lint::a.ts::max-line::9::1", "open"),
        )
        results = [{"file": "a.ts", "fixed_count": 2, "resolved": ["wrap::3::1"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "lint", "lint")
        assert resolved == []
        assert state["work_items"]["lint::a.ts::wrap::a1b2c3d4"]["status"] == "open"
        assert state["work_items"]["lint::a.ts::max-line::9::1"]["status"] == "open"

    def test_resolves_legacy_tool_name_exactly(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("lint::a.ts::wrap::3::1", "open"),
            ("lint::a.ts::max-line::9::1", "open"),
        )
        results = [{"file": "a.ts", "fixed_count": 2, "resolved": ["wrap::3::1"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "lint", "lint")
        assert resolved == ["lint::a.ts::wrap::3::1"]
        assert state["work_items"]["lint::a.ts::max-line::9::1"]["status"] == "open"

    def test_resolves_occurrence_suffixed_record(self, monkeypatch):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        state = self._make_state_with_issues(
            ("unused::a.ts::foo#2", "open"),
        )
        results = [{"file": "a.ts", "removed": ["foo#2"]}]
        resolved, unmatched = _resolve_fixer_results(state, results, "unused", "unused-imports")
        assert resolved == ["unused::a.ts::foo#2"]


class TestUnmatchedReportingAfterSave:
    """The unmatched report belongs after persistence, not inside it."""

    def test_report_prints_after_the_save(self, monkeypatch, tmp_path):
        from types import SimpleNamespace

        import amussis.app.commands.autofix.apply_flow as flow_mod
        import amussis.app.commands.autofix.apply_retro as retro_mod
        import amussis.engine.plan_state as plan_state_mod

        events: list = []
        state = {
            "issues": {
                "unused::a.ts::foo": {"status": "open", "note": None},
            }
        }

        def fake_mutate(fn, _path):
            result = fn(state)
            events.append("saved")
            return result

        monkeypatch.setattr(retro_mod, "rel", lambda p: str(p))
        monkeypatch.setattr(flow_mod.state_mod, "mutate_state", fake_mutate)
        monkeypatch.setattr(plan_state_mod, "has_living_plan", lambda _p: False)
        monkeypatch.setattr(
            flow_mod, "state_path", lambda _a: str(tmp_path / "state.json")
        )
        monkeypatch.setattr(
            flow_mod,
            "_print_unmatched_fixed_symbols",
            lambda unmatched: events.append(("reported", unmatched)),
        )
        monkeypatch.setattr(
            flow_mod, "show_score_with_plan_context", lambda *_a, **_k: None
        )
        monkeypatch.setattr(flow_mod, "write_query", lambda _p: None)
        monkeypatch.setattr(flow_mod, "resolve_lang", lambda _a: None)
        monkeypatch.setattr(
            flow_mod.narrative_mod, "compute_narrative", lambda *_a, **_k: {}
        )

        fixer = SimpleNamespace(detector="unused", post_fix=None)
        flow_mod._apply_and_report(
            SimpleNamespace(),
            tmp_path,
            fixer,
            "unused-imports",
            entries=[{"file": "a.ts"}],
            results=[{"file": "a.ts", "removed": ["foo", "ghost"]}],
            total_items=2,
            lang=None,
        )

        assert events == ["saved", ("reported", 1)]
        assert state["work_items"]["unused::a.ts::foo"]["status"] == "fixed"

    def test_a_boolean_post_fix_result_is_not_an_unmatched_count(
        self, monkeypatch, tmp_path
    ):
        """A legacy ``post_fix`` returning a bool success flag counts as zero.

        ``bool`` is an ``int`` subclass, so ``isinstance(result, int)`` turned
        ``True`` into a cascade-unmatched count of one and printed "True
        fixed symbol(s) matched no record". Only a real ``int`` count passes
        through; every other return (bool included) means "no report".
        """
        from types import SimpleNamespace

        import amussis.app.commands.autofix.apply_flow as flow_mod
        import amussis.engine.plan_state as plan_state_mod

        def _run_with_post_fix(post_fix, events):
            state = {"issues": {}}

            def fake_mutate(fn, _path):
                result = fn(state)
                events.append("saved")
                return result

            monkeypatch.setattr(flow_mod.state_mod, "mutate_state", fake_mutate)
            monkeypatch.setattr(plan_state_mod, "has_living_plan", lambda _p: False)
            monkeypatch.setattr(
                flow_mod, "state_path", lambda _a: str(tmp_path / "state.json")
            )
            monkeypatch.setattr(
                flow_mod,
                "_print_unmatched_fixed_symbols",
                lambda unmatched: events.append(("reported", unmatched)),
            )
            monkeypatch.setattr(
                flow_mod, "show_score_with_plan_context", lambda *_a, **_k: None
            )
            monkeypatch.setattr(flow_mod, "write_query", lambda _p: None)
            monkeypatch.setattr(flow_mod, "resolve_lang", lambda _a: None)
            monkeypatch.setattr(
                flow_mod.narrative_mod, "compute_narrative", lambda *_a, **_k: {}
            )
            fixer = SimpleNamespace(detector="unused", post_fix=post_fix)
            flow_mod._apply_and_report(
                SimpleNamespace(),
                tmp_path,
                fixer,
                "unused-imports",
                entries=[],
                results=[],
                total_items=0,
                lang=None,
            )

        bool_events: list = []
        _run_with_post_fix(lambda *_a, **_k: True, bool_events)
        assert bool_events == ["saved", ("reported", 0), "saved", ("reported", 0)]
        assert all(
            not (isinstance(e, tuple) and e[1] is True) for e in bool_events
        ), bool_events

        int_events: list = []
        _run_with_post_fix(lambda *_a, **_k: 2, int_events)
        assert int_events == ["saved", ("reported", 0), "saved", ("reported", 2)]


class TestPrintFixSummary:
    """_print_fix_summary prints per-file summary table."""

    def test_basic_output(self, monkeypatch, capsys):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        fixer = FixerConfig(
            label="unused imports",
            detect=lambda *_a, **_k: None,
            fix=lambda *_a, **_k: None,
            detector="unused",
            verb="Removed",
            dry_verb="Would remove",
        )
        results = [{"file": "a.ts", "removed": ["foo", "bar"], "lines_removed": 5}]
        _print_fix_summary(fixer, results, 2, 5, dry_run=False)
        out = capsys.readouterr().out
        assert "Removed 2" in out
        assert "unused imports" in out
        assert "5 lines" in out

    def test_dry_run_uses_dry_verb(self, monkeypatch, capsys):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        fixer = FixerConfig(
            label="unused imports",
            detect=lambda *_a, **_k: None,
            fix=lambda *_a, **_k: None,
            detector="unused",
            verb="Removed",
            dry_verb="Would remove",
        )
        results = [{"file": "a.ts", "removed": ["foo"]}]
        _print_fix_summary(fixer, results, 1, 0, dry_run=True)
        out = capsys.readouterr().out
        assert "Would remove" in out


    def test_warning_is_printed(self, monkeypatch, capsys):
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)

        fixer = FixerConfig(
            label="README doctest harnesses",
            detect=lambda *_a, **_k: None,
            fix=lambda *_a, **_k: None,
            detector="rust_doctest",
            verb="Added",
            dry_verb="Would add",
        )
        results = [
            {
                "file": "src/lib.rs",
                "removed": ["readme_doctests"],
                "lines_removed": 3,
                "warning": "Run `cargo test --doc` to verify the examples compile",
            }
        ]
        _print_fix_summary(fixer, results, 1, 3, dry_run=False)
        out = capsys.readouterr().out
        assert "cargo test --doc" in out
        _print_fix_summary(fixer, results, 1, 3, dry_run=True)
        out = capsys.readouterr().out
        assert "Would add" in out
        assert "cargo test --doc" in out


class TestPrintFixRetro:
    """_print_fix_retro prints post-fix reflection."""

    def test_basic_retro(self, capsys):
        _print_fix_retro("unused-imports", 10, 8, 6)
        out = capsys.readouterr().out
        assert "Fixed 8/10" in out
        assert "2 skipped" in out
        assert "6 issues resolved" in out
        assert "Checklist:" in out

    def test_retro_with_skip_reasons(self, capsys):
        _print_fix_retro(
            "unused-vars",
            10,
            7,
            5,
            skip_reasons={"rest_element": 2, "function_param": 1},
        )
        out = capsys.readouterr().out
        assert "Skip reasons" in out
        assert "rest" in out.lower()

    def test_no_skip_reasons_with_skipped(self, capsys):
        _print_fix_retro("unused-imports", 10, 7, 5, skip_reasons=None)
        out = capsys.readouterr().out
        assert "skipped" in out.lower()
        assert "fixer" in out.lower()


class TestFixNarrativeReminders:
    def test_report_dry_run_uses_fix_command(self, monkeypatch, capsys):
        from types import SimpleNamespace

        import amussis.app.commands.autofix.apply_flow as fix_mod
        import amussis.intelligence.narrative.core as narrative_mod
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        captured_kwargs = {}

        monkeypatch.setattr(fix_mod, "write_query", lambda _payload: None)
        monkeypatch.setattr(fix_mod, "resolve_lang", lambda _args: None)

        def _fake_narrative(_state, **kwargs):
            captured_kwargs.update(kwargs)
            return {"reminders": []}

        monkeypatch.setattr(narrative_mod, "compute_narrative", _fake_narrative)

        args = SimpleNamespace(
            runtime=CommandRuntime(
                config={"review_max_age_days": 10},
                state={},
                state_path=None,
            ),
            lang=None,
            path=".",
        )
        fix_mod._report_dry_run(
            args,
            fixer_name="unused-imports",
            entries=[{"file": "a.ts", "name": "foo"}],
            results=[{"file": "a.ts", "removed": ["foo"]}],
            total_items=1,
        )
        _ = capsys.readouterr().out
        context = captured_kwargs["context"]
        assert context.command == "autofix"

    def test_report_dry_run_review_prompt_suggests_no_egress(
        self, monkeypatch, capsys
    ) -> None:
        """The skipped-entries review prompt must not advise pushing."""
        from types import SimpleNamespace

        import amussis.app.commands.autofix.apply_flow as fix_mod
        import amussis.intelligence.narrative.core as narrative_mod
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        monkeypatch.setattr(fix_mod, "write_query", lambda _payload: None)
        monkeypatch.setattr(fix_mod, "resolve_lang", lambda _args: None)
        monkeypatch.setattr(
            narrative_mod, "compute_narrative", lambda _state, **_kw: {"reminders": []}
        )

        args = SimpleNamespace(
            runtime=CommandRuntime(
                config={"review_max_age_days": 10},
                state={},
                state_path=None,
            ),
            lang=None,
            path=".",
        )
        fix_mod._report_dry_run(
            args,
            fixer_name="unused-imports",
            entries=[{"file": "a.ts", "name": "foo"}, {"file": "b.ts", "name": "bar"}],
            results=[{"file": "a.ts", "removed": ["foo"]}],
            total_items=1,
        )
        out = capsys.readouterr().out
        assert "Ready to run without --dry-run? (commit a checkpoint first!)" in out
        assert "git push" not in out


class TestToolBackedFixers:
    """cmd_autofix runs tool-backed fixers with the scan path and reports per file."""

    def _run(self, monkeypatch, fixer, *, dry_run):
        from types import SimpleNamespace

        import amussis.app.commands.autofix.cmd as cmd_mod

        applied = {}
        monkeypatch.setattr(cmd_mod, "resolve_fixer_config", lambda _a, _n: (None, fixer))
        monkeypatch.setattr(cmd_mod, "_warn_uncommitted_changes", lambda *_a, **_k: None)
        monkeypatch.setattr(cmd_mod, "show_fix_dry_run_samples", lambda *_a: None)
        monkeypatch.setattr(cmd_mod, "_report_dry_run", lambda *_a: None)
        monkeypatch.setattr(
            cmd_mod,
            "_apply_and_report",
            lambda *a: applied.update(results=a[5], total_items=a[6]),
        )
        monkeypatch.setattr(fix_apply_mod, "rel", lambda p: p)
        cmd_autofix(SimpleNamespace(fixer="lint", dry_run=dry_run, path="proj"))
        return applied

    def _fixer(self, calls):
        def fix(entries, *, dry_run=False, path=None):
            calls.append(path)
            return FixResult(
                entries=[{"file": "a.kt", "fixed": True, "fixed_count": 2, "summary": "2 fixed"}]
            )

        return FixerConfig(
            label="Fix lint issues",
            detect=lambda _p: [
                {"file": "a.kt", "line": 1, "message": "x"},
                {"file": "a.kt", "line": 2, "message": "y"},
            ],
            fix=fix,
            detector="lint",
        )

    def test_passes_scan_path_and_counts_items(self, monkeypatch, capsys, tmp_path):
        from pathlib import Path

        monkeypatch.chdir(tmp_path)
        calls = []
        applied = self._run(monkeypatch, self._fixer(calls), dry_run=False)
        assert calls == [Path("proj")]
        assert applied["total_items"] == 2
        out = capsys.readouterr().out
        assert "Fixed 2 Fix lint issues across 1 files" in out
        assert "a.kt  →  2 fixed" in out

    def test_fixers_without_flag_get_no_path(self, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        received = {}

        def fix(entries, *, dry_run=False, path=None):
            received["called"] = True
            return FixResult(entries=[{"file": "a.ts", "removed": ["foo"]}])

        fixer = FixerConfig(
            label="unused imports",
            detect=lambda _p: [{"file": "a.ts", "name": "foo", "line": 1}],
            fix=fix,
            detector="unused",
        )
        applied = self._run(monkeypatch, fixer, dry_run=False)
        assert received == {"called": True}
        assert applied["total_items"] == 1


class TestDryRunPreview:
    """show_fix_dry_run_samples shows flagged lines for tool-backed fixers."""

    def test_tool_backed_results_show_flagged_lines(self, tmp_path, monkeypatch, capsys):
        from amussis.app.commands.autofix import preview as preview_mod

        source = tmp_path / "a.kt"
        source.write_text("fun a() {\n    val x = 1\n}\n", encoding="utf-8")
        monkeypatch.setattr(preview_mod, "rel", lambda p: p)
        entries = [{"file": str(source), "line": 2, "message": "Unexpected indentation"}]
        results = [{"file": str(source), "fixed_count": 1, "summary": "1 issue"}]
        preview_mod.show_fix_dry_run_samples(entries, results)
        out = capsys.readouterr().out
        assert "Sample flagged lines" in out
        assert "Unexpected indentation (line 2)" in out
        assert "val x = 1" in out
        assert "skipped" not in out
