"""Meta-gate: every subprocess probe under ``tools/arch`` must be bounded.

``pytest-timeout`` is not installed (pytest runs bare, by design), so a single
hung external tool in an architecture probe would hang the whole suite until
CI's job timeout kills it -- and locally, forever.  The probes are test-side
calls, so the stdlib ``timeout=`` argument is the mechanism: this gate keeps a
new probe from silently omitting it, and the self-probe at the bottom proves
the detector distinguishes "absent" from "wrong value".
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
ARCH_TESTS = REPO_ROOT / "tools" / "arch"
PROBE_TIMEOUT_SECONDS = 120
# Only entry points whose signature accepts ``timeout=``.  ``Popen`` does not;
# a future Popen probe must use ``wait(timeout=...)``/``communicate(timeout=...)``
# and is deliberately outside this contract rather than told to pass a kwarg
# that would raise TypeError.
_SUBPROCESS_ENTRY_POINTS = frozenset(
    {"run", "call", "check_call", "check_output"}
)


def _is_subprocess_launch(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
        and func.attr in _SUBPROCESS_ENTRY_POINTS
    )


def _timeout_keyword(node: ast.Call) -> ast.expr | None:
    return next(
        (keyword.value for keyword in node.keywords if keyword.arg == "timeout"),
        None,
    )


def _subprocess_calls_without_timeout(tree: ast.AST) -> list[int]:
    """Return line numbers of subprocess launches without ``timeout=120``."""
    missing: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not _is_subprocess_launch(node):
            continue
        timeout = _timeout_keyword(node)
        if not (
            isinstance(timeout, ast.Constant)
            and timeout.value == PROBE_TIMEOUT_SECONDS
        ):
            missing.append(node.lineno)
    return missing


def test_every_arch_subprocess_probe_is_bounded() -> None:
    offenders: list[str] = []
    for path in sorted(ARCH_TESTS.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        missing = _subprocess_calls_without_timeout(tree)
        if missing:
            offenders.append(f"{path.name}: lines {missing}")
    assert offenders == [], (
        "architecture probes launch subprocesses without timeout="
        f"{PROBE_TIMEOUT_SECONDS}; a hung external tool would hang the suite:\n  "
        + "\n  ".join(offenders)
    )


def test_the_detector_flags_absent_and_wrong_timeouts(tmp_path: Path) -> None:
    """Proof it bites: absent timeout and a different value are both flagged."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import subprocess\n"
        "subprocess.run(['tool'])\n"
        "subprocess.run(['tool'], timeout=1)\n"
        "subprocess.run(['tool'], timeout=120)\n"
        "other.run(['tool'])\n"
        "subprocess.Popen(['tool'])\n",
        encoding="utf-8",
    )

    assert _subprocess_calls_without_timeout(ast.parse(probe.read_text())) == [2, 3]
