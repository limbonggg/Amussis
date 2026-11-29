"""detect command: run a single detector directly (bypass state tracking)."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from amussis.languages import framework as lang_api
from amussis.app.commands.helpers.lang import resolve_lang, resolve_lang_settings
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.runtime_options import (
    LangRuntimeOptionsError,
    resolve_lang_runtime_options,
)
from amussis.app.commands.helpers.state import refuse_target_outside_state_root
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize, display_entries
from amussis.base.registry import DETECTORS
from amussis.languages.framework import LangRunOverrides, make_lang_run

# Which direct detectors actually read the shared `--category` / `--file`
# flags. The flags are declared once for every language, so a detector that
# ignores them still accepted them and produced output byte-identical to the
# run without the flag (`detect deps --file src/x.py` on python, `detect large
# --category vars` everywhere). Readers, verified in the plugins themselves:
# python/detectors/unused.py + typescript/detectors/unused.py read `category`,
# typescript/deps/__init__.py + csharp/detectors/deps_support_render.py read
# `file`. A new reader must be added here or the flag is refused.
_DETECT_FLAG_SUPPORT: dict[str, dict[str, frozenset[str]]] = {
    "python": {"unused": frozenset({"category"})},
    "typescript": {"unused": frozenset({"category"}), "deps": frozenset({"file"})},
    "csharp": {"deps": frozenset({"file"})},
}

# Which `--category` values a reader can actually report. The parser offers
# `params` for every language, but neither python's ruff codes (F401/F841) nor
# typescript's `_categorize_unused` (imports/vars only) can produce it, and
# python's `_selected_codes("params")` returns no codes -- which short-circuits
# to an empty result: a green "No unused symbols found." from a detector that
# never invoked a linter.
_DETECT_CATEGORY_VALUES: dict[tuple[str, str], frozenset[str]] = {
    ("python", "unused"): frozenset({"all", "imports", "vars"}),
    ("typescript", "unused"): frozenset({"all", "imports", "vars"}),
}

# The unit each reader of `--threshold` expects. The flag is declared once for
# every detector, but the readers want different units: `large` compares a line
# count, `complexity` a complexity score, `dupes` a similarity ratio in [0, 1].
# Nothing checked the value against the reader that would consume it, so a
# number from one domain flowed into another and the run reported something
# false -- measured: `detect dupes --threshold 5000` printed "No duplicate
# functions found." for a tree whose duplicates `--threshold 0.5` found, and
# `detect large --threshold 0.5` listed every file as large. A new reader must
# be added here or the flag is refused for that detector.
_THRESHOLD_DOMAINS: dict[str, str] = {
    "large": "count",
    "complexity": "count",
    "dupes": "ratio",
}

def _requested_detect_flags(args: argparse.Namespace) -> list[tuple[str, str]]:
    """Return the `(flag, rendered)` filter flags the caller actually passed."""
    requested: list[tuple[str, str]] = []
    category = getattr(args, "category", None)
    if category and category != "all":
        requested.append(("category", f"--category {category}"))
    file_arg = getattr(args, "file", None)
    if file_arg:
        requested.append(("file", f"--file {file_arg}"))
    return requested

def _refuse_unconsumed_detect_flags(
    args: argparse.Namespace, *, detector: str, lang_name: str
) -> None:
    """Refuse `--category`/`--file` when the resolved detector ignores them.

    Also refuses a `--category` *value* the detector cannot report: the parser
    offers `params` to every language, but a reader that only classifies
    imports/vars filters every finding out and prints a green zero.
    """
    requested = _requested_detect_flags(args)
    if not requested:
        return
    by_detector = _DETECT_FLAG_SUPPORT.get(lang_name, {})
    supported = by_detector.get(detector, frozenset())
    offending = {flag for flag, _ in requested if flag not in supported}
    if offending:
        shown = " ".join(rendered for flag, rendered in requested if flag in offending)
        readers = sorted(
            name for name, flags in by_detector.items() if flags & offending
        )
        if readers:
            remedy = "  This language reads them for: " + ", ".join(
                f"`detect {name}`" for name in readers
            )
        else:
            remedy = f"  No {lang_name} detector reads {' or '.join(sorted(offending))}."
        raise UsageError(
            f"`detect {detector} {shown}` would run unchanged in {lang_name}: "
            "that detector does not consume the flag.\n"
            f"{remedy}\n"
            "  Drop the flag, or run the detector that supports it."
        )
    allowed = _DETECT_CATEGORY_VALUES.get((lang_name, detector))
    category = getattr(args, "category", None)
    if allowed is not None and category and category not in allowed:
        reported = ", ".join(sorted(allowed - {"all"}))
        raise UsageError(
            f"`detect {detector} --category {category}` cannot report that "
            f"category in {lang_name}: this detector classifies {reported}.\n"
            f"  Use one of: {', '.join(sorted(allowed))}."
        )


def _render_threshold(value: float) -> str:
    """Render a parsed threshold the way the caller typed it.

    argparse hands back a float, so ``--threshold 5000`` arrives as ``5000.0``
    and quoting that back reads like a different number than the one given.
    """
    if float(value).is_integer():
        return str(int(value))
    return repr(value)


def _refuse_out_of_domain_threshold(
    args: argparse.Namespace, *, detector: str
) -> None:
    """Refuse a ``--threshold`` the resolved detector cannot read.

    The flag is declared once for every detector and every language, but the
    readers want different units, and nothing checked the value against the
    reader that would consume it.  Measured on one tree:

    * ``detect dupes --threshold 5000`` -- no similarity ratio can reach 5000,
      so every pair was filtered out and the run printed "No duplicate
      functions found." for a tree whose duplicates ``--threshold 0.5`` found;
    * ``detect large --threshold 0.5`` -- a half line, which every non-empty
      file passes, so "Large files" listed the whole tree;
    * ``detect deps --threshold 500`` -- read by nobody, so the report came
      back byte-identical to the run without the flag.

    A value outside the reader's domain is a usage error (exit 2), not a
    measurement.
    """
    value = getattr(args, "threshold", None)
    if value is None:
        return
    shown = _render_threshold(value)
    domain = _THRESHOLD_DOMAINS.get(detector)
    if domain is None:
        readers = ", ".join(f"`detect {name}`" for name in sorted(_THRESHOLD_DOMAINS))
        raise UsageError(
            f"`detect {detector} --threshold {shown}` would run unchanged: the "
            f"{detector} detector does not read --threshold.\n"
            f"  The detectors that read it are: {readers}.\n"
            "  Drop the flag, or run the detector that supports it."
        )
    if domain == "ratio":
        if 0.0 < value <= 1.0:
            return
        raise UsageError(
            f"`detect {detector} --threshold {shown}` is out of range: {detector} "
            "reads --threshold as a similarity ratio, so it must be greater than "
            "0 and at most 1.\n"
            "  For a count of lines use `detect large --threshold 500`."
        )
    if float(value).is_integer() and value >= 1:
        return
    raise UsageError(
        f"`detect {detector} --threshold {shown}` is out of range: {detector} "
        "reads --threshold as a count, so it must be a whole number of 1 or "
        "more.\n"
        "  For a similarity ratio use `detect dupes --threshold 0.8`."
    )

def _entry_row(entry: Any) -> list[str]:
    """Render one raw detector finding (external-tool entries are plain dicts)."""
    if not isinstance(entry, dict):
        return ["", "", str(entry)]
    raw_file = str(entry.get("file") or "")
    line = entry.get("line")
    message = entry.get("message") or entry.get("summary") or ""
    return [
        # Detector entries carry discovery keys (already project-root relative),
        # so anchoring them at the CWD would render `../src/app.js` when detect
        # is run from a subdirectory.
        rel_to_project(raw_file) if raw_file else "",
        "" if line is None else str(line),
        str(message),
    ]

def _display_detector_entries(
    args: argparse.Namespace, detector: str, entries: Sequence[Any]
) -> None:
    """Print findings a detector returned instead of printing them itself."""
    display_entries(
        args,
        entries,
        label=f"{detector} findings",
        empty_msg=f"No {detector} findings.",
        columns=["File", "Line", "Message"],
        widths=[55, 6, 70],
        row_fn=_entry_row,
    )


# Which direct detectors apply fixes themselves. Everything else only has a
# *fixer* that `autofix`/`scan` run, so `detect <d> --fix` used to be accepted
# and silently ignored: measured, `detect unused --fix` printed byte-identical
# output to `detect unused`, and kotlin registers a `ktlint_violation` detect
# command that neither prints nor fixes. Only TypeScript `logs` reads `--fix`.
_FIX_HONOURING_DETECTORS: dict[str, frozenset[str]] = {
    "typescript": frozenset({"logs"}),
}

def _refuse_unsupported_fix_flag(
    args: argparse.Namespace, *, detector: str, detector_input: str, lang_cfg: Any
) -> None:
    """Refuse `--fix` when the direct command would ignore it."""
    if not getattr(args, "fix", False):
        return
    if detector in _FIX_HONOURING_DETECTORS.get(lang_cfg.name, frozenset()):
        return
    fixers = getattr(lang_cfg, "fixers", None) or {}
    matching = sorted(
        name
        for name, fixer in fixers.items()
        if getattr(fixer, "detector", None) == detector
    )
    if matching:
        remedy = (
            "  `detect` only reports findings; the fixer runs separately:\n"
            f"  Run: amussis autofix {matching[0]} --dry-run"
        )
    elif fixers:
        remedy = (
            f"  Fixers for {lang_cfg.name}: {', '.join(sorted(fixers))}\n"
            "  Run: amussis autofix <fixer> --dry-run"
        )
    else:
        remedy = (
            f"  {lang_cfg.name} has no auto-fixers; fix these by hand "
            "(see `amussis next`)."
        )
    raise UsageError(
        f"`detect {detector_input} --fix` cannot fix anything: `{detector}` does "
        f"not apply fixes directly in {lang_cfg.name}.\n{remedy}"
    )

def _resolve_detector_key(
    detector: str, detect_commands: dict[str, object]
) -> str | None:
    """Resolve detector input to a command key."""
    detector = detector.strip()
    if detector in detect_commands:
        return detector

    normalized = detector.lower().replace("-", "_")
    if normalized in detect_commands:
        return normalized

    denormalized = detector.lower().replace("_", "-")
    if denormalized in detect_commands:
        return denormalized

    return None


def _unknown_detector_message(
    *,
    detector_input: str,
    lang_name: str,
    detect_commands: dict[str, object],
    scan_path: str,
) -> str:
    """Build a useful error for direct-detect/catalog detector mismatches."""
    available = ", ".join(sorted(detect_commands))
    normalized = detector_input.strip().lower().replace("-", "_")
    if normalized in DETECTORS:
        return (
            f"Unknown direct detector for {lang_name}: {detector_input}\n"
            f"  `{normalized}` is a scan/show detector, but this language does not "
            "expose it as a direct `detect` command.\n"
            f"  Run: amussis scan --path {scan_path}\n"
            f"  Then inspect: amussis show {normalized}\n"
            f"  Available direct detectors: {available}"
        )
    return (
        f"Unknown detector for {lang_name}: {detector_input}\n"
        f"  Available: {available}"
    )


def _nearest_existing_directory(path: Path) -> Path | None:
    """Return the closest existing directory above *path*, or ``None``.

    ``/tmp/proj/src`` on a project with no ``src`` reports ``/tmp/proj``, so the
    refusal names a directory the caller can actually reason about instead of a
    bare "invalid path".
    """
    for candidate in path.parents:
        if candidate.is_dir():
            return candidate
    return None


def _refuse_unread_path(args: argparse.Namespace, *, detector: str) -> None:
    """Refuse a ``--path`` no detector could read.

    Every ``detect`` command enumerates files under ``args.path``, and a path
    that does not exist enumerates nothing. Each detector then prints its own
    "nothing found" branch: measured at this change, ``detect unused --path
    <root>/src`` on a project whose code lives in ``pkg/`` printed "No unused
    symbols found." and exited ``0``, and so did ``large`` ("No files over 500
    lines."), ``smells`` ("No code smells detected.") and ``deps`` ("Python
    dependency graph: 0 files"). A zero finding for a tree that was never
    opened is the same lie as a zero finding from a tool that never ran -- the
    latter already refuses (``tool_factories``, ``python/commands.cmd_unused``).

    ``scan`` refuses this invocation in ``_validate_scan_target`` with
    "scan --path must point to an existing directory" (exit ``2``); the first
    line here mirrors it so the two commands cannot disagree about whether a
    path is readable.

    An existing directory that happens to hold no matching files is NOT refused
    here: the detector walked it, so its zero is a measurement. Only a path
    that could not be walked at all is a false clean -- missing, not a
    directory, or a directory this process cannot list. The last is covered by
    ``os.access``: a mode-000 directory passes ``is_dir()`` but yields zero
    files because ``os.walk`` passes no ``onerror``. Unreadable directories
    nested *inside* the named one are still skipped silently by the same walk;
    that is a partial inspection, not a zero inspection, and refusing it would
    need a second walk -- noted here as the one remaining hole.

    The check runs on the *resolved* value, so a defaulted ``--path`` is guarded
    too.  ``cli._resolve_default_path`` fills ``args.path`` with the language's
    ``default_src`` when that directory exists and with the project root
    otherwise, so a bare ``detect`` in a root-level project (rust, javascript,
    ruby, r, dart, gdscript, luau) now walks the tree that is really there
    instead of refusing over an invented ``<root>/src``.  What is left to
    refuse here is a path the caller named -- or a project root this process
    genuinely cannot list.
    """
    path = Path(str(getattr(args, "path", None) or "."))
    if path.is_dir():
        # ``is_dir()`` alone is not enough: a directory without read+execute
        # permission passes it (stat needs only execute on the *parents*)
        # while ``os.walk`` -- the walker passes no ``onerror`` -- swallows
        # the PermissionError and yields zero files. The detector then reports
        # clean for a tree it never inspected: the same defect in a second
        # outfit. ``os.access`` asks the kernel directly whether this process
        # could walk it (True for root, which can); anything short of that is
        # a path that cannot be read.
        if os.access(path, os.R_OK | os.X_OK):
            return
        raise UsageError(
            f"detect --path must point to a directory this process can read: {path}\n"
            f"  `detect {detector}` would read zero files under that path, so it "
            "would report a clean tree it never inspected.\n"
            "  This is NOT a clean result.\n"
            f"  {path} exists but cannot be listed by this process: a directory "
            "needs read and execute permission to be walked.\n"
            "  Pass `--path` at a readable directory, or fix its permissions."
        )
    # The first line echoes the caller's own string (as `scan` does); the anchor
    # is shown absolute, because a relative one -- `.` for `--path src` -- says
    # nothing. `.absolute()` rather than `.resolve()`: no symlink resolution, so
    # the directory named is still the one the typed path sits in.
    if path.exists():
        detail = (
            f"  {path} exists but is not a directory: `detect` walks the "
            "directory it is given.\n"
            f"  Nearest existing directory: {path.parent.absolute()}\n"
        )
    else:
        anchor = _nearest_existing_directory(path)
        detail = (
            f"  Nearest existing directory: {anchor.absolute()}\n" if anchor else ""
        )
    raise UsageError(
        f"detect --path must point to an existing directory: {path}\n"
        f"  `detect {detector}` would read zero files under that path, so it "
        "would report a clean tree it never inspected.\n"
        "  This is NOT a clean result.\n"
        f"{detail}"
        "  Pass `--path` at a directory that exists. An omitted --path resolves"
        " to the language's source root when that directory is there and to the"
        " project root otherwise, so a missing path here is one the invocation"
        " named."
    )


def cmd_detect(args: argparse.Namespace) -> None:
    """Run a single detector directly (bypass state tracking)."""
    detector_input = args.detector

    # Resolve language (from --lang flag or auto-detection)
    lang_cfg = resolve_lang(args)

    if not lang_cfg:
        langs = ", ".join(lang_api.available_langs()) or "registered language plugins"
        raise UsageError(
            f"No language specified. Use --lang <name> (available: {langs})."
        )

    # Validate detector name
    detector = _resolve_detector_key(detector_input, lang_cfg.detect_commands)
    if detector is None:
        raise UsageError(
            _unknown_detector_message(
                detector_input=detector_input,
                lang_name=lang_cfg.name,
                detect_commands=lang_cfg.detect_commands,
                scan_path=getattr(args, "path", ".") or ".",
            )
        )

    # The path must be readable before anything else about the run is judged:
    # a detector-name mismatch is a cheaper, more specific complaint (its own
    # message quotes the path), but once the detector is known an unreadable
    # path outranks every flag check -- no flag can matter if nothing is read.
    _refuse_unread_path(args, detector=detector)

    # `detect` shares the parse cache with `scan`, but it never bound a scan
    # root: an outside `--path` was either refused per file (dupes printed a
    # green "No duplicate functions found." over a tree it never parsed) or read
    # through unguarded text paths (deps/orphaned printed a graph over the
    # outside tree). Refuse the boundary like `scan` does, with the same helper
    # and exit code, before any detector runs. Readability is checked first so
    # a missing path keeps its specific message.
    #
    # Only a real CLI invocation carries the shared runtime the funnel attaches
    # (`cli._load_shared_runtime`); direct `cmd_detect(ns)` calls (unit tests,
    # embedders) never bound a scan root, and the parse cache still refuses
    # per-file reads on its own fallback boundary there.
    if getattr(args, "runtime", None) is not None:
        refuse_target_outside_state_root(
            args,
            Path(str(getattr(args, "path", None) or ".")),
            command="detect",
        )

    _refuse_unconsumed_detect_flags(args, detector=detector, lang_name=lang_cfg.name)

    # The threshold is validated against the detector that will read it, so
    # the check has to come before the defaults below fill the flag in.
    _refuse_out_of_domain_threshold(args, detector=detector)

    # Set default thresholds for detectors that expect them
    if getattr(args, "threshold", None) is None:
        if detector == "large":
            args.threshold = lang_cfg.large_threshold
        elif detector == "complexity":
            args.threshold = lang_cfg.complexity_threshold
        elif detector == "dupes":
            args.threshold = 0.8

    # `--fix` is honoured only by the detectors that read it (TypeScript
    # `logs`). Everywhere else it used to be accepted and silently ignored --
    # measured: `detect unused --fix` printed byte-identical output to
    # `detect unused`. Say so instead of pretending.
    _refuse_unsupported_fix_flag(
        args, detector=detector, detector_input=detector_input, lang_cfg=lang_cfg
    )

    runtime = command_runtime(args)
    lang_settings = resolve_lang_settings(runtime.config, lang_cfg)
    try:
        lang_options = resolve_lang_runtime_options(args, lang_cfg)
    except LangRuntimeOptionsError as exc:
        # The funnel prints str(exc) once; the supported-options hint travels
        # with the exception so the error is not printed twice.
        raise UsageError(exc.render(lang_name=lang_cfg.name)) from exc
    lang = make_lang_run(
        lang_cfg,
        overrides=LangRunOverrides(
            runtime_settings=lang_settings,
            runtime_options=lang_options,
        ),
    )
    args.lang_runtime_options = dict(lang_options)
    try:
        result = lang.detect_commands[detector](args)
    finally:
        args.lang_runtime_options = None
    # Hand-written detect commands print their own findings and return None.
    # External-tool detectors (`make_detect_fn`) return the findings instead;
    # the return value used to be discarded, so `detect rubocop_offense` ran the
    # tool, threw the results away and exited 0 with empty stdout.
    if isinstance(result, Sequence) and not isinstance(
        result, (str, bytes, bytearray)
    ):
        # `run_tool_result` filters the configured exclusions only; `scan`
        # additionally drops DEFAULT_EXCLUSIONS and the language's own, so
        # without this `detect` would report node_modules/.venv findings that
        # the scan scores as zero.
        entries = list(result)
        if all(isinstance(entry, dict) for entry in entries):
            entries = lang_api.drop_excluded_entries(
                entries,
                Path(getattr(args, "path", ".") or "."),
                getattr(lang_cfg, "exclusions", ()) or (),
            )
        _display_detector_entries(args, detector, entries)
    if not getattr(args, "json", False):
        scan_path = getattr(args, "path", ".") or "."
        print(
            colorize(f"\n  Next command: `amussis scan --path {scan_path}`", "dim"),
            file=sys.stderr,
        )
