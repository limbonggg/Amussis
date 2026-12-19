"""Shared assertion-free helpers for isolated end-to-end CLI tests."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from amussis.tests._hermetic_state import child_sandbox_env

REPO_ROOT = Path(__file__).resolve().parents[2]

# Mirror ``amussis.conftest._HOSTILE_ENV`` so an explicit child environment
# cannot inherit a developer's AMUSSIS_* override.
SCRUBBED_ENV_KEYS: tuple[str, ...] = (
    "AMUSSIS_AGENT",
    "AMUSSIS_BADGE_PATH",
    "AMUSSIS_CSHARP_ROSLYN_CMD",
    "AMUSSIS_CSHARP_ROSLYN_MAX_EDGES",
    "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES",
    "AMUSSIS_CSHARP_ROSLYN_TIMEOUT_SECONDS",
    "AMUSSIS_DUPES_DEBUG",
    "AMUSSIS_DUPES_DEBUG_EVERY",
    "AMUSSIS_JSCPD_TIMEOUT_SECONDS",
    "AMUSSIS_LOG_LEVEL",
    "AMUSSIS_NO_BADGE",
    "AMUSSIS_OPERATOR_CONFIG",
    "AMUSSIS_REVIEW_ANCHOR_KEY",
    "AMUSSIS_PMD_THREADS",
    "AMUSSIS_ROOT",
    "AMUSSIS_RUST_TOOL_TIMEOUT",
    "AMUSSIS_SCAN_TIMEOUT_SECONDS",
    "AMUSSIS_ALLOW_TOOL_EXECUTION",
    "AMUSSIS_UNTRUSTED_PROJECT",
    "AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS",
    "RUSTDOCFLAGS",
    "AMUSSIS_SRC",
    "AMUSSIS_TRUST_PLUGINS",
)

_DEFAULT_CONSUMER_FILES: dict[str, str] = {
    "pyproject.toml": (
        "[project]\n"
        'name = "consumer"\n'
        'version = "0.1.0"\n'
        'requires-python = ">=3.11"\n'
    ),
    "src/consumer/__init__.py": '"""Consumer package."""\n',
    "src/consumer/core.py": (
        '"""Core helpers."""\n'
        "\n"
        "\n"
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
    ),
    "tests/test_core.py": (
        "from consumer.core import add\n"
        "\n"
        "\n"
        "def test_add() -> None:\n"
        "    assert add(1, 2) == 3\n"
    ),
}


def write_tree(root: Path, files: Mapping[str, str]) -> Path:
    """Create *files* under *root* and return the root."""
    root.mkdir(parents=True, exist_ok=True)
    for relative, text in files.items():
        path = Path(relative)
        if path.is_absolute():
            raise ValueError(f"fixture path must be relative: {relative!r}")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def make_consumer_project(
    base: Path,
    files: Mapping[str, str] | None = None,
    *,
    name: str = "project",
) -> Path:
    """Write a tiny clean Python package under *base* / *name*."""
    contents = dict(_DEFAULT_CONSUMER_FILES)
    if files:
        contents.update(files)
    return write_tree(base / name, contents)


def cli_env(
    root: Path,
    tmp_path: Path,
    *,
    pin_root: bool = True,
    anchor_key: str | None = None,
    env_extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the explicit environment used for CLI child processes."""
    env = dict(os.environ)
    for key in SCRUBBED_ENV_KEYS:
        env.pop(key, None)
    env.update(child_sandbox_env())
    if pin_root:
        env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{python_path}" if python_path else str(REPO_ROOT)
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    if anchor_key is not None:
        env["AMUSSIS_REVIEW_ANCHOR_KEY"] = anchor_key
    if env_extra:
        env.update(env_extra)
    return env


