"""Position-free issue identities (contract §3 mint sites + §2 occurrence pass).

Each family is exercised at its mint site with a hermetic tmp_path fixture:
the id shape is asserted, and a line-shift rescan proves the id survives
unrelated edits above the finding. ``suffix_occurrences`` unit tests cover
the occurrence pass directly.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from amussis.engine.contracts.issues import suffix_occurrences
from amussis.languages._framework.generic_parts.parsers import parse_gnu, parse_ktlint
from amussis.languages._framework.generic_parts.tool_factories import tool_entry_name
from amussis.languages._framework.issue_factories import make_unused_issues


def _notice(_msg: str) -> None:
    pass


def _ids(issues: list[dict]) -> list[str]:
    return [issue["id"] for issue in issues]


# ── §3 unused (shared py+TS factory) ───────────────────────────────────


def test_unused_strips_line_from_name():
    entries = [
        {"file": "src/a.py", "name": "os", "line": 3, "category": "imports"},
        {"file": "src/a.py", "name": "tmp_var", "line": 9, "category": "vars"},
    ]
    issues = make_unused_issues(entries, _notice)
    assert _ids(issues) == ["unused::src/a.py::os", "unused::src/a.py::tmp_var"]
    # Lines stay in detail for display/SARIF.
    assert issues[0]["detail"] == {"line": 3, "category": "imports"}


def test_unused_same_symbol_twins_rely_on_occurrence_pass():
    """Import/var twins on one symbol mint the same bare id; the scan-level
    occurrence pass (not the name) keeps them distinct as bare + #2."""
    entries = [
        {"file": "src/a.py", "name": "x", "line": 1, "category": "imports"},
        {"file": "src/a.py", "name": "x", "line": 5, "category": "vars"},
    ]
    issues = make_unused_issues(entries, _notice)
    assert _ids(issues) == ["unused::src/a.py::x", "unused::src/a.py::x"]
    out = suffix_occurrences([dict(i) for i in issues])
    assert sorted(i["id"] for i in out) == ["unused::src/a.py::x", "unused::src/a.py::x#2"]
    by_id = {i["id"]: i["detail"]["line"] for i in out}
    assert by_id["unused::src/a.py::x"] == 1


# ── §3 generic tool smells ─────────────────────────────────────────────


def test_tool_entry_name_drops_line_and_column():
    """{smell}::{sha1(message)[:8]} — no line/col parts."""
    entry = {"file": "a.c", "line": 12, "column": 4, "message": "bad thing"}
    digest = hashlib.sha1("bad thing".encode()).hexdigest()[:8]
    assert tool_entry_name(entry, "gnu_issue") == f"gnu_issue::{digest}"


def test_tool_entry_name_explicit_id_wins():
    entry = {"file": "a.kt", "line": 3, "message": "m", "id": "ktlint_violation::r::abc"}
    assert tool_entry_name(entry, "anything") == "ktlint_violation::r::abc"


def test_tool_entry_name_line_shift_stable():
    before = tool_entry_name({"file": "a.c", "line": 1, "message": "same"}, "s")
    after = tool_entry_name({"file": "a.c", "line": 99, "message": "same"}, "s")
    assert before == after


def test_gnu_parser_entries_carry_no_positional_identity(set_project_root, tmp_path):
    """End-to-end shape via the gnu parser feeding tool_entry_name."""
    output = "src/main.c:12:5: warning: unused thing [gnu_issue]\n"
    entries = parse_gnu(output, tmp_path)
    assert len(entries) == 1
    name = tool_entry_name(entries[0], "gnu_issue")
    digest = hashlib.sha1(entries[0]["message"].encode()).hexdigest()[:8]
    assert name == f"gnu_issue::{digest}"


