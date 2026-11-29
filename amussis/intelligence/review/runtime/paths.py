"""Shared runtime path resolution for review command flows.

All override hooks live here so tests patch a single module instead of
per-command boilerplate.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError

#: Filename parts that would move a session-scoped artifact out of its own
#: directory, i.e. turn a generated name into a path selector.
_UNSAFE_TOKEN_PARTS = ("/", "\\", "..")

# ── Test override hooks (monkeypatch these in tests) ──────────────
PROJECT_ROOT: Path | None = None
REVIEW_PACKET_DIR: Path | None = None
SUBAGENT_RUNS_DIR: Path | None = None
EXTERNAL_SESSION_ROOT: Path | None = None


def runtime_project_root(*, project_root_override: Path | None = None) -> Path:
    """Resolve project root with optional test override hook."""
    override = project_root_override if project_root_override is not None else PROJECT_ROOT
    if isinstance(override, Path):
        return override
    return get_project_root()


def review_packet_dir(
    *,
    project_root_override: Path | None = None,
    review_packet_dir_override: Path | None = None,
) -> Path:
    """Resolve `.amussis/review_packets` with optional override."""
    override = review_packet_dir_override if review_packet_dir_override is not None else REVIEW_PACKET_DIR
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "review_packets"


def validate_path_token(token: object, *, label: str) -> str:
    """Return ``token`` stripped, refusing anything that escapes its directory.

    Every session-scoped name a run generates ends up as a filename, so the
    check that guards the operator-supplied ``--session-id`` has to guard
    generated stamps too: once a value reaches a path it is a path selector,
    whoever produced it.  ``label`` names the value in the caller's voice so
    the error stays attributable (``"--session-id"`` for CLI input).
    """
    text = token.strip() if isinstance(token, str) else ""
    if not text:
        raise CommandError(f"Error: {label} is required.", exit_code=2)
    if any(part in text for part in _UNSAFE_TOKEN_PARTS):
        raise CommandError(f"Error: invalid {label} value.", exit_code=2)
    return text


def blind_packet_path(
    *,
    stamp: str,
    project_root_override: Path | None = None,
) -> Path:
    """Resolve THIS run's blind packet under `.amussis/review_packets`.

    ``stamp`` is required and must identify exactly one run.  One shared
    filename was the clobber: two concurrent ``review --prepare`` (or
    ``--run-batches``) runs wrote the same file, the second overwrote the
    first, and the first reviewer's honest submission then failed provenance
    as a hash mismatch.  Nobody is meant to guess the name — take the path
    from ``query.json["blind_packet_path"]`` or the printed
    ``Blind packet: <path>`` line.
    """
    token = validate_path_token(stamp, label="blind packet stamp")
    packet_dir = review_packet_dir(project_root_override=project_root_override)
    return packet_dir / f"review_packet_blind_{token}.json"


# COMPAT(read-only): the pre-session-scoping blind packet, and the only place
# the unstamped name is still read.  A payload written before provenance
# carried ``packet_path`` records just ``packet_sha256``, and that hash can
# only ever match THIS file — nothing else writes the name any more, so the
# import would report "blind packet not found" without it.  Removable once no
# pre-``packet_path`` payload is expected to be imported.
def legacy_blind_packet_path(
    *,
    project_root_override: Path | None = None,
) -> Path:
    """Return the unstamped blind packet path, for legacy provenance reads.

    The state directory is taken as the *parent of the review packet
    directory*, not from ``get_state_dir()``: the sibling branch in
    ``importing/policy.py`` resolves an explicit relative ``packet_path``
    against ``runtime_project_root()``, and both branches of one provenance
    decision have to honour the same override chain or a caller that pins
    ``PROJECT_ROOT`` would trust one root and look for the legacy file in
    another.  Going through ``review_packet_dir`` also keeps this read inside
    the test state sandbox — that resolver is a registered
    ``STATE_PATH_RESOLVERS`` entry — without spelling a ``.amussis``
    literal here.
    """
    return (
        review_packet_dir(project_root_override=project_root_override).parent
        / "review_packet_blind.json"
    )


def subagent_runs_dir(
    *,
    project_root_override: Path | None = None,
    subagent_runs_dir_override: Path | None = None,
) -> Path:
    """Resolve subagent run artifact directory with optional override."""
    override = subagent_runs_dir_override if subagent_runs_dir_override is not None else SUBAGENT_RUNS_DIR
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "subagents" / "runs"


def external_session_root(
    *,
    project_root_override: Path | None = None,
    external_session_root_override: Path | None = None,
) -> Path:
    """Resolve external review session root with optional override."""
    override = external_session_root_override if external_session_root_override is not None else EXTERNAL_SESSION_ROOT
    if isinstance(override, Path):
        return override
    return runtime_project_root(project_root_override=project_root_override) / ".amussis" / "external_review_sessions"


__all__ = [
    "blind_packet_path",
    "external_session_root",
    "legacy_blind_packet_path",
    "review_packet_dir",
    "runtime_project_root",
    "subagent_runs_dir",
    "validate_path_token",
]
