"""A file finder that raises must be reported, never read as "language absent".

``detect_present_languages`` historically mapped a raising finder to an empty
result, so ``scan --by-language`` silently skipped that language, exited 0 and
left no trace that it had never looked.  The detailed probe distinguishes
"found nothing" from "could not look"; both the sweep and the single-language
disclosure must say which language could not be probed, and the sweep must
still scan the healthy ones before exiting non-zero.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.by_language as by_language_mod
import amussis.app.commands.scan.cmd as scan_cmd_mod
from amussis.base.exception_sets import EXIT_FAILURE, CommandError


def _raising_finder(exc: Exception):
    def finder(path):
        raise exc

    return finder


def _healthy_finder(path):
    return [path / "a.py"]


def _registry(monkeypatch: pytest.MonkeyPatch, broken_error: Exception) -> None:
    langs = {
        "broken": SimpleNamespace(file_finder=_raising_finder(broken_error)),
        "python": SimpleNamespace(file_finder=_healthy_finder),
    }
    monkeypatch.setattr(by_language_mod, "available_langs", lambda: sorted(langs))
    monkeypatch.setattr(by_language_mod, "get_lang", lambda name: langs[name])


def test_by_language_warns_and_fails_when_a_finder_raises(
    monkeypatch, tmp_path, capsys
) -> None:
    """One broken finder: the healthy language still scans, the sweep exits 1.

    The failure is aggregated after the loop, not raised in it -- aborting
    would trade one silent skip for a whole skipped sweep.
    """
    monkeypatch.setenv("NO_COLOR", "1")
    _registry(monkeypatch, RuntimeError("permission denied"))
    scanned: list[str] = []
    monkeypatch.setattr(scan_cmd_mod, "cmd_scan", lambda args: scanned.append(args.lang))
    monkeypatch.setattr(scan_cmd_mod, "_reconcile_absent_languages", lambda *args: None)

    with pytest.raises(CommandError) as excinfo:
        scan_cmd_mod._cmd_scan_by_language(
            SimpleNamespace(path=str(tmp_path), by_language=True)
        )

    assert scanned == ["python"], "the healthy language must still be scanned"
    err = capsys.readouterr().err
    assert "broken" in err, "the warning must name the language"
    assert "permission denied" in err
    assert excinfo.value.exit_code == EXIT_FAILURE


def test_by_language_refuses_as_failure_when_no_language_could_be_probed(
    monkeypatch, tmp_path, capsys
) -> None:
    """An empty result caused by broken finders is not "nothing to scan".

    The plain empty-tree refusal is a blocked gate (exit 3); "could not look"
    is a failure (exit 1) and must not be dressed as the former.
    """
    monkeypatch.setenv("NO_COLOR", "1")
    broken = SimpleNamespace(file_finder=_raising_finder(RuntimeError("permission denied")))
    monkeypatch.setattr(by_language_mod, "available_langs", lambda: ["broken"])
    monkeypatch.setattr(by_language_mod, "get_lang", lambda name: broken)
    monkeypatch.setattr(scan_cmd_mod, "_reconcile_absent_languages", lambda *args: None)

    with pytest.raises(CommandError) as excinfo:
        scan_cmd_mod._cmd_scan_by_language(
            SimpleNamespace(path=str(tmp_path), by_language=True)
        )

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "broken" in excinfo.value.message
    assert "broken" in capsys.readouterr().err


def test_the_disclosure_warns_when_a_finder_raises(
    monkeypatch, tmp_path, capsys
) -> None:
    """The single-language disclosure must not read a raising finder as absent.

    If the probe fails, nothing can be said about whether that language was
    left out -- saying nothing is the same conflation in a quieter place.
    """
    monkeypatch.setenv("NO_COLOR", "1")
    _registry(monkeypatch, RuntimeError("no grammar"))

    scan_cmd_mod._disclose_unscanned_languages(
        SimpleNamespace(path=str(tmp_path), _by_language_child=False),
        SimpleNamespace(lang=SimpleNamespace(name="go")),
    )

    err = capsys.readouterr().err
    assert "broken" in err, "the warning must name the language"
    assert "no grammar" in err


def test_an_import_error_from_a_finder_is_disclosed_not_raised(
    monkeypatch, tmp_path, capsys
) -> None:
    """An unimportable plugin is a failed probe, not a traceback."""
    monkeypatch.setenv("NO_COLOR", "1")
    _registry(monkeypatch, ImportError("no module named grammar"))

    scan_cmd_mod._disclose_unscanned_languages(
        SimpleNamespace(path=str(tmp_path), _by_language_child=False),
        SimpleNamespace(lang=SimpleNamespace(name="go")),
    )

    err = capsys.readouterr().err
    assert "broken" in err
    assert "no module named grammar" in err