def test_generic_tool_issue_detail_carries_line(tmp_path, set_project_root, monkeypatch):
    """Parser output through make_tool_phase: detail.line from the entry.

    Feeds real gnu parser output via the runner seam (parser called with
    the fake tool's stdout), so the parser→phase mint is exercised
    end-to-end. Note: parse_gnu's regex drops the column, so same-line
    gnu twins cannot col-sort — they keep parser order (stable).
    """
    from amussis.languages._framework.generic_parts import tool_factories
    from amussis.languages._framework.generic_parts.parsers import parse_gnu
    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult

    seen_capabilities = []

    def _fake_run(cmd, path, parser, *, capabilities=None):
        seen_capabilities.append(capabilities)
        output = "src/main.c:12:5: unused thing\nsrc/main.c:3:1: unused thing\n"
        return ToolRunResult(
            entries=parser(output, path), status="ok", returncode=0
        )

    monkeypatch.setattr(tool_factories, "run_tool_result", _fake_run)
    phase = tool_factories.make_tool_phase("GNU", "gnu-tool", "gnu", "gnu_issue", 3)
    lang = MagicMock()
    lang.exclusions = ()
    issues, _ = phase.run(tmp_path, lang)
    assert seen_capabilities == [None]
    digest = hashlib.sha1("unused thing".encode()).hexdigest()[:8]
    assert [i["id"] for i in issues] == [f"gnu_issue::src/main.c::gnu_issue::{digest}"] * 2
    assert [i["detail"]["line"] for i in issues] == [12, 3]
    out = suffix_occurrences([dict(i) for i in issues])
    # In-place re-key: list order preserved, earlier line keeps the bare id.
    assert out[0]["detail"]["line"] == 12 and out[0]["id"].endswith(f"::{digest}#2")
    assert out[1]["detail"]["line"] == 3 and out[1]["id"].endswith(f"::{digest}")


# ── §3 ktlint ──────────────────────────────────────────────────────────


def test_ktlint_id_is_rule_and_message_digest():
    payload = [
        {
            "file": "src/main/Foo.kt",
            "errors": [
                {"line": 10, "column": 5, "message": "Newline expected", "rule": "standard:class-signature"},
            ],
        }
    ]
    entries = parse_ktlint(json.dumps(payload), Path("."))
    digest = hashlib.sha1("Newline expected".encode()).hexdigest()[:8]
    assert entries[0]["id"] == f"ktlint_violation::standard:class-signature::{digest}"
    assert entries[0]["line"] == 10
    assert entries[0]["detail"] == {"rule": "standard:class-signature", "column": 5}


def test_ktlint_id_line_shift_stable():
    def _entries(line: int) -> list[dict]:
        payload = [{"file": "a.kt", "errors": [{"line": line, "column": 1, "message": "m", "rule": "r1"}]}]
        return parse_ktlint(json.dumps(payload), Path("."))

    assert _entries(1)[0]["id"] == _entries(42)[0]["id"]


# ── §3 treesitter phases ───────────────────────────────────────────────


def _ts_phase_run(phase, tmp_path: Path, files: list[str]):
    mock_lang = MagicMock()
    mock_lang.file_finder.return_value = files
    mock_lang.zone_map = None
    return phase.run(tmp_path, mock_lang)


