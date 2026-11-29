"""The test-to-source mapping must not depend on set iteration order.

Every language backend derived the production file for a test by scanning the
whole production set and returning the first basename match. A ``set`` of
strings iterates in hash order, which changes per interpreter run, so identical
scans disagreed about which files were untested -- and the coverage score moved
with them. On this repository ``languages/cxx/tests/test_commands.py`` resolved
to ``languages/rust/commands.py`` on one seed, ``languages/go/commands.py`` on
another, and ``app/commands/plan/triage/stages/commands.py`` on a third.

``production_set`` is only ever used through ``in`` and iteration, so a ``dict``
exercises the same code path with a *controlled* iteration order. Feeding the
same members in two different orders is therefore a deterministic stand-in for
two different hash seeds, with no subprocess and no seed dependence in the test
itself.
"""

from __future__ import annotations

import pytest

import amussis.languages.csharp.test_coverage as cs_cov
import amussis.languages.javascript.test_coverage as js_cov
import amussis.languages.php.test_coverage as php_cov
import amussis.languages.python.test_coverage as py_cov
import amussis.languages.typescript.test_coverage as ts_cov


def _both_orders(members: list[str]) -> list[dict[str, None]]:
    """Return the same members as two dicts whose iteration orders differ."""
    return [dict.fromkeys(members), dict.fromkeys(reversed(members))]


@pytest.mark.parametrize(
    ("module", "test_path", "production", "expected"),
    [
        (
            py_cov,
            "languages/cxx/tests/test_commands.py",
            [
                "languages/rust/commands.py",
                "app/commands/base.py",
                "languages/cxx/commands.py",
                "languages/go/commands.py",
            ],
            "languages/cxx/commands.py",
        ),
        (
            ts_cov,
            "src/billing/utils.test.ts",
            ["src/auth/utils.ts", "src/billing/utils.ts"],
            "src/billing/utils.ts",
        ),
        (
            js_cov,
            "src/billing/utils.test.js",
            ["src/auth/utils.js", "src/billing/utils.js"],
            "src/billing/utils.js",
        ),
        (
            cs_cov,
            "src/Billing/Utils.Tests.cs",
            ["src/Auth/Utils.cs", "src/Billing/Utils.cs"],
            "src/Billing/Utils.cs",
        ),
    ],
)
def test_exact_path_candidate_wins_in_every_iteration_order(
    module, test_path: str, production: list[str], expected: str
) -> None:
    """The same-named file beside the test beats same-named files elsewhere."""
    for production_set in _both_orders(production):
        assert module.map_test_to_source(test_path, production_set) == expected


def test_python_mapping_is_order_independent() -> None:
    """Guards the specific corpus case that moved the score between runs."""
    members = [
        "languages/rust/commands.py",
        "languages/go/commands.py",
        "languages/cxx/commands.py",
        "app/commands/plan/triage/stages/commands.py",
    ]
    results = {
        py_cov.map_test_to_source("languages/cxx/tests/test_commands.py", order)
        for order in _both_orders(members)
    }
    assert results == {"languages/cxx/commands.py"}


def test_php_path_mapping_beats_a_same_named_file_elsewhere() -> None:
    """PHP resolved ``UserTest.php`` by basename before consulting the path."""
    production = ["legacy/User.php", "app/Models/User.php"]
    for production_set in _both_orders(production):
        mapped = php_cov.map_test_to_source(
            "tests/Unit/Models/UserTest.php", production_set
        )
        assert mapped == "app/Models/User.php"
