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


def _module_int_constants(tree: ast.Module) -> dict[str, int]:
    """Module-level ``NAME = 120`` integer constants for timeout aliases."""
    constants: dict[str, int] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and node.value.value == PROBE_TIMEOUT_SECONDS
            and isinstance(node.value.value, int)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    constants[target.id] = node.value.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, int)
            and node.value.value == PROBE_TIMEOUT_SECONDS
        ):
            constants[node.target.id] = node.value.value
    return constants


def _timeout_expr_is_bounded(
    timeout: ast.expr | None,
    constants: dict[str, int],
) -> bool:
    """Only a literal 120 or a module-level 120 constant counts.

    A ``timeout`` parameter -- even one defaulting to 120 -- is not accepted:
    a caller can override it with ``None``/``0``, turning the probe unbounded
    while the gate still saw a bounded default.
    """
    if isinstance(timeout, ast.Constant):
        return (
            isinstance(timeout.value, int)
            and timeout.value == PROBE_TIMEOUT_SECONDS
        )
    if isinstance(timeout, ast.Name):
        return constants.get(timeout.id) == PROBE_TIMEOUT_SECONDS
    return False


def _subprocess_calls_without_timeout(tree: ast.AST) -> list[int]:
    """Return line numbers of subprocess launches without a fixed 120s timeout."""
    constants = _module_int_constants(tree)
    missing: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not _is_subprocess_launch(node):
            continue
        timeout = _timeout_keyword(node)
        if not _timeout_expr_is_bounded(timeout, constants):
            missing.append(node.lineno)
    return missing


def _arch_probe_files(root: Path = ARCH_TESTS) -> list[Path]:
    """Every Python module under ``tools/arch`` -- tests and helpers alike.

    A helper such as ``_probe.py`` hides the only ``subprocess.run`` call
    behind a ``timeout`` parameter; scanning only ``test_*.py`` would declare
    the suite bounded while the real probe stays unbounded.
    """
    return sorted(root.rglob("*.py"))


def _probe_offenders(files: list[Path]) -> list[str]:
    offenders: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        missing = _subprocess_calls_without_timeout(tree)
        if missing:
            offenders.append(f"{path.name}: lines {missing}")
    return offenders


def test_every_arch_subprocess_probe_is_bounded() -> None:
    offenders = _probe_offenders(_arch_probe_files())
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


def test_helper_module_with_unbounded_probe_is_flagged(tmp_path: Path) -> None:
    """Helper probes are scanned; only a fixed literal/constant is bounded."""
    helper = tmp_path / "_probe.py"
    helper.write_text(
        "import subprocess\n"
        "TIMEOUT = 120\n"
        "def bounded(args):\n"
        "    return subprocess.run(args, timeout=TIMEOUT)\n"
        "def default_param(args, *, timeout: int = 120):\n"
        "    return subprocess.run(args, timeout=timeout)\n"
        "def unbounded(args, *, timeout: int = 30):\n"
        "    return subprocess.run(args, timeout=timeout)\n"
        "def missing(args):\n"
        "    return subprocess.run(args)\n",
        encoding="utf-8",
    )

    assert _probe_offenders([helper]) == [f"{helper.name}: lines [6, 8, 10]"]


def test_arch_probe_file_discovery_includes_helper_modules(tmp_path: Path) -> None:
    """Discovery walks every ``*.py`` under the arch directory, not just tests."""
    (tmp_path / "_probe.py").write_text("", encoding="utf-8")
    (tmp_path / "test_sample.py").write_text("", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")

    names = [path.name for path in _arch_probe_files(tmp_path)]

    assert names == ["_probe.py", "test_sample.py"]
