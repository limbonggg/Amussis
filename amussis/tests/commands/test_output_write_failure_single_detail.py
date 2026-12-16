"""A failed ``--output`` write leaves one detailed error, never two layers."""

from __future__ import annotations

import pytest

from amussis.app.commands.next.output import write_output_file
from amussis.app.commands.show.render import write_show_output_file
from amussis.app.output.visualize import generate_visualization
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import CommandError
from amussis.base.output.terminal import colorize


def _unwritable_target(tmp_path):
    # A directory named ``out.json`` would now hit the existing-output refusal
    # before the write is attempted; a regular file in the parent slot fails
    # inside the writer instead, keeping this test on the write-failure path.
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    return blocker / "out.json"


def test_next_output_write_failure_raises_one_detailed_error(
    tmp_path, capsys
) -> None:
    target = _unwritable_target(tmp_path)
    payload: dict = {}

    with pytest.raises(CommandError) as excinfo:
        write_output_file(
            str(target),
            payload,
            0,
            safe_write_text_fn=safe_write_text,
            colorize_fn=colorize,
            label="next output",
        )

    assert capsys.readouterr().err == ""
    assert f"Could not write next output to {target}" in excinfo.value.message
    assert payload["output_error"]


def test_show_output_write_failure_raises_one_detailed_error(
    tmp_path, capsys
) -> None:
    target = _unwritable_target(tmp_path)
    payload: dict = {"command": "show"}

    with pytest.raises(CommandError) as excinfo:
        write_show_output_file(str(target), payload, 0)

    assert capsys.readouterr().err == ""
    assert f"Could not write show output to {target}" in excinfo.value.message
    assert payload["output_error"]


def test_visualization_write_failure_reports_detail_without_printing(
    tmp_path, monkeypatch, capsys
) -> None:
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

    _html, result = generate_visualization(
        tmp_path,
        state={},
        output=tmp_path / "treemap.html",
        lang=None,
    )

    assert capsys.readouterr().err == ""
    assert result.ok is False
    assert "disk full" in (result.message or "")
