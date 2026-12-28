"""CLI entry point: parse args, load shared context, dispatch command handlers."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from amussis.app.cli_support.attempt_finalization import run_with_attempt_finalization
from amussis.app.cli_support.lang_manifest import LANG_NAMES
from amussis.app.cli_support.output_options import normalize_output_options
from amussis.app.cli_support.parser import cli_version_string
from amussis.app.cli_support.parser import create_parser as _create_parser
from amussis.app.commands.helpers.command_runtime import CommandRuntime, read_only_mode, strip_embedded_state_config
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.state import (
    refuse_empty_output_arg, refuse_empty_target_args, state_path,
)
from amussis.app.commands.helpers.state_tree_containment import (
    refuse_nested_state_entries,
    refuse_untrusted_state_top_level,
)
from amussis.app.commands.registry import CommandHandler, get_command_handlers
from amussis.base.config import ConfigView, load_config
from amussis.base.config.trust import set_runtime_trust_all
from amussis.base.discovery.paths import get_default_scan_path, get_project_root
from amussis.base.discovery.source import set_exclusions, set_respect_gitignore
from amussis.base.exception_sets import (
    EXIT_INTERRUPTED,
    EXIT_USAGE,
    CommandError,
)
from amussis.base.output.emit import emit_document, emit_error, emit_interrupted
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.output.logging_setup import configure_logging
from amussis.base.output.pipe_guard import (
    BROKEN_PIPE_EXIT,
    silence_stdout_after_broken_pipe,
)
from amussis.base.output.terminal import colorize
from amussis.base.registry import detector_names, on_detector_registered
from amussis.base.runtime_state import runtime_scope
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.plan_state import plan_path_for_state
from amussis import state_scoring as _state_scoring  # noqa: F401  (bootstrap: subscribes policy registration sync)
from amussis.engine.state_api import load_state_read_only
from amussis.state_io import get_state_dir, load_state, resolve_state_path, state_dir_anchor
from amussis.app.cli_support.dispatch import (  # noqa: F401  (re-exported: attempt telemetry)
    _attempt_outcome,
    _attempt_subcommand,
    _flush_stderr_quietly,
    _invoke_handler,
    _reconfigure_standard_streams,
    _record_attempt,
    _record_parse_usage_attempt,
    _resolve_explicit_state,
)

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _get_detector_names_cached() -> tuple[str, ...]:
    """Compute detector names once until cache invalidation."""
    return tuple(detector_names())


def _get_detector_names() -> list[str]:
    """Return cached detector names, computing on first access."""
    return list(_get_detector_names_cached())


def _invalidate_detector_names_cache() -> None:
    """Invalidate detector-name cache when runtime registrations change."""
    _get_detector_names_cached.cache_clear()


on_detector_registered(_invalidate_detector_names_cache)


def create_parser() -> argparse.ArgumentParser:
    """Return the top-level argparse parser.

    Uses the static ``LANG_NAMES`` manifest rather than resolving plugins: the
    help text only needs the names, and resolving them costs ~190 ms of cold
    start.  Dispatch still resolves real language configs.
    """
    return _create_parser(langs=list(LANG_NAMES), detector_names=_get_detector_names())


def _apply_persisted_exclusions(
    args: argparse.Namespace,
    config: Mapping[str, Any],
) -> None:
    """Merge CLI --exclude with persisted config.exclude and apply globally."""
    cli_exclusions = getattr(args, "exclude", None) or []
    persisted_raw = config.get("exclude", [])
    persisted = (
        [entry for entry in persisted_raw if isinstance(entry, str)]
        if isinstance(persisted_raw, list)
        else []
    )
    combined = list(cli_exclusions) + [e for e in persisted if e not in cli_exclusions]
    if not combined:
        return
    set_exclusions(combined)
    if cli_exclusions:
        print(
            colorize(f"  Excluding: {', '.join(combined)}", "dim", stream=sys.stderr),
            file=sys.stderr,
        )
        return
    print(
        colorize(
            f"  Excluding (from config): {', '.join(combined)}", "dim",
            stream=sys.stderr,
        ),
        file=sys.stderr,
    )


def _apply_gitignore_preference(config: Mapping[str, Any]) -> None:
    """Apply the project-scoped ``respect_gitignore`` key (default True)."""
    set_respect_gitignore(ConfigView.from_mapping(config).respect_gitignore)


def _project_root_from_state_path(state_path_value: str | Path | None) -> Path | None:
    """Infer project root from an explicit state path under ``.amussis``.

    The name+ancestor conjuncts are owned by :func:`state_dir_anchor`; this
    helper only adapts that shared addressing predicate to the CLI's optional
    value.
    """
    if state_path_value in (None, ""):
        return None
    return state_dir_anchor(state_path_value)


def _refuse_untrusted_state_dir(project_root: Path | None = None) -> None:
    """Refuse ``.amussis`` state that could write outside the project.

    Two layers run before the command handler: the directory and its direct
    entries first, then a bounded walk of every nested artifact root. The
    refusal policy, the plugin-file exemption, the budgets and the cost all
    live with the walk in
    :mod:`amussis.app.commands.helpers.state_tree_containment`.
    """
    refuse_untrusted_state_top_level(project_root)
    refuse_nested_state_entries(project_root)


def _saved_review_path(args: argparse.Namespace, runtime_root: Path) -> str | None:
    try:
        state_file = state_path(args)
        load = load_state_read_only if read_only_mode(args) else load_state
        saved_path = scan_path_of(load(state_file)) if state_file else None
        return str((runtime_root / saved_path).resolve()) if saved_path else None
    except (OSError, KeyError, ValueError, TypeError, AttributeError, CommandError) as exc:
        log_best_effort_failure(logger, "resolve default review path from saved state", exc)
        return None


def _resolve_default_path(args: argparse.Namespace) -> None:
    """Fill args.path from detected language or default source path.

    For the review command, the last scan path (stored in state) is used as the
    default so that ``amussis review --prepare`` works on the same scope as the
    preceding scan even when the project files are not under ``src/``.

    The value is always a directory that exists.  ``get_default_scan_path``
    honours the language's ``default_src`` only when it is really there and
    falls back to the project root otherwise, so a root-level project is never
    refused over a ``<root>/src`` nobody named.  Both an auto-detected language
    and an explicit ``--lang`` go through that one rule.

    ``plugins`` is exempt from the fill: its documented default is the
    plugin directory ``.amussis/plugins`` (applied by the command layer's
    ``_default_plugins_dir``), not a scan target, and filling a scan default
    here would point a bare ``plugins trust`` at the project root instead.
    ``skill install --path`` is likewise an install dir, not a scan target.
    ``main()`` refuses an empty target before this runs, so the exemption
    does not reopen the empty-``--path`` hole.
    """
    if getattr(args, "command", None) in {"plugins", "skill"}:
        return
    refuse_empty_target_args(args)
    if getattr(args, "path", None) is not None or not hasattr(args, "path"):
        return
    runtime_root = get_project_root()
    if getattr(args, "command", None) == "review":
        saved_path = _saved_review_path(args, runtime_root)
        if saved_path is not None:
            args.path = saved_path
            return
    lang = resolve_lang(args, read_only=read_only_mode(args))
    default_path = get_default_scan_path(
        project_root=runtime_root, default_src=lang.default_src if lang else None
    )
    args.path = str(default_path)


def _load_shared_runtime(args: argparse.Namespace) -> None:
    """Load config/state and attach shared objects to parsed args."""
    if (read_only := read_only_mode(args)) and args.command != "status":
        return  # read-only review modes build their own runtime
    strip = None if read_only else strip_embedded_state_config
    config = load_config(read_only=read_only, strip_config_fn=strip)
    state_file = state_path(args)
    state = (load_state_read_only if read_only else load_state)(state_file)
    _apply_persisted_exclusions(args, config)
    _apply_gitignore_preference(config)
    args.runtime = CommandRuntime(config=config, state=state, state_path=state_file)


def _looks_like_amussis_checkout(root: Path) -> bool:
    """Return True when *root* appears to be the amussis source checkout."""
    package_dir = root / "amussis"
    pyproject = root / "pyproject.toml"
    if not package_dir.is_dir() or not (package_dir / "__init__.py").is_file():
        return False
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8")
    except OSError:
        return False
    return 'name = "amussis"' in text or "name='amussis'" in text


def _running_installed_package_from_checkout(
    *,
    cwd_root: Path | None = None,
    module_file: str | Path | None = None,
) -> bool:
    """Detect running an installed package while standing in a repo checkout."""
    root = (cwd_root or get_project_root()).resolve()
    if not _looks_like_amussis_checkout(root):
        return False
    current_module = Path(module_file or __file__).resolve()
    try:
        current_module.relative_to(root)
        return False
    except ValueError:
        return True


def _warn_if_running_installed_package_from_checkout() -> None:
    """Emit a warning when CLI resolution bypasses the current checkout."""
    if not _running_installed_package_from_checkout():
        return
    root = get_project_root().resolve()
    print(
        colorize(
            "  WARNING: running installed amussis package while current directory "
            "looks like the amussis checkout.",
            "yellow",
            stream=sys.stderr,
        ),
        file=sys.stderr,
    )
    print(
        colorize(
            f"  Current checkout: {root}",
            "dim",
            stream=sys.stderr,
        ),
        file=sys.stderr,
    )
    print(
        colorize(
            "  Use `python -m amussis ...` or `./.venv/bin/amussis ...` here "
            "to run the local checkout instead of the installed package.",
            "dim",
            stream=sys.stderr,
        ),
        file=sys.stderr,
    )


def _wants_error_document(
    args: argparse.Namespace,
    *,
    handler_started: bool = False,
    document_emitted: bool = False,
) -> bool:
    """Whether this invocation's JSON refusal is the funnel's to write.

    Gated on the command rather than applied to every JSON-shaped flag.
    ``detect --json`` and ``backlog --format json`` have no in-command
    emission on their *validation* paths, so the funnel owns those refusals
    -- including one raised before the handler runs.  But ``detect`` also has
    a self-emitting failure path: an external tool (cargo check, cppcheck)
    that printed real findings and then died mid-run.  There the payload
    itself is the machine document -- it already carries
    ``status``/``error_kind``/``message`` -- the refusal travels on stderr
    and the exit code, and a funnel error envelope appended after it would
    corrupt stdout into two JSON documents.  Those raises carry
    ``CommandError(document_emitted=True)``, and the funnel stays out.

    ``status``/``next``/``show`` in JSON mode have handler-time refusal
    paths that write their own document and then re-raise (the scan-required
    gate).  The funnel therefore stays out once the handler has run, so those
    paths keep exactly one document.  ``status`` self-emits for *every*
    handler-time refusal it raises in JSON mode (scan-required and the
    pre-gate flag/language refusals alike); ``next``/``show`` self-emit for all
    handler-time ``CommandError``s.  A refusal raised *before* dispatch
    (an empty ``--state``, an untrusted state entry) never reaches the
    in-command emission, so the funnel fills that gap and the caller still
    gets exactly one document.  ``handler_started`` is the seam for those
    two; ``main`` sets it immediately before invoking the resolved handler.

    ``review --coverage --format json`` is the one review mode that publishes
    a machine document. Its scan gate writes that document in-command and
    marks the exception; every other refusal of that mode -- a mode conflict
    after dispatch, an untrusted target or state entry, a config load failure
    -- is the funnel's, so stdout holds exactly one document instead of
    staying empty. Non-coverage review modes refuse JSON in-handler with
    ``document_emitted=True``; early refusals before that check still get
    the funnel's envelope. ``plan resolve --json`` and ``plan queue`` JSON
    self-emit handler-time refusals and mark them; pre-dispatch refusals get
    the funnel's envelope.
    """
    if document_emitted:
        return False
    command = getattr(args, "command", None)
    if command in {"detect", "skill"}:
        return bool(getattr(args, "json", False))
    if command == "backlog":
        return getattr(args, "format", "terminal") == "json"
    if command in {"status", "next", "show"} and not handler_started:
        return bool(getattr(args, "json", False)) or (
            getattr(args, "format", "terminal") == "json"
        )
    if command in {"review", "gate", "trend", "langs", "state"}:
        return bool(getattr(args, "json", False)) or getattr(args, "format", "terminal") == "json"
    if command == "plan":
        action = getattr(args, "plan_action", None)
        if action == "queue" and not handler_started:
            return bool(getattr(args, "json", False)) or getattr(args, "format", "terminal") == "json"
        return action == "resolve" and bool(getattr(args, "json", False))
    if command == "dev":
        # ``dev workflow --json`` publishes a metrics document; its
        # handler-time failures belong to the funnel (the handler emits no
        # error document of its own), so a JSON refusal still answers with
        # exactly one document instead of prose-only stdout . ``dev scaffold-lang`` never publishes JSON, so it stays out.
        if getattr(args, "dev_action", None) != "workflow":
            return False
        return bool(getattr(args, "json", False)) or (
            getattr(args, "format", "terminal") == "json"
        )
    return False


def _command_error_document(exc: CommandError) -> dict[str, object]:
    """The machine-readable refusal for a command that asked for JSON.

    ``detect --json`` and ``backlog --format json`` refused a bad invocation
    with prose on stderr and an *empty stdout*, so ``... | jq`` got nothing to
    parse and a wrapper could not tell a refusal from a crash.  The shape is
    the one ``status --json`` already writes (``app/commands/status/cmd.py``),
    so one parser reads all of them, and the prose remedy still reaches stderr
    through the same funnel.
    """
    return {
        "error": {
            "code": exc.code,
            "exit_code": exc.exit_code,
            "message": exc.message,
            "details": dict(exc.details),
        }
    }


def _resolve_handler(command: str) -> CommandHandler:
    """Resolve a CLI command name to its typed handler callable."""
    return get_command_handlers()[command]


def _parse_invocation() -> argparse.Namespace | None:
    if len(sys.argv) == 2 and sys.argv[1] in {"--version", "-V"}:
        print(cli_version_string())
        return None

    parser = create_parser()
    try:
        args = parser.parse_args()
    except SystemExit as exc:
        if exc.code == EXIT_USAGE:
            _record_parse_usage_attempt()
        raise
    normalize_output_options(args)
    configure_logging(level=getattr(args, "log_level", None))
    if bool(getattr(args, "trust_plugins", False)):
        set_runtime_trust_all(True)
    if not args.command:
        # A missing required command is a usage error, not success: help
        # goes to stderr and the exit code is 2, matching argparse's own
        # refusal for a missing subcommand . ``--help``
        # still exits 0 on stdout via argparse before this point.
        parser.print_help(sys.stderr)
        sys.exit(EXIT_USAGE)
    return args


def _apply_state_trust_gates(args: argparse.Namespace, runtime: Any) -> None:
    pre_anchor_root = get_project_root()
    refuse_untrusted_state_top_level(pre_anchor_root)
    explicit_state_file = _resolve_explicit_state(
        args,
        pre_anchor_root,
        runtime,
        resolve_state_path=resolve_state_path,
        plan_path_for_state=plan_path_for_state,
    )
    refuse_nested_state_entries(pre_anchor_root)
    inferred = _project_root_from_state_path(explicit_state_file)
    if inferred is not None:
        runtime.project_root = inferred
    _warn_if_running_installed_package_from_checkout()
    if inferred is not None and inferred != pre_anchor_root:
        _refuse_untrusted_state_dir(inferred)


def _handle_command_error(
    args: argparse.Namespace,
    exc: CommandError,
    *,
    handler_started: bool,
    state_dir: Path | None,
) -> None:
    _record_attempt(
        args,
        exit_code=exc.exit_code,
        error_code=exc.code,
        state_dir=state_dir,
    )
    try:
        if _wants_error_document(
            args,
            handler_started=handler_started,
            document_emitted=exc.document_emitted,
        ):
            emit_document(_command_error_document(exc))
    except BrokenPipeError:
        # The original command failure owns its exit code. Suppress only
        # the failed payload write; the command's own error remains loud.
        silence_stdout_after_broken_pipe()
    except OSError as write_exc:
        # A genuine refusal-document write failure (for example ENOSPC)
        # keeps the existing diagnostic and taxonomy exit code.
        silence_stdout_after_broken_pipe()
        emit_error(f"Could not write output: {write_exc}")
    emit_error(exc.message)
    sys.exit(exc.exit_code)


def _record_system_exit(
    args: argparse.Namespace, exc: SystemExit, state_dir: Path | None
) -> None:
    if isinstance(exc.code, int):
        _record_attempt(
            args, exit_code=exc.code, error_code=None, state_dir=state_dir
        )


def main() -> None:
    """Run the CLI with pipe and shutdown handling."""
    run_with_attempt_finalization(_main, _record_attempt)


def _main() -> tuple[argparse.Namespace, Path | None] | None:
    _reconfigure_standard_streams()
    args = _parse_invocation()
    if args is None:
        return None

    handler_started = False
    # Captured only after the state-trust gates pass (below); ``None``
    # therefore means "untrusted or not yet checked — record nothing".
    attempt_state_dir: Path | None = None
    try:
        refuse_empty_target_args(args)
        refuse_empty_output_arg(args)
        with runtime_scope() as runtime:
            _apply_state_trust_gates(args, runtime)
            attempt_state_dir = get_state_dir()
            _resolve_default_path(args)
            if args.command != "state":
                _load_shared_runtime(args)
            handler = _resolve_handler(args.command)
            handler_started = True
            _invoke_handler(args, handler, emit_error=emit_error)
    except CommandError as exc:
        _handle_command_error(
            args, exc, handler_started=handler_started, state_dir=attempt_state_dir
        )
    except BrokenPipeError:
        _record_attempt(args, exit_code=BROKEN_PIPE_EXIT, state_dir=attempt_state_dir)
        raise
    except KeyboardInterrupt:
        _record_attempt(args, exit_code=EXIT_INTERRUPTED, state_dir=attempt_state_dir)
        emit_interrupted()
        sys.exit(EXIT_INTERRUPTED)
    except SystemExit as exc:
        _record_system_exit(args, exc, attempt_state_dir)
        raise
    except Exception:
        _record_attempt(args, exit_code=1, state_dir=attempt_state_dir)
        raise
    finally:
        # A dead stderr (closed pipe / full device) must never convert a
        # completed command into interpreter-shutdown rc 120: flush
        # best-effort, and on failure point the fd at devnull so the
        # shutdown flush is a no-op (mirrors the stdout broken-pipe guard).
        _flush_stderr_quietly()
    return args, attempt_state_dir


if __name__ == "__main__":
    main()
