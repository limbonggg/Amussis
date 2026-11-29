"""Regression tests for Bash source import detection."""

from __future__ import annotations

import textwrap

import pytest

from amussis.languages._framework.treesitter import is_available

pytestmark = pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)


def _detect(tmp_path, contents: str, libraries: dict[str, str] | None = None):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )
    from amussis.languages._framework.treesitter.specs.scripting import BASH_SPEC

    for lib_name, lib_contents in (libraries or {}).items():
        (tmp_path / lib_name).write_text(textwrap.dedent(lib_contents).lstrip())
    script = tmp_path / "script.sh"
    script.write_text(textwrap.dedent(contents).lstrip())
    # The parse cache confines reads to the project root; the fixture tree is
    # that root here, exactly as it is for a real scan.
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        entries, _ = detect_unused_imports([str(script)], BASH_SPEC)
    return entries


_LIB_ACCEPTANCE = """
    #!/usr/bin/env bash
    API=${API:-http://localhost:8080}
    export TOKEN="abc"
    declare -r LIMIT=5
    function legacy_helper {
      local inner=1
      echo "$inner"
    }
    require_server() {
      curl -fsS "$API/health" >/dev/null
    }
"""


def test_bash_shell_flags_are_not_imports(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        set -euo pipefail
        curl -fsS https://example.com >/dev/null
        find . -name '*.tmp' -delete
        cut -d: -f2 /etc/passwd
        """,
    )

    assert findings == []


def test_bash_unused_source_directive_is_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./helpers.sh
        echo body
        """,
    )

    assert [entry["name"] for entry in findings] == ["helpers"]


def test_bash_unused_dot_source_directive_is_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        . ./extras.sh
        echo body
        """,
    )

    assert [entry["name"] for entry in findings] == ["extras"]


def test_bash_source_extra_arguments_are_not_imports(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./helpers.sh foo bar
        . ./extras.sh arg
        echo body
        """,
    )

    names = {entry["name"] for entry in findings}
    assert names == {"extras", "helpers"}
    assert "foo" not in names
    assert "bar" not in names
    assert "arg" not in names


def test_bash_used_source_directive_is_not_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./helpers.sh
        helpers
        """,
    )

    assert findings == []


def test_bash_source_calling_library_function_is_not_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        set -euo pipefail
        cd "$(dirname "$0")"
        source ./lib-acceptance.sh
        require_server
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert findings == []


def test_bash_source_using_function_keyword_definition_is_not_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./lib-acceptance.sh
        legacy_helper
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert findings == []


def test_bash_source_using_library_variable_is_not_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./lib-acceptance.sh
        curl -fsS "$API/workflows" >/dev/null
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert findings == []


def test_bash_source_using_exported_variable_is_not_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./lib-acceptance.sh
        echo "token: ${TOKEN}"
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert findings == []


def test_bash_source_with_no_library_symbol_used_is_flagged(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./lib-acceptance.sh
        echo body
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert [entry["name"] for entry in findings] == ["lib-acceptance"]


def test_bash_source_local_variable_in_library_function_is_not_usage(tmp_path):
    findings = _detect(
        tmp_path,
        """
        #!/bin/bash
        source ./lib-acceptance.sh
        inner=2
        echo "$inner"
        """,
        libraries={"lib-acceptance.sh": _LIB_ACCEPTANCE},
    )

    assert [entry["name"] for entry in findings] == ["lib-acceptance"]

@pytest.mark.parametrize("decoy_in_cwd", [False, True])
def test_a_sourced_library_is_read_from_the_project_root_not_the_cwd(
    tmp_path, monkeypatch, decoy_in_cwd
):
    """The sourced file must be anchored at the project root, not the CWD.

    ``lang.file_finder`` hands every phase a *project-root-relative* discovery
    key (``base/discovery/source.py`` builds them with ``safe_relpath(full,
    project_root)``), and the tree-sitter parse cache resolves those keys
    against the project root (``ParseTreeCache.resolve`` — its docstring names
    this exact situation).  This module instead passed the key straight to the
    resolver and then ran the answer through ``os.path.abspath``, both of which
    anchor at the process CWD.  A scan run from any other directory therefore
    failed to find the sourced library — or, worse, read a same-named file
    *there* — and reported a used ``source`` directive as unused.

    Both failure modes are covered: with no decoy the resolver simply cannot
    find the file, and with a decoy it finds the wrong one.
    """
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )
    from amussis.languages._framework.treesitter.specs.scripting import BASH_SPEC

    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "scripts" / "lib.sh").write_text(
        "#!/bin/bash\nrequire_server() {\n  echo checking\n}\n"
    )
    (project / "scripts" / "a.sh").write_text(
        "#!/bin/bash\nsource ./lib.sh\nrequire_server\n"
    )

    # A different tree the process happens to be standing in.  With a decoy it
    # has the same relative layout, so CWD-anchored resolution reads its
    # library instead of the project's.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if decoy_in_cwd:
        (elsewhere / "scripts").mkdir()
        (elsewhere / "scripts" / "lib.sh").write_text(
            "#!/bin/bash\nunrelated_helper() {\n  :\n}\n"
        )

    monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    monkeypatch.chdir(elsewhere)

    # The discovery key is relative to the project root, even when the CWD is
    # not. ``require_server`` comes from the project's library, so the
    # ``source`` directive is used and must not be reported.
    findings, _ = detect_unused_imports(["scripts/a.sh"], BASH_SPEC)

    assert findings == []


def test_a_sourced_library_under_the_scan_root_is_resolved(tmp_path, monkeypatch):
    """A ``source`` directive resolves against the scan root, not the script dir.

    ``resolve_bash_source`` tries ``dirname(source_file)`` first, then the scan
    root. Passing ``dirname`` as the scan_path made the root fallback a no-op, so
    ``source lib/common.sh`` from a subdirectory script was falsely flagged
    unused. ``scan_path`` must carry the real scan root.
    """
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        detect_unused_imports,
    )
    from amussis.languages._framework.treesitter.specs.scripting import BASH_SPEC

    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    (project / "lib").mkdir()
    (project / "lib" / "common.sh").write_text(
        "#!/bin/bash\ndeploy_log() {\n  echo \"$1\"\n}\n"
    )
    script = project / "scripts" / "deploy.sh"
    script.write_text(
        "#!/bin/bash\nsource lib/common.sh\ndeploy_log \"hello\"\n"
    )

    monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    # The directive uses the project's library via the scan root, not the
    # script's own directory, so it is used and must not be reported.
    findings, _ = detect_unused_imports(
        [str(script)], BASH_SPEC, scan_path=str(project)
    )

    assert findings == []