@pytest.mark.skipif(
    not __import__("amussis.languages._framework.treesitter", fromlist=["is_available"]).is_available(),
    reason="tree-sitter not available",
)
class TestTreesitterMintShapes:
    def test_unused_import_symbol_shape_and_line_shift(self, tmp_path, set_project_root):
        from amussis.languages._framework.treesitter import JS_SPEC
        from amussis.languages._framework.treesitter.phases import make_unused_imports_phase

        phase = make_unused_imports_phase(JS_SPEC)
        f = tmp_path / "main.js"
        f.write_text('import unused from "x";\nconsole.log("hi");\n')
        issues, _ = _ts_phase_run(phase, tmp_path, [str(f)])
        assert len(issues) == 1
        assert issues[0]["id"].endswith("::unused_import::unused")
        before = issues[0]["id"]

        f.write_text('// header\nimport unused from "x";\nconsole.log("hi");\n')
        issues, _ = _ts_phase_run(phase, tmp_path, [str(f)])
        assert len(issues) == 1
        assert issues[0]["id"] == before

    def test_empty_catch_bare_kind_and_line_in_detail(self, tmp_path, set_project_root):
        from amussis.languages._framework.treesitter import JS_SPEC
        from amussis.languages._framework.treesitter.phases import make_ast_smells_phase

        phase = make_ast_smells_phase(JS_SPEC)
        f = tmp_path / "main.js"
        f.write_text("try { risky(); } catch (e) {}\n")
        issues, _ = _ts_phase_run(phase, tmp_path, [str(f)])
        catches = [i for i in issues if i["detector"] == "smells" and "empty_catch" in i["id"]]
        assert catches
        assert catches[0]["id"].endswith("::empty_catch")
        assert catches[0]["detail"].get("line") == 1

    def test_cohesion_bare_kind_no_duplicated_path(self, tmp_path, set_project_root):
        from amussis.languages._framework.treesitter.specs.compiled import GO_SPEC
        from amussis.languages._framework.treesitter.phases import make_cohesion_phase

        phase = make_cohesion_phase(GO_SPEC)
        # Three disconnected call clusters, padded with functions past the
        # phase's 200-LOC floor (loc counts function bodies).
        code = "package main\n"
        code += "func authLogin() { authValidate() }\n"
        code += "func authValidate() { authHash() }\n"
        code += "func authHash() { _ = 1 }\n\n"
        code += "func dbConnect() { dbQuery() }\n"
        code += "func dbQuery() { dbParse() }\n"
        code += "func dbParse() { _ = 1 }\n\n"
        code += "func httpServe() { httpRoute() }\n"
        code += "func httpRoute() { httpRespond() }\n"
        code += "func httpRespond() { _ = 1 }\n\n"
        code += "".join(f"func pad{i}() {{\n _ = {i}\n}}\n" for i in range(80))
        f = tmp_path / "mixed.go"
        f.write_text(code)
        issues, _ = _ts_phase_run(phase, tmp_path, [str(f)])
        cohesion = [i for i in issues if i["detector"] == "responsibility_cohesion"]
        assert len(cohesion) == 1
        assert cohesion[0]["id"].endswith("::cohesion")
        assert "mixed.go::cohesion::" not in cohesion[0]["id"]


# ── §3 security (rules + bandit) ───────────────────────────────────────


def test_security_entry_single_path_content_digest():
    from amussis.engine.detectors.security import rules as rules_mod

    entry = rules_mod.make_security_entry(
        "src/app.py",
        7,
        "token = 'AKIAIOSFODNN7EXAMPLE'",
        rules_mod.SecurityRule(
            check_id="hardcoded_secret_value",
            summary="x",
            severity="high",
            confidence="high",
            remediation="r",
        ),
    )
    digest = hashlib.sha256("token = 'AKIAIOSFODNN7EXAMPLE'".encode()).hexdigest()[:16]
    assert entry["name"] == f"security::hardcoded_secret_value::{digest}"
    assert entry["detail"]["content"] == "token = 'AKIAIOSFODNN7EXAMPLE'"
    assert entry["detail"]["line"] == 7


def test_security_entry_occurrence_slug_after_digest():
    from amussis.engine.detectors.security import rules as rules_mod

    rule = rules_mod.SecurityRule(
        check_id="hardcoded_secret_value",
        summary="x",
        severity="high",
        confidence="high",
        remediation="r",
    )
    entry = rules_mod.make_security_entry(
        "src/app.py", 7, "secret-content", rule, occurrence="1-aws-access-key"
    )
    digest = hashlib.sha256("secret-content".encode()).hexdigest()[:16]
    assert entry["name"] == f"security::hardcoded_secret_value::{digest}::1-aws-access-key"


def test_security_entry_line_shift_stable():
    from amussis.engine.detectors.security import rules as rules_mod

    rule = rules_mod.SecurityRule(
        check_id="hardcoded_secret_value",
        summary="x",
        severity="high",
        confidence="high",
        remediation="r",
    )
    a = rules_mod.make_security_entry("src/app.py", 3, "same content", rule)
    b = rules_mod.make_security_entry("src/app.py", 30, "same content", rule)
    assert a["name"] == b["name"]


