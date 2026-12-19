"""``--prepare`` is the default review flow spelled out loud, not a mode.

``review --prepare`` was never read by the command: ``--prepare --merge``
silently ran the merge alone, and ``--prepare --import issues.json`` silently
ran the import alone. A flag the invocation accepts and the command discards
is a lie the wrapper believes; combining it with any explicit mode is a usage
error that names both flags.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.review.cmd as review_cmd
import amussis.app.commands.review.init_key as review_init_key_mod
from amussis.base.config import (
    AnchorKeyInitResult,
    ConfigView,
    OperatorConfigInTreeError,
)
from amussis.base.exception_sets import (
    EXIT_USAGE,
    CommandError,
    LockTimeoutError,
)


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
        lambda _args, **_kwargs: SimpleNamespace(name="python"),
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


@pytest.mark.parametrize(
    ("attribute", "label"),
    [
        ("trust_dimensions", "--trust-dimensions"),
        ("untrust_dimensions", "--untrust-dimensions"),
    ],
)
def test_cmd_review_rejects_blank_trust_dimension_paths(
    monkeypatch, attribute: str, label: str
) -> None:
    _stub_runtime(monkeypatch)
    prepare_calls: list[object] = []
    monkeypatch.setattr(
        review_cmd, "do_prepare", lambda *a, **k: prepare_calls.append(a)
    )
    args = SimpleNamespace(path=None, **{attribute: "   "})

    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert label in excinfo.value.message
    assert "non-empty FILE path" in excinfo.value.message
    assert prepare_calls == []


def test_cmd_review_init_key_skips_target_outside_state_root_check(monkeypatch) -> None:
    init_calls: list[bool] = []
    monkeypatch.setattr(
        review_cmd, "do_init_key", lambda *, force=False: init_calls.append(force)
    )
    args = SimpleNamespace(
        path="/definitely/not/here",
        init_key=True,
        force=True,
    )

    review_cmd.cmd_review(args)

    assert init_calls == [True]


def test_cmd_review_init_key_translates_oserror_to_command_error(monkeypatch) -> None:
    def fail(*, force: bool):
        raise PermissionError("symlink refused")

    monkeypatch.setattr(review_init_key_mod, "init_review_anchor_key", fail)
    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(SimpleNamespace(path=None, init_key=True, force=False))

    assert excinfo.value.exit_code == 1
    assert "could not initialize operator review anchor key" in excinfo.value.message
    assert "symlink refused" in excinfo.value.message


def test_cmd_review_init_key_translates_in_tree_refusal_to_usage_error(
    monkeypatch,
) -> None:
    def fail(*, force: bool):
        raise OperatorConfigInTreeError("inside the scanned tree")

    monkeypatch.setattr(review_init_key_mod, "init_review_anchor_key", fail)
    with pytest.raises(CommandError) as excinfo:
        review_cmd.cmd_review(SimpleNamespace(path=None, init_key=True, force=False))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "could not write operator config" in excinfo.value.message


def test_cmd_review_init_key_preserves_lock_timeout(monkeypatch) -> None:
    busy = LockTimeoutError("config lock busy")

    def fail(*, force: bool):
        raise busy

    monkeypatch.setattr(review_init_key_mod, "init_review_anchor_key", fail)
    with pytest.raises(LockTimeoutError) as excinfo:
        review_cmd.cmd_review(SimpleNamespace(path=None, init_key=True, force=False))

    assert excinfo.value is busy


def test_cmd_review_init_key_announces_repaired_permissions(
    monkeypatch, capsys
) -> None:
    calls: list[bool] = []
    result = AnchorKeyInitResult(
        path=Path("/tmp/review_anchor.key"),
        created=False,
        overwritten=False,
        repaired=True,
    )

    def fake_init(*, force: bool):
        calls.append(force)
        return result

    monkeypatch.setattr(review_init_key_mod, "init_review_anchor_key", fake_init)
    review_cmd.cmd_review(SimpleNamespace(path=None, init_key=True, force=True))

    out = capsys.readouterr().out
    assert calls == [True]
    assert "Tightened permissions on existing operator review anchor key" in out
    assert "(mode 0600)" in out