def run_cli(
    tmp_path: Path,
    root: Path,
    *args: str,
    cwd: Path | None = None,
    pin_root: bool = True,
    anchor_key: str | None = None,
    env_extra: Mapping[str, str] | None = None,
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    """Run the repository checkout's CLI as a real subprocess."""
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=str(cwd or root),
        env=cli_env(
            root,
            tmp_path,
            pin_root=pin_root,
            anchor_key=anchor_key,
            env_extra=env_extra,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def run_child_python(
    tmp_path: Path,
    root: Path,
    script: str,
    *args: str,
    cwd: Path | None = None,
    pin_root: bool = True,
    anchor_key: str | None = None,
    env_extra: Mapping[str, str] | None = None,
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    """Run *script* under this interpreter with the same isolated environment."""
    return subprocess.run(
        [sys.executable, "-B", "-c", script, *args],
        cwd=str(cwd or root),
        env=cli_env(
            root,
            tmp_path,
            pin_root=pin_root,
            anchor_key=anchor_key,
            env_extra=env_extra,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def invoke_cli(
    monkeypatch,
    capsys,
    root: Path,
    argv: Sequence[str],
    *,
    pin_root: bool = True,
    anchor_key: str | None = None,
) -> tuple[int, str, str]:
    """Invoke ``cli.main()`` in-process and capture its exit code and streams."""
    import amussis.cli as cli_mod

    monkeypatch.chdir(root)
    if pin_root:
        monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    else:
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    if anchor_key is not None:
        monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", anchor_key)
    else:
        monkeypatch.delenv("AMUSSIS_REVIEW_ANCHOR_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["amussis", *argv])
    try:
        cli_mod.main()
        code = 0
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _is_ignored(relative: str, ignored: tuple[str, ...]) -> bool:
    return any(
        relative == name or relative.startswith(f"{name}/") for name in ignored
    )


def _tree_entries(
    root: Path,
    *,
    ignore: tuple[str, ...],
    include_dir_mtime: bool,
) -> dict[str, str]:
    entries: dict[str, str] = {}
    if include_dir_mtime:
        entries["."] = f"dir:{root.stat().st_mtime_ns}"
    pending: list[tuple[Path, str]] = [(root, "")]
    while pending:
        directory, prefix = pending.pop()
        children = sorted(directory.iterdir(), key=lambda item: item.name)
        for child in children:
            relative = f"{prefix}{child.name}"
            if _is_ignored(relative, ignore):
                continue
            if child.is_symlink():
                entries[relative] = f"symlink:{os.readlink(child)}"
            elif child.is_dir():
                stat = child.stat()
                entries[relative] = (
                    f"dir:{stat.st_mtime_ns}" if include_dir_mtime else "dir"
                )
                pending.append((child, f"{relative}/"))
            elif child.is_file():
                digest = hashlib.sha256()
                with child.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(65536), b""):
                        digest.update(chunk)
                entries[relative] = f"file:{digest.hexdigest()}"
            else:
                entries[relative] = "special"
    return entries


def tree_checksum(
    root: Path,
    *,
    ignore: tuple[str, ...] = (".amussis",),
    include_dir_mtime: bool = False,
) -> dict[str, str]:
    """Snapshot every non-ignored entry under *root*."""
    return _tree_entries(
        root,
        ignore=ignore,
        include_dir_mtime=include_dir_mtime,
    )


def state_file(root: Path) -> Path:
    """Return the unified project state path for *root*."""
    return root / ".amussis" / "state.json"


def read_json(path: Path) -> Any:
    """Read one JSON document from *path*."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def loads_single_json(text: str) -> Any:
    """Decode exactly one JSON document, rejecting trailing output."""
    stripped = text.lstrip()
    payload, end = json.JSONDecoder().raw_decode(stripped)
    if stripped[end:].strip():
        raise ValueError(f"trailing bytes after JSON document: {stripped[end:]!r}")
    return payload


__all__ = [
    "REPO_ROOT",
    "SCRUBBED_ENV_KEYS",
    "cli_env",
    "invoke_cli",
    "loads_single_json",
    "make_consumer_project",
    "read_json",
    "run_child_python",
    "run_cli",
    "state_file",
    "tree_checksum",
    "write_tree",
]