def test_bandit_entry_single_path_content_digest():
    from amussis.engine.contracts.zones import Zone
    from amussis.languages.python.detectors import bandit_adapter as adapter_mod

    class _Prod:
        def get(self, _path):
            return Zone.PRODUCTION

    result = {
        "filename": "src/app.py",
        "test_id": "B608",
        "issue_severity": "MEDIUM",
        "issue_confidence": "MEDIUM",
        "line_number": 12,
        "issue_text": "hardcoded sql",
        "test_name": "hardcoded_sql",
        "code": "q = f'SELECT * FROM {t}'",
        "more_info": "https://example.test",
    }
    entry = adapter_mod._to_security_entry(result, _Prod())
    assert entry is not None
    digest = hashlib.sha256("q = f'SELECT * FROM {t}'".encode()).hexdigest()[:16]
    assert entry["name"] == f"security::B608::{digest}"
    assert entry["detail"]["line"] == 12
    assert entry["detail"]["content"] == "q = f'SELECT * FROM {t}'"


def test_bandit_entry_line_shift_stable():
    from amussis.engine.contracts.zones import Zone
    from amussis.languages.python.detectors import bandit_adapter as adapter_mod

    class _Prod:
        def get(self, _path):
            return Zone.PRODUCTION

    base = {
        "filename": "src/app.py",
        "test_id": "B108",
        "issue_severity": "MEDIUM",
        "issue_confidence": "MEDIUM",
        "issue_text": "hardcoded temp",
        "test_name": "hardcoded_tmp_directory",
        "code": "x = '/tmp/demo'",
        "more_info": "https://example.test",
    }
    a = adapter_mod._to_security_entry(
        {**base, "line_number": 10,
         "code": "9 before = 1\n10 x = '/tmp/demo'\n11 after = 2\n"}, _Prod())
    b = adapter_mod._to_security_entry(
        {**base, "line_number": 40,
         "code": "39 before = 1\n40 x = '/tmp/demo'\n41 after = 2\n"}, _Prod())
    plain = adapter_mod._to_security_entry(
        {**base, "line_number": 1, "code": "x = '/tmp/demo'"}, _Prod())
    numbered = adapter_mod._to_security_entry(
        {**base, "line_number": 1, "code": "1 x = '/tmp/demo'"}, _Prod())
    assert a is not None and b is not None
    assert plain is not None and numbered is not None
    assert a["name"] == b["name"]
    assert plain["name"] == numbered["name"]


# ── §3 cxx security_tools ──────────────────────────────────────────────


def test_cxx_security_tool_name_shape():
    from amussis.languages.cxx.detectors import security_tools as st

    entry = {
        "source": "clang-tidy",
        "check_id": "clang-analyzer-security.insecureAPI.strcpy",
        "message": "Call to 'strcpy' is insecure",
        "file": "src/main.cpp",
        "line": 9,
        "severity": "warning",
    }
    converted = st._normalize_tool_entry(entry)
    assert converted is not None
    assert converted["name"] == "security::unsafe_c_string::strcpy"
    assert converted["detail"]["line"] == 9


def test_cxx_security_tool_name_line_shift_stable():
    from amussis.languages.cxx.detectors import security_tools as st

    def _conv(line: int):
        return st._normalize_tool_entry(
            {
                "source": "clang-tidy",
                "check_id": "clang-analyzer-security.insecureAPI.strcpy",
                "message": "Call to 'strcpy' is insecure",
                "file": "src/main.cpp",
                "line": line,
                "severity": "warning",
            }
        )

    a, b = _conv(1), _conv(77)
    assert a is not None and b is not None
    assert a["name"] == b["name"]


# ── §3 cppcheck ────────────────────────────────────────────────────────


