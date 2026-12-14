"""Visualization output/context behavior tests."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.viz import cmd_tree, cmd_viz
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.output._viz_cmd_context import load_cmd_context
from amussis.app.output.visualize import generate_visualization
from amussis.base.exception_sets import CommandError
from amussis.base.output.contract import OutputResult


class TestOfflineTreemap:
    """The generated treemap must render offline with no remote script."""

    def _generate(self, monkeypatch, tmp_path):
        files = [
            {"path": "pkg/alpha.py", "abs_path": str(tmp_path / "pkg/alpha.py"), "loc": 120},
            {"path": "pkg/beta.py", "abs_path": str(tmp_path / "pkg/beta.py"), "loc": 80},
            {"path": "top.py", "abs_path": str(tmp_path / "top.py"), "loc": 40},
        ]
        monkeypatch.setattr(
            "amussis.app.output.visualize._collect_file_data",
            lambda _path, _lang=None: files,
        )
        monkeypatch.setattr(
            "amussis.app.output.visualize._build_dep_graph_for_path",
            lambda _path, _lang=None: {},
        )
        html, result = generate_visualization(tmp_path, state={}, output=None, lang=None)
        assert result.ok is True
        return html

    def test_no_remote_script_or_cdn_reference(self, monkeypatch, tmp_path):
        html = self._generate(monkeypatch, tmp_path)
        assert not re.search(r"<script\b[^>]*\bsrc\s*=", html, re.IGNORECASE)
        assert not re.search(r"<script\b[^>]*https?://", html, re.IGNORECASE)
        assert "d3js.org" not in html.lower()
        assert "__D3_CDN_URL__" not in html

    def test_still_embeds_treemap_data_and_render_markers(self, monkeypatch, tmp_path):
        html = self._generate(monkeypatch, tmp_path)
        assert '"alpha.py"' in html
        assert '"beta.py"' in html
        assert '"pkg"' in html
        assert "__TREE_DATA__" not in html
        markers = (
            'id="chart"',
            'id="treemap"',
            'id="tooltip"',
            'id="breadcrumb"',
            'id="colorMode"',
        )
        for marker in markers:
            assert marker in html


class TestLoadCmdContext:
    def test_uses_preloaded_state_when_available(self, monkeypatch):
        sentinel_state = {"issues": {"x": 1}}

        monkeypatch.setattr(
            "amussis.app.output._viz_cmd_context.resolve_lang", lambda _a: None
        )
        calls = []
        monkeypatch.setattr(
            "amussis.app.output._viz_cmd_context.load_state",
            lambda _sp: calls.append(_sp) or {},
        )

        args = SimpleNamespace(
            path=".",
            state=None,
            lang=None,
            runtime=CommandRuntime(
                config={},
                state=sentinel_state,
                state_path=Path("/tmp/state-python.json"),
            ),
        )
        _, _, state = load_cmd_context(args)

        assert state is sentinel_state
        assert calls == []

    def test_falls_back_to_state_path_from_cli_main(self, monkeypatch):
        sentinel_path = Path("/tmp/state-typescript.json")
        monkeypatch.setattr(
            "amussis.app.output._viz_cmd_context.resolve_lang", lambda _a: None
        )
        calls = []
        monkeypatch.setattr(
            "amussis.app.output._viz_cmd_context.load_state",
            lambda sp: calls.append(sp) or {"ok": True},
        )

        args = SimpleNamespace(
            path=".",
            state=None,
            lang=None,
            runtime=CommandRuntime(
                config={},
                state=None,
                state_path=sentinel_path,
            ),
        )
        _, _, state = load_cmd_context(args)

        assert state == {"ok": True}
        assert calls == [sentinel_path]


class TestVizWriteBehavior:
    def test_dep_graph_failure_is_best_effort(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "amussis.app.output.visualize._collect_file_data",
            lambda _path, _lang=None: [],
        )

        class _Lang:
            file_finder = None

            @staticmethod
            def build_dep_graph(_path):
                raise RuntimeError("dep graph parse failed")

        monkeypatch.setattr(
            "amussis.app.output.visualize_data._resolve_visualization_lang",
            lambda _path, _lang=None: _Lang(),
        )

        html, output_result = generate_visualization(
            tmp_path, state={}, output=None, lang=None
        )
        assert isinstance(html, str)
        assert output_result.ok is True
        assert output_result.status == "not_requested"

    def test_generate_visualization_reports_write_failure(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "amussis.app.output.visualize._collect_file_data",
            lambda _path, _lang=None: [],
        )
        monkeypatch.setattr(
            "amussis.app.output.visualize._build_dep_graph_for_path",
            lambda _path, _lang=None: {},
        )
        monkeypatch.setattr(
            "amussis.app.output.visualize.safe_write_text",
            lambda _path, _text: (_ for _ in ()).throw(OSError("disk full")),
        )

        _html, output_result = generate_visualization(
            tmp_path,
            state={},
            output=tmp_path / "treemap.html",
            lang=None,
        )
        assert output_result.ok is False
        assert output_result.status == "error"

    def test_generate_visualization_reports_template_read_failure(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(
            "amussis.app.output.visualize._collect_file_data",
            lambda _path, _lang=None: [],
        )
        monkeypatch.setattr(
            "amussis.app.output.visualize._build_dep_graph_for_path",
            lambda _path, _lang=None: {},
        )
        monkeypatch.setattr(
            "amussis.app.output.visualize._get_html_template",
            lambda: (_ for _ in ()).throw(OSError("missing template")),
        )

        html, output_result = generate_visualization(
            tmp_path,
            state={},
            output=None,
            lang=None,
        )
        assert html == ""
        assert output_result.ok is False
        assert output_result.status == "error"
        assert output_result.error_kind == "visualization_generation_error"

    def test_cmd_viz_default_output_is_root_relative(self, monkeypatch, tmp_path):
        """The default treemap path must follow the project root, not the cwd.

        It used to be the literal ``.amussis/treemap.html``, so when
        ``--state`` or ``AMUSSIS_ROOT`` moved the project root, the write
        went through an unchecked ``<cwd>/.amussis`` symlink.
        """
        project = tmp_path / "project"
        elsewhere = tmp_path / "elsewhere"
        project.mkdir()
        elsewhere.mkdir()
        captured = {}

        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (project, None, {}),
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.get_state_dir",
            lambda: project / ".amussis",
        )
        def _fake_generate(_path, _state, output, **_kwargs):
            captured["output"] = output
            return "<html></html>", OutputResult(ok=True, status="written")

        monkeypatch.setattr(
            "amussis.app.commands.viz.generate_visualization", _fake_generate
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.colorize", lambda text, _style: text
        )
        monkeypatch.chdir(elsewhere)

        cmd_viz(SimpleNamespace(path=".", output=None))

        assert captured["output"] == project / ".amussis" / "treemap.html"
        assert not str(captured["output"]).startswith(str(elsewhere))

    def test_cmd_viz_raises_command_error_when_write_fails(
        self,
        monkeypatch,
        capsys,
        tmp_path,
    ):
        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (tmp_path, None, {}),
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.generate_visualization",
            lambda *_args, **_kwargs: (
                "<html></html>",
                OutputResult(
                    ok=False,
                    status="error",
                    message="disk full",
                    error_kind="visualization_write_error",
                ),
            ),
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.colorize",
            lambda text, _style: text,
        )

        args = SimpleNamespace(path=".", output=str(tmp_path / "treemap.html"))
        with pytest.raises(CommandError) as exc:
            cmd_viz(args)
        assert "Visualization generation failed" in exc.value.message
        out = capsys.readouterr().out
        assert "Treemap written to" not in out

    def test_cmd_tree_raises_command_error_when_generation_fails(
        self,
        monkeypatch,
        tmp_path,
    ):
        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (tmp_path, None, {}),
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.generate_tree_text",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk error")),
        )

        args = SimpleNamespace(path=".", depth=2, focus=None, min_loc=0, sort="loc", detail=False)
        with pytest.raises(CommandError) as exc:
            cmd_tree(args)
        assert "Tree generation failed" in exc.value.message

    def test_cmd_tree_refuses_a_missing_focus_directory(
        self,
        monkeypatch,
        capsys,
        tmp_path,
    ):
        """``--focus <missing>`` is a bad argument, not tree text.

        The renderer returned the sentence ``Directory not found: …`` as its
        tree, so the command printed it to stdout and exited 0: a wrapper could
        not tell a refusal from a rendered tree.
        """
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "a.py").write_text("x = 1\n")
        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (tmp_path, None, {}),
        )

        args = SimpleNamespace(
            path=".", depth=2, focus="nope", min_loc=0, sort="loc", detail=False
        )
        with pytest.raises(CommandError) as exc:
            cmd_tree(args)

        assert "Directory not found: nope" in exc.value.message
        assert exc.value.exit_code == 2
        assert capsys.readouterr().out == ""

    def test_cmd_tree_refuses_an_empty_render(self, monkeypatch, capsys, tmp_path):
        """A blank render used to print a blank line and exit 0."""
        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (tmp_path, None, {}),
        )
        monkeypatch.setattr(
            "amussis.app.commands.viz.generate_tree_text",
            lambda *_args, **_kwargs: "  \n",
        )

        args = SimpleNamespace(path=".", depth=2, focus=None, min_loc=0, sort="loc", detail=False)
        with pytest.raises(CommandError) as exc:
            cmd_tree(args)

        assert "produced no output" in exc.value.message
        assert capsys.readouterr().out == ""

    def test_cmd_tree_refuses_a_real_render_filtered_to_nothing(
        self, monkeypatch, capsys, tmp_path
    ):
        """The blank render is reachable without stubbing the renderer.

        ``min_loc`` above every node's LOC filters the whole tree out, and
        ``generate_tree_text`` then returns ``""`` -- the real path a caller
        reaches by asking for a tree of files that are all too small.
        """
        (tmp_path / "a.py").write_text("x = 1\n")
        (tmp_path / "b.py").write_text("y = 2\n")
        monkeypatch.setattr(
            "amussis.app.commands.viz.load_cmd_context",
            lambda _args: (tmp_path, None, {}),
        )

        args = SimpleNamespace(
            path=".", depth=2, focus=None, min_loc=10**9, sort="loc", detail=False
        )
        with pytest.raises(CommandError) as exc:
            cmd_tree(args)

        assert "produced no output" in exc.value.message
        assert capsys.readouterr().out == ""
