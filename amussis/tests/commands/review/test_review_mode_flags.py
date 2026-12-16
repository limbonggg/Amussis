"""``--prepare`` is the default review flow spelled out loud, not a mode.

``review --prepare`` was never read by the command: ``--prepare --merge``
silently ran the merge alone, and ``--prepare --import issues.json`` silently
ran the import alone. A flag the invocation accepts and the command discards
is a lie the wrapper believes; combining it with any explicit mode is a usage
error that names both flags.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import amussis.app.commands.review.cmd as review_cmd
from amussis.base.config import ConfigView
from amussis.base.exception_sets import EXIT_USAGE, CommandError


def _stub_runtime(monkeypatch) -> None:
    monkeypatch.setattr(
        review_cmd,
        "command_runtime",
        lambda _args, **_kwargs: SimpleNamespace(
            state_path=None,
            state={},
            config={},
            settings=ConfigView.from_mapping({}),
        ),
    )
    monkeypatch.setattr(
        review_cmd,
        "resolve_lang",
        lambda _args: SimpleNamespace(name="python"),
    )


@pytest.mark.parametrize(
    ("attribute", "value", "mode_flag"),
    [
        ("merge", True, "--merge"),
        ("import_file", "issues.json", "--import"),
        ("validate_import_file", "issues.json", "--validate-import"),
    ],
)
def test_cmd_review_rejects_prepare_with_an_explicit_mode(
    monkeypatch, attribute: str, value, mode_flag: str
) -> None:
    _stub_runtime(monkeypatch)
    args = SimpleNamespace(path=None, prepare=True, **{attribute: value})

    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--prepare" in excinfo.value.message
    assert mode_flag in excinfo.value.message


def test_prepare_alone_still_runs_the_default_prepare_flow(monkeypatch) -> None:
    """``review --prepare`` keeps meaning exactly what the bare command means."""
    _stub_runtime(monkeypatch)
    monkeypatch.setattr(review_cmd, "require_scan_metrics", lambda _state: None)
    monkeypatch.setattr(
        review_cmd, "review_rerun_preflight", lambda *a, **k: None
    )
    prepared: list[object] = []
    monkeypatch.setattr(
        review_cmd, "do_prepare", lambda *a, **k: prepared.append(a)
    )

    args = SimpleNamespace(path=None, prepare=True)
    review_cmd.cmd_review(args)

    assert len(prepared) == 1


def test_prepare_alone_validation_uses_the_flag_name(monkeypatch) -> None:
    """``--prepare`` never clears the other-mode guard on its own."""
    _stub_runtime(monkeypatch)
    args = SimpleNamespace(path=None, prepare=True, merge=True, import_file="i.json")

    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_USAGE
