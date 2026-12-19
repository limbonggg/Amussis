"""A refused Python unused scan must report the gap, not a clean detector.

``detect_unused`` stays tolerant for the scan, and ``phase_unused`` used it
directly: the refusal reason was dropped and the discovered file count was
published as the ``unused`` denominator. On a default install -- neither ruff
nor pyflakes is a dependency -- that reported a fully covered clean detector,
and the merge's absence inference could then auto-resolve existing unused
findings.

Frozen acceptance A: a refusal on a non-empty tree records one reduced
``unused`` coverage record plus one matching warning with an install/verify
remediation, and publishes no potential. An empty tree stays quiet. A completed
run -- clean or with findings -- keeps today's behaviour and records no gap.
The reduced record is what marks ``unused`` unconfirmed for the merge, so an
open finding absent from a refused scan remains open, while a completed run
still auto-resolves it.

The pyflakes fallback is held to the same rule: an interpreter/module failure
or an exit-1 run that printed no report is a refusal, never an empty finding
list that the phase can certify.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from amussis.base.process_runner import BoundedCompletedProcess
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.contracts.issues import make_issue
from amussis.languages.python.detectors import ruff_cli
from amussis.languages.framework import get_lang, make_lang_run
from amussis.languages.python.detectors import unused as unused_mod
from amussis.languages.python.phases import phase_unused
from amussis.state import MergeScanOptions, empty_state, merge_scan

_REFUSAL = (
    "neither ruff nor pyflakes could run, so unused symbols were never checked "
    "(install ruff: pip install ruff, or pyflakes: pip install pyflakes; "
    "verify with `ruff check --select F401,F841 .` or `python -m pyflakes .`, "
    "then rerun the scan)"
)

_CONSENT = (
    "tool execution refused in --untrusted-project mode: this tool requires "
    "allowed capabilities (executes_project_tool); rerun with "
    "--allow-tool-execution executes_project_tool to allow it; the tool was "
    "not run"
)


def _lang():
    return make_lang_run(get_lang("python"))


def _stub_checked(monkeypatch, result: tuple[list[dict], int, str | None]) -> None:
    monkeypatch.setattr(
        unused_mod,
        "detect_unused_result",
        lambda path, category="all": result,
    )


def _reduced_detectors(lang) -> frozenset[str]:
    """The merge input the scan workflow derives from reduced coverage."""
    return frozenset(
        detector
        for detector, record in lang.detector_coverage.items()
        if record.get("status") == "reduced"
    )


def _seed_open_unused_issue() -> tuple[dict, str]:
    """A state whose previous scan left one open unused finding."""
    state = empty_state()
    issue = make_issue(
        "unused",
        "src/app.py",
        "os:1",
        tier=1,
        confidence="high",
        summary="Unused imports: os",
        detail={"line": 1, "category": "imports"},
    )
    # Production scan records are lang-stamped at scan time; name the
    # owning language or the lang-scoped merge skips this record.
    issue["lang"] = "python"
    state["work_items"][issue["id"]] = issue
    state["stats"]["open"] = 1
    return state, issue["id"]


def _pyflakes_finds_module(monkeypatch) -> None:
    """Make ``find_spec`` succeed so the launcher is attempted.

    The failure under test is the run's, not the availability gate's: this
    process can see the module while the launcher's ``sys.path`` cannot.
    """

    class _Util:
        @staticmethod
        def find_spec(name):
            del name
            return object()

    class _Importlib:
        util = _Util()

    monkeypatch.setattr(unused_mod, "importlib", _Importlib())


def _pyflakes_run(
    monkeypatch,
    *,
    returncode: int,
    stdout: str = "",
    stderr: str = "",
    output_truncated: bool = False,
    stderr_truncated: bool = False,
) -> None:
    """Replace the external process; only its output shape is ours to classify."""
    monkeypatch.setattr(
        unused_mod,
        "run_bounded",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            output_truncated=output_truncated,
            stderr_truncated=stderr_truncated,
            truncated=output_truncated or stderr_truncated,
        ),
    )


def _find_spec(monkeypatch, *, ruff: bool, pyflakes: bool) -> None:
    """Control which linter modules the availability gates can see."""

    class _Util:
        @staticmethod
        def find_spec(name):
            if name == "ruff":
                return object() if ruff else None
            if name == "pyflakes":
                return object() if pyflakes else None
            return None

    class _Importlib:
        util = _Util()

    monkeypatch.setattr(unused_mod, "importlib", _Importlib())


def _untrusted():
    return RuntimeContext(
        untrusted_project=True, allowed_tool_capabilities=frozenset()
    )


def _must_not_spawn(*args, **kwargs):
    raise AssertionError("a refused linter must not be spawned")


def test_a_refused_scan_records_one_reduced_unused_record(tmp_path, monkeypatch):
    """No linter answering is a gap, not a clean detector at 100% confidence."""
    _stub_checked(monkeypatch, ([], 3, _REFUSAL))
    lang = _lang()

    issues, potentials = phase_unused(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    assert list(lang.detector_coverage) == ["unused"]
    record = lang.detector_coverage["unused"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "tool_execution_refused"
    assert record["tool"] == "ruff/pyflakes"
    assert "unused" in record["summary"]
    assert "3" in record["summary"]
    assert record["impact"]
    assert "pip install ruff" in record["remediation"]
    assert "pip install pyflakes" in record["remediation"]
    assert "ruff check" in record["remediation"]
    assert "python -m pyflakes" in record["remediation"]


def test_the_refusal_reaches_the_warning_channel_once(tmp_path, monkeypatch):
    """``detector_coverage`` lowers confidence; ``coverage_warnings`` discloses it.

    One gap, one record on each channel, with the same payload -- a gap visible
    in only one of them is a gap the operator never sees.
    """
    _stub_checked(monkeypatch, ([], 2, _REFUSAL))
    lang = _lang()

    phase_unused(tmp_path, lang)

    assert lang.coverage_warnings == [lang.detector_coverage["unused"]]


def test_an_empty_tree_stays_quiet(tmp_path, monkeypatch):
    """There is no population left unmeasured, so no gap is claimed."""
    _stub_checked(monkeypatch, ([], 0, _REFUSAL))
    lang = _lang()

    issues, potentials = phase_unused(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_a_completed_clean_run_keeps_the_denominator(tmp_path, monkeypatch):
    """A linter that ran and found nothing is a measured clean result."""
    _stub_checked(monkeypatch, ([], 3, None))
    lang = _lang()

    issues, potentials = phase_unused(tmp_path, lang)

    assert issues == []
    assert potentials == {"unused": 3}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_a_completed_finding_run_keeps_findings_and_potential(tmp_path, monkeypatch):
    _stub_checked(
        monkeypatch,
        (
            [
                {
                    "file": "src/app.py",
                    "line": 1,
                    "col": 0,
                    "name": "os",
                    "category": "imports",
                }
            ],
            4,
            None,
        ),
    )
    lang = _lang()

    issues, potentials = phase_unused(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["unused"]
    assert issues[0]["summary"] == "Unused imports: os"
    assert issues[0]["detail"]["line"] == 1
    assert potentials == {"unused": 4}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_an_open_unused_issue_survives_a_refused_scan(tmp_path, monkeypatch):
    """The reduced record marks ``unused`` unconfirmed, so absence proves nothing.

    The phase's side of the contract: it publishes no ``unused`` potential and
    one reduced record, so the merge receives ``unconfirmed_detectors`` with
    ``unused`` in it and leaves the open finding alone.
    """
    _stub_checked(monkeypatch, ([], 3, _REFUSAL))
    lang = _lang()
    issues, potentials = phase_unused(tmp_path, lang)
    unconfirmed = _reduced_detectors(lang)
    assert "unused" not in potentials
    assert unconfirmed == frozenset({"unused"})

    state, issue_id = _seed_open_unused_issue()
    diff = merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="python",
            potentials=potentials,
            unconfirmed_detectors=unconfirmed,
        ),
    )

    assert state["work_items"][issue_id]["status"] == "open"
    assert diff["auto_resolved"] == 0


def test_a_completed_run_control_still_auto_resolves_the_absent_issue(
    tmp_path, monkeypatch
):
    """The guard must not blunt a real clean scan: the control keeps resolving."""
    _stub_checked(monkeypatch, ([], 3, None))
    lang = _lang()
    issues, potentials = phase_unused(tmp_path, lang)
    unconfirmed = _reduced_detectors(lang)
    assert unconfirmed == frozenset()

    state, issue_id = _seed_open_unused_issue()
    diff = merge_scan(
        state,
        issues,
        MergeScanOptions(
            lang="python",
            potentials=potentials,
            unconfirmed_detectors=unconfirmed,
        ),
    )

    assert state["work_items"][issue_id]["status"] == "auto_resolved"
    assert diff["auto_resolved"] == 1


def test_the_phase_seam_is_the_checked_detector(tmp_path, monkeypatch):
    """The phase must consume the status-returning seam, not the silent wrapper.

    A regression that reverts the call to ``detect_unused`` would make a refusal
    indistinguishable from a clean run, which is the defect this module guards.
    """
    seen: list[object] = []

    def checked(path, category="all"):
        seen.append((Path(path), category))
        return [], 1, _REFUSAL

    def tolerant(*args, **kwargs):
        raise AssertionError("the phase used the tolerant wrapper, not the seam")

    monkeypatch.setattr(unused_mod, "detect_unused_result", checked)
    monkeypatch.setattr(unused_mod, "detect_unused", tolerant)

    phase_unused(tmp_path, _lang())

    assert seen == [(tmp_path, "all")]


def test_a_missing_pyflakes_module_is_a_refusal_not_a_clean_run(
    tmp_path, monkeypatch
):
    """Exit 1 with ``No module named pyflakes`` used to read as ``[]``.

    ``find_spec`` succeeds here while the launcher's ``sys.path`` cannot import
    the module (a shadowing ``PYTHONPATH``, a partial install), so the run must
    not hand the phase a clean result to certify and score.
    """
    (tmp_path / "app.py").write_text("import os\n", encoding="utf-8")
    _pyflakes_finds_module(monkeypatch)
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stderr=f"{sys.executable}: No module named pyflakes\n",
    )
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)

    assert unused_mod._try_pyflakes(tmp_path, "all") is None

    lang = _lang()
    issues, potentials = phase_unused(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["unused"]
    assert record["status"] == "reduced"
    assert record["reason"] == "tool_execution_refused"
    assert lang.coverage_warnings == [record]


def test_a_crashing_pyflakes_install_is_a_refusal(tmp_path, monkeypatch):
    """A traceback means the run never completed, even with output on stdout."""
    _pyflakes_finds_module(monkeypatch)
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stdout="src/app.py:1:1: 'os' imported but unused\n",
        stderr=(
            "Traceback (most recent call last):\n"
            '  File "<frozen runpy>", line 198, in _run_module_as_main\n'
            "ModuleNotFoundError: No module named 'pyflakes.api'\n"
        ),
    )

    assert unused_mod._try_pyflakes(tmp_path, "all") is None


def test_pyflakes_exit_one_with_no_output_is_a_refusal(tmp_path, monkeypatch):
    """Exit 1 with an empty capture is a truncated report, not a clean run."""
    _pyflakes_finds_module(monkeypatch)
    _pyflakes_run(monkeypatch, returncode=1)

    assert unused_mod._try_pyflakes(tmp_path, "all") is None


def test_pyflakes_exit_one_findings_are_kept(tmp_path, monkeypatch):
    """A legitimate finding on exit 1 is a completed run, not a refusal.

    The line is literal pyflakes 4.1.0 output (``path:line:col: message``).
    """
    _pyflakes_finds_module(monkeypatch)
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stdout="src/app.py:1:1: 'os' imported but unused\n",
    )

    assert unused_mod._try_pyflakes(tmp_path, "imports") == [
        {
            "file": "src/app.py",
            "line": 1,
            "col": 1,
            "name": "os",
            "category": "imports",
        }
    ]


def test_non_unused_pyflakes_diagnostics_are_a_completed_run(
    tmp_path, monkeypatch
):
    """Exit 1 with only messages this detector ignores is still a clean check.

    ``undefined name`` (F821) is real pyflakes output that
    ``_parse_pyflakes_lines`` does not extract. Refusing on "no parsed
    entries" would turn a completed check into a fabricated coverage gap.
    """
    _pyflakes_finds_module(monkeypatch)
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stdout="src/app.py:3:12: undefined name 'missing'\n",
    )
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)

    assert unused_mod._try_pyflakes(tmp_path, "all") == []
    entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "all")
    assert entries == []
    assert reason is None


def test_truncated_pyflakes_report_is_a_refusal(tmp_path, monkeypatch):
    """Findings cut at the capture cap are a prefix, not a completed run."""
    _find_spec(monkeypatch, ruff=False, pyflakes=True)
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stdout="src/app.py:1:1: 'os' imported but unused\n",
        output_truncated=True,
    )

    assert unused_mod._try_pyflakes(tmp_path, "imports") is None


def test_ruff_refused_and_pyflakes_missing_surfaces_consent(
    tmp_path, monkeypatch
):
    """The ruff module launcher is refused and pyflakes is absent: the reason
    is the consent detail, never install advice for a policy denial."""
    (tmp_path / "app.py").write_text("import os\n", encoding="utf-8")
    _find_spec(monkeypatch, ruff=True, pyflakes=False)
    monkeypatch.setattr(ruff_cli, "run_bounded", _must_not_spawn)
    monkeypatch.setattr(unused_mod, "run_bounded", _must_not_spawn)

    with runtime_scope(_untrusted()):
        entries, total, reason = unused_mod.detect_unused_result(tmp_path, "all")

    assert entries == []
    assert total == 1
    assert reason == _CONSENT


def test_ruff_missing_and_pyflakes_refused_surfaces_consent(
    tmp_path, monkeypatch
):
    """No ruff binary resolves and pyflakes is refused: the reason is the
    pyflakes consent detail, not a generic missing-linter message."""
    (tmp_path / "app.py").write_text("import os\n", encoding="utf-8")
    _find_spec(monkeypatch, ruff=False, pyflakes=True)
    monkeypatch.setattr(
        unused_mod, "resolve_tool_path", lambda tool, root, **k: None
    )
    monkeypatch.setattr(unused_mod, "run_bounded", _must_not_spawn)

    with runtime_scope(_untrusted()):
        entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "all")

    assert entries == []
    assert reason == _CONSENT


def test_a_refused_ruff_falls_back_to_a_pyflakes_answer(tmp_path, monkeypatch):
    """One linter refused, the other answered: the scan is measured by the
    fallback, so the reason is None -- a refusal never poisons a real run."""
    entry = {
        "file": "src/app.py",
        "line": 1,
        "col": 1,
        "name": "os",
        "category": "imports",
    }
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
    monkeypatch.setattr(
        unused_mod, "_try_pyflakes", lambda path, category: [dict(entry)]
    )

    with runtime_scope(_untrusted()):
        entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "all")

    assert entries == [entry]
    assert reason is None


def test_both_refused_records_consent_remediation_not_install(
    tmp_path, monkeypatch
):
    """Real launchers, both refused: the phase record carries the consent
    detail as remediation, publishes no potential, and never reads clean."""
    (tmp_path / "app.py").write_text("import os\n", encoding="utf-8")
    _find_spec(monkeypatch, ruff=True, pyflakes=True)
    monkeypatch.setattr(ruff_cli, "run_bounded", _must_not_spawn)
    monkeypatch.setattr(unused_mod, "run_bounded", _must_not_spawn)
    lang = _lang()

    with runtime_scope(_untrusted()):
        issues, potentials = phase_unused(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["unused"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "tool_execution_refused"
    assert record["remediation"] == _CONSENT
    assert "pip install" not in record["remediation"]
    assert lang.coverage_warnings == [record]


def test_unused_token_shared_across_flavours_remediation_distinguishes(
    tmp_path, monkeypatch
):
    """Documented mapping (docs/reference/trust.md): the ``unused`` coverage
    ``reason`` token is ``tool_execution_refused`` for BOTH the consent
    flavour and the missing-linter flavour; only ``remediation``
    distinguishes them. Pinning the sharing stops a future reader from
    treating the token alone as proof consent was denied."""
    _stub_checked(monkeypatch, ([], 3, _REFUSAL))
    missing_lang = _lang()
    phase_unused(tmp_path, missing_lang)
    missing = missing_lang.detector_coverage["unused"]

    _stub_checked(monkeypatch, ([], 3, _CONSENT))
    consent_lang = _lang()
    phase_unused(tmp_path, consent_lang)
    consent = consent_lang.detector_coverage["unused"]

    assert missing["reason"] == consent["reason"] == "tool_execution_refused"
    assert missing["remediation"] == _REFUSAL
    assert "pip install ruff" in missing["remediation"]
    assert consent["remediation"] == _CONSENT
    assert "--allow-tool-execution" in consent["remediation"]


def test_truncated_ruff_falls_back_to_pyflakes_findings(tmp_path, monkeypatch):
    """A truncated ruff report is incomplete, so pyflakes answers instead:
    the findings are measured and no refusal is announced."""
    _find_spec(monkeypatch, ruff=True, pyflakes=True)
    monkeypatch.setattr(
        ruff_cli,
        "run_bounded",
        lambda cmd, **kw: BoundedCompletedProcess(
            cmd, 0, "[]", "", output_truncated=True
        ),
    )
    _pyflakes_run(
        monkeypatch,
        returncode=1,
        stdout="src/app.py:1:1: 'os' imported but unused\n",
    )

    entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "imports")

    assert entries == [
        {
            "file": "src/app.py",
            "line": 1,
            "col": 1,
            "name": "os",
            "category": "imports",
        }
    ]
    assert reason is None