def test_cppcheck_name_drops_line(tmp_path, monkeypatch, set_project_root):
    """Behavioral: phase_cppcheck_issue mints {id}::{md5(msg)[:8]}, line in detail."""
    from types import SimpleNamespace

    from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
    from amussis.languages.cxx import phases as cxx_phases

    message = "Using 'system' can be unsafe"

    def _run(line: int):
        monkeypatch.setattr(
            cxx_phases, "find_cxx_files", lambda _p: ["src/a.cpp"], raising=True
        )

        def _fake(cmd, path, parser, **_kw):
            return ToolRunResult(
                entries=[{"file": "src/a.cpp", "line": line, "message": message}],
                status="ok",
                returncode=1,
            )

        monkeypatch.setattr(cxx_phases, "run_tool_result", _fake, raising=True)

        def _fake_argv(tool, args, path, parser, **kw):
            return _fake(shlex.join([tool, *args]), path, parser, **kw)

        monkeypatch.setattr(cxx_phases, "run_tool_argv", _fake_argv, raising=True)
        lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
        issues, _ = cxx_phases.phase_cppcheck_issue(tmp_path, lang)
        assert len(issues) == 1
        return issues[0]

    digest = hashlib.md5(message.encode(), usedforsecurity=False).hexdigest()[:8]
    first = _run(8)
    assert first["id"] == f"cppcheck_issue::src/a.cpp::cppcheck_issue::{digest}"
    assert first["detail"] == {"line": 8}
    # Line-shift stable: same message at a later line mints the same id.
    assert _run(40)["id"] == first["id"]


def test_dict_keys_mint_shapes_behavioral(tmp_path, monkeypatch, set_project_root):
    """phase_dict_keys: variable form unchanged, key form + drift drop the line."""
    from types import SimpleNamespace

    from amussis.languages.python import phases_quality as pq

    flow = [
        {
            "file": "a.py", "kind": "missing_key", "variable": "cfg", "key": "timeout",
            "tier": 3, "confidence": "medium", "summary": "s", "line": 4,
        },
        {
            "file": "a.py", "kind": "missing_key", "key": "timeout",
            "tier": 3, "confidence": "medium", "summary": "s", "line": 9,
        },
    ]
    drift = [
        {
            "file": "a.py", "key": "analyzer_id", "tier": 3,
            "confidence": "medium", "summary": "s", "line": 12, "detail": "d",
        }
    ]
    monkeypatch.setattr(pq.dict_keys_detector_mod, "detect_dict_key_flow", lambda _p: (flow, 1))
    monkeypatch.setattr(
        pq, "detect_schema_drift_with_semantic_corrections", lambda _p: (drift, 1, [])
    )
    lang = SimpleNamespace(zone_map=None, semantic_corrections={})
    issues, _ = pq.phase_dict_keys(tmp_path, lang)
    ids = [i["id"] for i in issues]
    assert "dict_keys::a.py::missing_key::cfg::timeout" in ids
    assert "dict_keys::a.py::missing_key::timeout" in ids
    assert "dict_keys::a.py::schema_drift::analyzer_id" in ids
    assert all("::12" not in i and "::9" not in i for i in ids)


# ── §3 phases_quality / schema_drift ───────────────────────────────────


def test_dict_keys_corrections_keyed_by_bare_id(tmp_path, monkeypatch, set_project_root):
    """Semantic corrections key on the position-free id (line kept in evidence)."""
    from types import SimpleNamespace

    from amussis.languages.python import phases_quality as pq

    correction = {
        "file": "schemas.py", "line": 12, "key": "analyzer_id", "tier": 3,
        "confidence": "medium", "summary": "Legacy-only schema drift",
        "comparison_scope": "schema-constructor:ValidationSchema",
        "rule": "python.dict_keys.schema_drift.schema_constructor_scope.v1",
    }
    monkeypatch.setattr(pq.dict_keys_detector_mod, "detect_dict_key_flow", lambda _p: ([], 1))
    monkeypatch.setattr(
        pq, "detect_schema_drift_with_semantic_corrections",
        lambda _p: ([], 1, [correction]),
    )
    lang = SimpleNamespace(zone_map=None, semantic_corrections={})
    pq.phase_dict_keys(tmp_path, lang)
    (cid, record), = lang.semantic_corrections.items()
    assert cid.endswith("::schema_drift::analyzer_id")
    assert record["line"] == "12"


# ── Phase-level unused (real detector entry shapes) ────────────────────


