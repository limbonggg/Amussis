"""S7 — ``scan --by-language`` refuses a pinned ``--state``.

``--by-language`` writes one ``state-<lang>.json`` per detected language.
``--state <file>`` names ONE file; honoring both would pin every language to
the same slot (cross-language cache bleed) or silently discard the flag. The
combination is a usage error, matching the funnel's contract.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from amussis.app.commands.scan.cmd import cmd_scan
from amussis.base.exception_sets import EXIT_USAGE, CommandError


def test_by_language_with_pinned_state_is_usage_error(monkeypatch) -> None:
    def _fail(*_args, **_kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("sweep must not run when the flags conflict")

    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd._cmd_scan_by_language", _fail
    )

    args = SimpleNamespace(path=".", by_language=True, state="custom.json")

    with pytest.raises(CommandError) as excinfo:
        cmd_scan(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--state" in excinfo.value.message
    assert "--by-language" in excinfo.value.message



def test_by_language_with_explicit_lang_is_usage_error(monkeypatch, tmp_path) -> None:
    """``--lang X --by-language`` must be refused, not silently overridden.

    The sweep sets ``lang_args.lang`` to each detected language, so an explicit
    selection would be discarded.  Same rule as the ``--state`` guard above.
    """
    def _fail(*_args, **_kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("sweep must not run when the flags conflict")

    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd._cmd_scan_by_language", _fail
    )
    monkeypatch.chdir(tmp_path)

    args = SimpleNamespace(path=".", by_language=True, lang="python", state=None)

    with pytest.raises(CommandError) as excinfo:
        cmd_scan(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--lang" in excinfo.value.message
    assert "--by-language" in excinfo.value.message

def test_by_language_without_state_still_dispatches(monkeypatch, tmp_path) -> None:
    # ``path="."`` must resolve inside the active root, which the state sandbox
    # pins to this test's tmp_path.
    monkeypatch.chdir(tmp_path)
    called: list[object] = []
    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd._cmd_scan_by_language",
        lambda args: called.append(args),
    )

    args = SimpleNamespace(path=".", by_language=True, state=None)
    cmd_scan(args)

    assert called == [args]


class _ReachedPipeline(Exception):
    """Sentinel proving cmd_scan got past the guard into the scan pipeline."""


def test_single_language_scan_with_state_is_not_guarded(monkeypatch) -> None:
    """``scan --lang python --state s.json`` keeps working: no usage error."""
    monkeypatch.setattr(
        "amussis.app.commands.scan.preflight.scan_queue_preflight",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "amussis.app.commands.scan.cmd.prepare_scan_runtime",
        lambda _args: (_ for _ in ()).throw(_ReachedPipeline()),
    )

    args = SimpleNamespace(path=".", by_language=False, lang="python", state="s.json")
    with pytest.raises(_ReachedPipeline):
        cmd_scan(args)
