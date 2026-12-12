"""Developer utilities."""

from __future__ import annotations

import argparse
import ast
import keyword
import re

from amussis.app.commands.dev_scaffold_templates import build_scaffold_files
from amussis.app.commands.dev_workflow import cmd_dev_workflow
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.base.discovery.paths import get_project_root


def cmd_dev(args: argparse.Namespace) -> None:
    """Dispatch developer subcommands."""
    action = getattr(args, "dev_action", None)
    if action == "scaffold-lang":
        try:
            _cmd_scaffold_lang(args)
        except ValueError as ex:
            raise UsageError(str(ex)) from ex
        return
    if action == "test-hermes":
        _cmd_test_hermes()
        return
    if action == "workflow":
        cmd_dev_workflow(args)
        return
    raise UsageError(
        "Unknown dev action. Use `amussis dev scaffold-lang` or `amussis dev workflow`."
    )


def _normalize_lang_name(raw: str) -> str:
    name = raw.strip().lower().replace("-", "_")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise ValueError("language name must match [a-z][a-z0-9_]*")
    if keyword.iskeyword(name):
        raise ValueError(f"language name cannot be a Python keyword: {name}")
    return name


def _normalize_extensions(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for val in values or []:
        ext = val.strip()
        if not ext:
            continue
        if not ext.startswith("."):
            ext = "." + ext
        if not re.fullmatch(r"\.[a-z0-9]+", ext):
            raise ValueError(f"invalid extension: {val!r}")
        out.append(ext)
    if not out:
        raise ValueError("at least one --extension is required")
    seen: set[str] = set()
    deduped: list[str] = []
    for ext in out:
        if ext not in seen:
            seen.add(ext)
            deduped.append(ext)
    return deduped


def _normalize_markers(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for val in values or []:
        marker = val.strip()
        if marker and marker not in out:
            out.append(marker)
    return out


def _class_name(lang_name: str) -> str:
    return "".join(part.capitalize() for part in lang_name.split("_")) + "Config"


def _template_files(
    lang_name: str,
    extensions: list[str],
    markers: list[str],
    default_src: str,
) -> dict[str, str]:
    class_name = _class_name(lang_name)
    return build_scaffold_files(
        lang_name=lang_name,
        class_name=class_name,
        extensions=extensions,
        markers=markers,
        default_src=default_src,
    )


def _render_array(items: list[str]) -> str:
    return ", ".join(repr(x) for x in items)


def _append_toml_array_item(text: str, key: str, value: str) -> str:
    pattern = re.compile(
        rf"(^\s*{re.escape(key)}\s*=\s*\[)(.*?)(\]\s*$)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return text

    raw = match.group(2).strip()
    parsed = ast.literal_eval("[" + raw + "]") if raw else []
    if not isinstance(parsed, list):
        return text
    if value in parsed:
        return text

    parsed.append(value)
    replacement = f"{match.group(1)}{_render_array(parsed)}{match.group(3)}"
    return text[: match.start()] + replacement + text[match.end() :]


def _wire_pyproject(lang_name: str) -> bool:
    pyproject_path = get_project_root() / "pyproject.toml"
    if not pyproject_path.is_file():
        return False

    original = pyproject_path.read_text()
    updated = original
    updated = _append_toml_array_item(
        updated,
        "testpaths",
        f"amussis/languages/{lang_name}/tests",
    )

    if updated != original:
        safe_write_text(pyproject_path, updated)
        return True
    return False


def _cmd_scaffold_lang(args: object) -> None:
    raw_name = getattr(args, "name", "")
    lang_name = _normalize_lang_name(raw_name)
    extensions = _normalize_extensions(getattr(args, "extension", None))
    markers = _normalize_markers(getattr(args, "marker", None))
    default_src = getattr(args, "default_src", "src") or "src"
    force = bool(getattr(args, "force", False))
    wire_pyproject = bool(getattr(args, "wire_pyproject", True))

    lang_dir = get_project_root() / "amussis" / "languages" / lang_name
    if lang_dir.exists() and not force:
        raise UsageError(
            f"Language directory already exists: {lang_dir}. Use --force to overwrite."
        )

    files = _template_files(lang_name, extensions, markers, default_src)
    for rel_path, content in files.items():
        target = lang_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not force:
            continue
        safe_write_text(target, content)

    wired = _wire_pyproject(lang_name) if wire_pyproject else False

    print(colorize(f"Scaffolded language plugin: {lang_name}", "green"))
    print(f"  Path: {lang_dir}")
    print(f"  Extensions: {', '.join(extensions)}")
    print(f"  Markers: {', '.join(markers) if markers else '(none)'}")
    print(f"  pyproject.toml updated: {'yes' if wired else 'no'}")
    print(
        colorize(
            "  Next: implement real phases/commands/detectors and run pytest.", "dim"
        )
    )


def _cmd_test_hermes() -> None:
    """Test Hermes model switching — switch to a random model and back."""
    import secrets
    import time

    from amussis.app.commands.helpers.hermes import (
        hermes_available,
        hermes_get,
        hermes_send_message,
    )

    if not hermes_available():
        print(colorize('Hermes not enabled. Set "hermes_enabled": true in the operator config (outside the project, e.g. ~/.config/amussis/config.json)', "yellow"))
        return

    info = hermes_get("/sessions/_any")
    if "error" in info:
        print(colorize(f"Cannot reach Hermes: {info['error']}", "red"))
        return

    original_model = info.get("model", "unknown")
    original_provider = info.get("provider", "unknown")
    print(f"  Current model: {original_provider}:{original_model}")

    test_models = [
        ("openrouter", "google/gemini-2.5-flash"),
        ("openrouter", "meta-llama/llama-4-scout"),
        ("openrouter", "mistralai/mistral-medium-3"),
    ]
    test_provider, test_model = secrets.choice(test_models)

    print(f"  Switching to: {test_provider}:{test_model}")
    result = hermes_send_message(f"/model {test_provider}:{test_model}", mode="queue")
    if not result.get("success"):
        print(colorize(f"  Switch failed: {result.get('error', '?')}", "red"))
        return
    print(colorize("  ✓ Switch command sent", "green"))

    time.sleep(2)
    print(f"  Switching back to: {original_provider}:{original_model}")
    result = hermes_send_message(f"/model {original_provider}:{original_model}", mode="queue")
    if not result.get("success"):
        print(colorize(f"  Switch-back failed: {result.get('error', '?')}", "red"))
        return
    print(colorize("  ✓ Restored original model", "green"))