def _lang_stub(**kw):
    from unittest.mock import MagicMock

    lang = MagicMock()
    lang.zone_map = kw.get("zone_map")
    lang.semantic_corrections = {}
    lang.detector_coverage = {}
    lang.coverage_warnings = []
    return lang


class TestPythonUnusedPhaseShapes:
    def test_ruff_path_line_shift_stable(self, tmp_path, monkeypatch, set_project_root):
        """Real ruff-diagnostic parser output through phase_unused."""
        from amussis.languages.python import phases as py_phases
        from amussis.languages.python.detectors.unused import _parse_ruff_diagnostics

        f = tmp_path / "mod.py"

        def _run() -> list[dict]:
            entries = _parse_ruff_diagnostics(
                [
                    {
                        "code": "F401",
                        "filename": str(f),
                        "message": "`os` imported but unused",
                        "location": {"row": 1, "column": 1},
                    }
                ],
                category="all",
            )
            monkeypatch.setattr(
                py_phases.unused_detector_mod,
                "detect_unused_result",
                lambda _p: (entries, 1, None),
            )
            issues, _ = py_phases.phase_unused(tmp_path, _lang_stub())
            return issues

        f.write_text("import os\nprint('x')\n")
        first = _run()
        assert [i["id"] for i in first] == ["unused::mod.py::os"]
        # Line-shift: prepend an unrelated line; id must not move.
        f.write_text("# header\nimport os\nprint('x')\n")
        shifted = _parse_ruff_diagnostics(
            [
                {
                    "code": "F401",
                    "filename": str(f),
                    "message": "`os` imported but unused",
                    "location": {"row": 2, "column": 1},
                }
            ],
            category="all",
        )
        monkeypatch.setattr(
            py_phases.unused_detector_mod,
            "detect_unused_result",
            lambda _p: (shifted, 1, None),
        )
        issues, _ = py_phases.phase_unused(tmp_path, _lang_stub())
        assert [i["id"] for i in issues] == [i["id"] for i in first]

    def test_pyflakes_path_same_shape(self, tmp_path, monkeypatch, set_project_root):
        """Real pyflakes-line parser output through phase_unused."""
        from amussis.languages.python import phases as py_phases
        from amussis.languages.python.detectors.unused import _parse_pyflakes_lines

        entries = _parse_pyflakes_lines(
            ["mod.py:3:1: 'os' imported but unused"], category="all"
        )
        monkeypatch.setattr(
            py_phases.unused_detector_mod,
            "detect_unused_result",
            lambda _p: (entries, 1, None),
        )
        issues, _ = py_phases.phase_unused(tmp_path, _lang_stub())
        assert [i["id"] for i in issues] == ["unused::mod.py::os"]
        assert issues[0]["detail"]["line"] == 3


class TestTypeScriptUnusedPhaseShape:
    def test_fallback_detector_through_phase_unused(self, tmp_path, set_project_root):
        """Real source-based TS detector (deno fallback path) through phase_unused."""
        from amussis.languages.typescript import phases_basic as ts_phases

        src = tmp_path / "supabase" / "functions"
        src.mkdir(parents=True)
        (src / "main.ts").write_text(
            "import { serve } from \"https://deno.land/std@0.177.0/http/server.ts\";\n"
            "const unusedVar = 1;\n"
            "console.log('hi');\n"
        )
        issues, _ = ts_phases.phase_unused(src, _lang_stub())
        ids = {i["id"] for i in issues}
        assert ids == {
            "unused::supabase/functions/main.ts::serve",
            "unused::supabase/functions/main.ts::unusedVar",
        }


# ── §2 occurrence pass ─────────────────────────────────────────────────


def _issue(issue_id: str, line: int, col: int = 1) -> dict:
    return {"id": issue_id, "detail": {"line": line, "col": col}}


