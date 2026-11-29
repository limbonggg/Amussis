"""Direct tests for ``amussis.app.commands.next`` package module.

The package-level docstring used to be asserted here, character for character.
That is not consumer-visible: nothing reads ``__doc__`` of a command package, so
the test could only fail when someone reworded prose. The package's actual
contract — a stable ``cmd_next`` entrypoint — is covered by the command tests in
``test_cmd_next.py``.
"""

from __future__ import annotations

import importlib


def test_next_package_exposes_the_cmd_next_entrypoint() -> None:
    module = importlib.import_module("amussis.app.commands.next")

    assert module.cmd_next.__module__ == "amussis.app.commands.next"
