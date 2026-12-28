"""Shared doubles for split direct-helper test modules."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace


def stub_discovered_functions(
    monkeypatch,
    module,
    *,
    find_attr: str,
    extract_attr: str,
    files: list[str],
) -> None:
    """Stub a language's discovery and per-file function extraction."""
    monkeypatch.setattr(module, find_attr, lambda _path: list(files))
    monkeypatch.setattr(
        module,
        extract_attr,
        lambda filepath: [SimpleNamespace(name=f"fn-{Path(filepath).stem}")],
    )


def capture_printed_output(monkeypatch, module, *, table: bool = False) -> list[str]:
    """Capture print/colorize output from *module* into a mutable list."""
    printed: list[str] = []
    monkeypatch.setattr(
        "builtins.print",
        lambda *args, **kwargs: printed.append(" ".join(str(a) for a in args)),
    )
    monkeypatch.setattr(module, "colorize", lambda text, _style: text)
    if table:
        monkeypatch.setattr(
            module,
            "print_table",
            lambda *args, **kwargs: printed.append("TABLE"),
        )
    return printed