class TestSuffixOccurrences:
    def test_singleton_pre_suffixed_id_normalizes_to_bare(self):
        out = suffix_occurrences([_issue("unused::a.py::os#2", 5)])
        assert out[0]["id"] == "unused::a.py::os"
        out = suffix_occurrences([_issue("unused::a.py::os#1", 5)])
        assert out[0]["id"] == "unused::a.py::os"

    def test_pre_suffixed_first_member_normalizes_to_bare(self):
        """A #2 that sorts first is rewritten to the bare id (no collision)."""
        issues = [
            _issue("unused::a.py::os#2", 9),
            _issue("unused::a.py::os", 2),
        ]
        out = suffix_occurrences(issues)
        by_id = {i["id"]: i["detail"]["line"] for i in out}
        assert by_id == {"unused::a.py::os": 2, "unused::a.py::os#2": 9}

    def test_reversed_order_idempotent(self):
        issues = [_issue("unused::a.py::os", 5), _issue("unused::a.py::os", 1)]
        once = suffix_occurrences([dict(i) for i in issues])
        reversed_input = [dict(i) for i in reversed(once)]
        twice = suffix_occurrences(reversed_input)
        by_id = {i["id"]: i["detail"]["line"] for i in twice}
        assert by_id == {"unused::a.py::os": 1, "unused::a.py::os#2": 5}
    def test_two_same_id_bare_plus_2_sorted_by_line(self):
        issues = [_issue("unused::a.py::os", 9), _issue("unused::a.py::os", 2)]
        out = suffix_occurrences(issues)
        assert [i["id"] for i in out] == ["unused::a.py::os#2", "unused::a.py::os"]
        # First (bare) member is the earlier line.
        assert out[1]["detail"]["line"] == 2

    def test_three_same_id(self):
        issues = [
            _issue("unused::a.py::os", 30),
            _issue("unused::a.py::os", 10),
            _issue("unused::a.py::os", 20),
        ]
        out = suffix_occurrences(issues)
        assert sorted(i["id"] for i in out) == [
            "unused::a.py::os",
            "unused::a.py::os#2",
            "unused::a.py::os#3",
        ]
        by_id = {i["id"]: i["detail"]["line"] for i in out}
        assert by_id["unused::a.py::os"] == 10
        assert by_id["unused::a.py::os#2"] == 20
        assert by_id["unused::a.py::os#3"] == 30

    def test_idempotent(self):
        issues = [_issue("unused::a.py::os", 5), _issue("unused::a.py::os", 1)]
        once = suffix_occurrences(issues)
        twice = suffix_occurrences([dict(i) for i in once])
        assert [i["id"] for i in twice] == [i["id"] for i in once]

    def test_distinct_symbols_untouched(self):
        issues = [_issue("unused::a.py::os", 1), _issue("unused::a.py::sys", 1)]
        out = suffix_occurrences(issues)
        assert [i["id"] for i in out] == ["unused::a.py::os", "unused::a.py::sys"]

    def test_col_breaks_line_ties(self):
        issues = [_issue("unused::a.py::os", 4, col=9), _issue("unused::a.py::os", 4, col=2)]
        out = suffix_occurrences(issues)
        by_id = {i["id"]: i["detail"]["col"] for i in out}
        assert by_id["unused::a.py::os"] == 2
        assert by_id["unused::a.py::os#2"] == 9

    def test_missing_detail_sorts_last_and_stays_stable(self):
        bare = {"id": "unused::a.py::os"}
        lined = _issue("unused::a.py::os", 3)
        out = suffix_occurrences([bare, lined])
        assert [i["id"] for i in out] == ["unused::a.py::os#2", "unused::a.py::os"]

    def test_unused_factory_plus_occurrence_end_to_end(self):
        """Two identical os imports → bare + #2 after the occurrence pass."""
        entries = [
            {"file": "src/a.py", "name": "os", "line": 8, "category": "imports"},
            {"file": "src/a.py", "name": "os", "line": 2, "category": "imports"},
        ]
        issues = make_unused_issues(entries, _notice)
        out = suffix_occurrences([dict(i) for i in issues])
        assert sorted(i["id"] for i in out) == ["unused::src/a.py::os", "unused::src/a.py::os#2"]
        by_id = {i["id"]: i["detail"]["line"] for i in out}
        assert by_id["unused::src/a.py::os"] == 2
        assert by_id["unused::src/a.py::os#2"] == 8
