"""CLI entrypoint for review command."""

from __future__ import annotations

import argparse
import subprocess  # nosec B404
import sys
from dataclasses import dataclass

from amussis.app.commands.helpers.command_runtime import (
    command_runtime,
    read_only_mode,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.state import (
    refuse_target_outside_state_root,
    require_scan_metrics,
)
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.emit import emit_document
from amussis.base.output.terminal import colorize
from amussis.base.process_runner import run_bounded
from amussis.intelligence.review.runtime.paths import (
    runtime_project_root as _runtime_project_root,
)

from .coverage import cmd_review_coverage
from .followup_scan import (
    FOLLOWUP_SCAN_TIMEOUT_SECONDS,
    FollowupScanDeps,
    run_followup_scan_or_raise,
)
from .importing.cmd import do_import, do_validate_import
from .init_key import do_init_key
from .trust_dimensions import do_trust_dimensions, do_untrust_dimensions
from .importing.flags import ReviewImportConfig
from .merge import do_merge
from .preflight import review_rerun_preflight
from .prepare import do_prepare


@dataclass(frozen=True)
class ReviewOptions:
    """All user-facing review command options extracted once from argparse."""

    merge: bool = False
    import_file: str | None = None
    validate_import_file: str | None = None
    allow_partial: bool = False
    scan_after_import: bool = False
    path: str = "."
    dry_run: bool = False
    manual_override: bool = False
    attested_external: bool = False
    operator_attested: bool = False
    attest: str | None = None
    resolve_missing: bool = False
    prepare: bool = False
    coverage: bool = False
    init_key: bool = False
    force: bool = False
    trust_dimensions: str | None = None
    untrust_dimensions: str | None = None

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> ReviewOptions:
        return cls(
            merge=bool(getattr(args, "merge", False)),
            import_file=getattr(args, "import_file", None),
            validate_import_file=getattr(args, "validate_import_file", None),
            allow_partial=bool(getattr(args, "allow_partial", False)),
            scan_after_import=bool(getattr(args, "scan_after_import", False)),
            path=str(getattr(args, "path", ".") or "."),
            dry_run=bool(getattr(args, "dry_run", False)),
            manual_override=bool(getattr(args, "manual_override", False)),
            attested_external=bool(getattr(args, "attested_external", False)),
            operator_attested=bool(getattr(args, "operator_attested", False)),
            attest=getattr(args, "attest", None),
            resolve_missing=bool(getattr(args, "resolve_missing", False)),
            prepare=bool(getattr(args, "prepare", False)),
            coverage=bool(getattr(args, "coverage", False)),
            init_key=bool(getattr(args, "init_key", False)),
            force=bool(getattr(args, "force", False)),
            trust_dimensions=getattr(args, "trust_dimensions", None),
            untrust_dimensions=getattr(args, "untrust_dimensions", None),
        )


def _enable_live_review_output() -> None:
    """Best-effort: force line-buffered review output for non-TTY callers."""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(line_buffering=True, write_through=True)
        except (OSError, ValueError, TypeError) as exc:
            _ = exc


def _require_lang(lang) -> None:
    if lang:
        return
    raise UsageError("Could not detect language. Use --lang.")

def _run_followup_scan_after_import(*, lang, state_file, scan_path: str) -> None:
    """Re-enter scan after a successful plain ``--import``.

    The shared ``run_followup_scan`` honours the queue gate (deferring with
    exit 0 when queued work is unfinished), spawns the child scan pinned to
    the imported state file, and a child failure must never become ours — it
    surfaces as exit 1 with ``details.child_exit_code``.
    """
    run_followup_scan_or_raise(
        lang_name=lang.name,
        scan_path=scan_path,
        state_file=state_file,
        deps=FollowupScanDeps(
            project_root=_runtime_project_root(),
            timeout_seconds=FOLLOWUP_SCAN_TIMEOUT_SECONDS,
            python_executable=sys.executable,
            subprocess_run=run_bounded,
            timeout_error=subprocess.TimeoutExpired,
            colorize_fn=colorize,
        ),
        error_message="Error: follow-up scan failed with exit code {code}.",
    )

def _mode_flags(opts: ReviewOptions) -> list[bool]:
    return [
        opts.init_key,
        opts.trust_dimensions is not None,
        opts.untrust_dimensions is not None,
        opts.merge,
        bool(opts.import_file),
        bool(opts.validate_import_file),
        opts.coverage,
    ]


def _require_nonempty_trust_paths(opts: ReviewOptions) -> None:
    """Reject blank ``--trust-dimensions`` / ``--untrust-dimensions`` strings.

    These are sentinel-dispatch flags; the original truthiness test treated
    the empty string as "flag not supplied" and silently fell through to the
    default prepare flow.
    """
    for label, value in (
        ("--trust-dimensions", opts.trust_dimensions),
        ("--untrust-dimensions", opts.untrust_dimensions),
    ):
        if value is not None and not value.strip():
            raise UsageError(f"{label} requires a non-empty FILE path.")


def _explicit_mode_names(opts: ReviewOptions) -> list[str]:
    """User-facing flag names for every explicit review mode selected."""
    explicit_modes: list[str] = []
    if opts.init_key:
        explicit_modes.append("--init-key")
    if opts.trust_dimensions is not None:
        explicit_modes.append("--trust-dimensions")
    if opts.untrust_dimensions is not None:
        explicit_modes.append("--untrust-dimensions")
    if opts.merge:
        explicit_modes.append("--merge")
    if opts.import_file:
        explicit_modes.append("--import")
    if opts.validate_import_file:
        explicit_modes.append("--validate-import")
    if opts.coverage:
        explicit_modes.append("--coverage")
    return explicit_modes


def _validate_single_mode_flag(mode_flags: list[bool]) -> None:
    if sum(1 for enabled in mode_flags if enabled) <= 1:
        return
    raise UsageError(
        "choose one review mode per command "
        "(--init-key | --trust-dimensions | --untrust-dimensions | "
        "--merge | --import | --validate-import | --coverage)."
    )


def _validate_operator_attested_conflicts(opts: ReviewOptions) -> None:
    conflicts = (
        (
            opts.manual_override,
            "--operator-attested cannot be combined with --manual-override.",
        ),
        (
            opts.attested_external,
            "--operator-attested cannot be combined with --attested-external.",
        ),
        (
            opts.allow_partial,
            "--operator-attested cannot be combined with --allow-partial; "
            "operator-attested score imports require fully valid issues payloads.",
        ),
    )
    if not opts.operator_attested:
        return
    for conflicting, message in conflicts:
        if conflicting:
            raise UsageError(message)


def _validate_prepare_mode_conflict(
    opts: ReviewOptions, mode_flags: list[bool]
) -> None:
    if not opts.prepare or not any(mode_flags):
        return
    modes = ", ".join(_explicit_mode_names(opts))
    raise UsageError(
        f"--prepare cannot be combined with {modes}. --prepare is "
        "the default review flow spelled out loud, not a step that feeds "
        "another mode -- run `amussis review` (or `--prepare`) alone to "
        "prepare, then choose one mode per command."
    )


def _validate_mode_selection(
    opts: ReviewOptions,
    *,
    mode_flags: list[bool],
) -> None:
    _validate_single_mode_flag(mode_flags)
    if opts.force and not opts.init_key:
        raise UsageError("--force is only valid with --init-key.")
    _validate_operator_attested_conflicts(opts)
    _validate_prepare_mode_conflict(opts, mode_flags)

def _is_default_prepare_mode(opts: ReviewOptions, mode_flags: list[bool]) -> bool:
    """True when the command will run the default prepare flow (no explicit mode)."""
    return not any(mode_flags)


def _refuse_json_outside_coverage(args: argparse.Namespace, opts: ReviewOptions) -> None:
    """Refuse ``--format json`` on every mode except ``--coverage``.

    Only ``--coverage`` publishes a machine document; the other modes are
    prose-only, so silently accepting the flag made an agent parse prose
    expecting JSON . Refusing with exit 2
    matches the argparse contract for a flag combination the command does
    not offer; the coverage mode keeps honoring the flag.
    """
    wants_json = bool(getattr(args, "json", False)) or (
        getattr(args, "format", "terminal") == "json"
    )
    if wants_json and not opts.coverage:
        exc = UsageError(
            "--format json is only available with --coverage: the other "
            "review modes (--prepare/--import/--validate-import/--merge) "
            "emit prose only. Drop --format json, or run "
            "`review --coverage --format json` for the machine document.",
            document_emitted=True,
        )
        # The JSON caller is owed the standard error document on stdout,
        # never an empty stream: emit it here and mark the
        # exception so the funnel stays out of stdout.
        emit_document(
            {
                "error": {
                    "code": exc.code,
                    "exit_code": exc.exit_code,
                    "message": exc.message,
                    "details": dict(exc.details),
                }
            }
        )
        raise exc

def _run_review_mode(
    args: argparse.Namespace,
    *,
    opts: ReviewOptions,
    runtime,
    state,
    lang,
    state_file,
) -> None:
    if opts.coverage:
        cmd_review_coverage(args, state, lang)
        return
    if opts.merge:
        do_merge(args)
        return
    if opts.validate_import_file:
        do_validate_import(
            opts.validate_import_file,
            lang,
            import_config=ReviewImportConfig(
                config=runtime.settings,
                allow_partial=opts.allow_partial,
                manual_override=opts.manual_override,
                attested_external=opts.attested_external,
                operator_attested=opts.operator_attested,
                manual_attest=opts.attest,
                resolve_missing=opts.resolve_missing,
            ),
            state_file=state_file,
        )
        return

    if opts.import_file:
        pending_error = do_import(
            opts.import_file,
            state,
            lang,
            state_file,
            import_config=ReviewImportConfig(
                config=runtime.settings,
                allow_partial=opts.allow_partial,
                manual_override=opts.manual_override,
                attested_external=opts.attested_external,
                operator_attested=opts.operator_attested,
                manual_attest=opts.attest,
                resolve_missing=opts.resolve_missing,
            ),
            dry_run=opts.dry_run,
        )
        if opts.scan_after_import and not opts.dry_run:
            _run_followup_scan_after_import(
                lang=lang,
                state_file=state_file,
                scan_path=opts.path,
            )
        if isinstance(pending_error, CommandError):
            raise pending_error
        return
    review_rerun_preflight(
        state,
        args,
        state_file=state_file,
        config=runtime.settings,
    )
    do_prepare(args, state, lang, state_file, config=runtime.config)

def cmd_review(args: argparse.Namespace) -> None:
    """Prepare or import subjective code review issues."""
    _enable_live_review_output()
    opts = ReviewOptions.from_args(args)
    mode_flags = _mode_flags(opts)
    _require_nonempty_trust_paths(opts)
    if not opts.init_key:
        target = getattr(args, "path", None)
        if target:
            refuse_target_outside_state_root(args, target, command="review")
    _refuse_json_outside_coverage(args, opts)
    _validate_mode_selection(
        opts,
        mode_flags=mode_flags,
    )
    if opts.init_key:
        do_init_key(force=opts.force)
        return
    if opts.trust_dimensions is not None:
        do_trust_dimensions(opts.trust_dimensions)
        return
    if opts.untrust_dimensions is not None:
        do_untrust_dimensions(opts.untrust_dimensions)
        return

    # Validation reads state read-only (it runs the import refusal gates on a
    # copy); loading it write-capably here would consolidate a legacy layout
    # right before printing that nothing changed.
    validate_only = bool(getattr(args, "validate_import_file", None))
    read_only = read_only_mode(args)
    runtime = command_runtime(
        args, read_only=read_only, with_state=not validate_only
    )
    state_file = runtime.state_path
    state = runtime.state
    lang = resolve_lang(args, read_only=read_only)
    _require_lang(lang)

    if _is_default_prepare_mode(opts, mode_flags):
        require_scan_metrics(state)

    _run_review_mode(
        args,
        opts=opts,
        runtime=runtime,
        state=state,
        lang=lang,
        state_file=state_file,
    )
