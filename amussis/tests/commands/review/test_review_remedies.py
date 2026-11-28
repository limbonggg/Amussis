"""Review must only offer remedies its own parser can honour.

Import refreshes the scorecard through ``scan``'s shared emitter, whose hint
used to name ``--no-badge``/``--badge-path`` -- flags ``review`` does not parse
(only ``AMUSSIS_NO_BADGE``/``AMUSSIS_BADGE_PATH`` work). The missing-dimension
rerun named ``--prepare --scan-after-import``; ``--prepare`` writes a packet and
never imports or scans, so the command could not close the gap it was offered
for.
"""

from __future__ import annotations

from types import SimpleNamespace

from amussis.app.commands.review.importing import cmd as import_cmd
from amussis.app.commands.scan import artifacts as scan_artifacts
from amussis.app.output.scorecard import get_badge_config
from amussis.base.config.schema import CONFIG_SCHEMA
from amussis.base.output.contract import OutputResult
from amussis.cli import create_parser
from amussis.intelligence.review.batch import scope


def _stub_badge_helpers(monkeypatch, tmp_path):
    monkeypatch.setattr(scan_artifacts, "colorize", lambda text, _style: text)
    monkeypatch.setattr(
        scan_artifacts,
        "_load_scorecard_helpers",
        lambda: (
            lambda _state, _path: None,
            lambda _args, _config: (tmp_path / "scorecard.png", False),
        ),
    )


def test_review_badge_refresh_passes_env_only_remedies(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _emit(args, config, state):
        captured["remedies"] = args.badge_remedies
        return None, OutputResult(ok=True, status="skipped", message="test")

    monkeypatch.setattr(import_cmd, "emit_scorecard_badge", _emit)
    state = {
        "last_scan": "2026-03-10T00:00:00+00:00",
        "dimension_scores": {
            "Code quality": {
                "checks": 10,
                "detectors": {"smells": {"potential": 10}},
            }
        },
    }

    refreshed = import_cmd._refresh_scorecard_after_import(
        state=state,
        config={},
        assessment_policy=SimpleNamespace(assessments_present=True, trusted=True),
    )

    assert refreshed is True
    assert captured["remedies"] == scan_artifacts.REVIEW_BADGE_REMEDIES == (
        "AMUSSIS_NO_BADGE=true",
        "AMUSSIS_BADGE_PATH=<path>",
    )


def test_review_badge_hint_names_env_vars_not_scan_flags(
    monkeypatch, capsys, tmp_path
) -> None:
    _stub_badge_helpers(monkeypatch, tmp_path)
    args = SimpleNamespace(
        no_badge=False,
        badge_path=None,
        badge_remedies=scan_artifacts.REVIEW_BADGE_REMEDIES,
    )

    scan_artifacts.emit_scorecard_badge(args, {}, {})

    out = capsys.readouterr().out
    assert "disable: AMUSSIS_NO_BADGE=true" in out
    assert "move: AMUSSIS_BADGE_PATH=<path>" in out
    assert "--no-badge" not in out
    assert "--badge-path" not in out


def test_scan_badge_hint_keeps_scan_flags(monkeypatch, capsys, tmp_path) -> None:
    _stub_badge_helpers(monkeypatch, tmp_path)

    scan_artifacts.emit_scorecard_badge(
        SimpleNamespace(no_badge=False, badge_path=None), {}, {}
    )

    out = capsys.readouterr().out
    assert "disable: --no-badge" in out
    assert "move: --badge-path <path>" in out


def test_missing_dimensions_command_uses_a_mode_that_imports() -> None:
    command = scope.missing_dimensions_command(
        missing_dims=["low_level_elegance"],
        scan_path="src",
    )

    assert command == (
        "amussis review --run-batches --scan-after-import "
        "--path src --dimensions low_level_elegance"
    )
    parsed = create_parser().parse_args(command.split()[1:])
    assert parsed.run_batches is True
    assert parsed.scan_after_import is True
    assert parsed.dimensions == "low_level_elegance"
    assert parsed.path == "src"


def test_env_badge_path_moves_the_review_badge_output(
    monkeypatch, tmp_path, capsys
) -> None:
    """``AMUSSIS_BADGE_PATH`` must beat the schema-default config value.

    ``load_config`` always fills ``badge_path: "scorecard.png"``; ranking that
    fill above the env var made the review hint promise a move the resolver
    ignored. Drive the real resolver through the shared emitter and record the
    path it would write.
    """
    written: list = []
    target = tmp_path / "env-badge.png"
    monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
    monkeypatch.setenv("AMUSSIS_BADGE_PATH", str(target))
    monkeypatch.setattr(scan_artifacts, "colorize", lambda text, _style: text)
    monkeypatch.setattr(
        scan_artifacts,
        "_load_scorecard_helpers",
        lambda: (lambda _state, path: written.append(path), get_badge_config),
    )
    args = SimpleNamespace(
        no_badge=False,
        badge_path=None,
        badge_remedies=scan_artifacts.REVIEW_BADGE_REMEDIES,
    )

    scan_artifacts.emit_scorecard_badge(
        args,
        {"badge_path": CONFIG_SCHEMA["badge_path"].default},
        {},
    )

    assert written == [target]
    assert "move: AMUSSIS_BADGE_PATH=<path>" in capsys.readouterr().out


def test_explicit_non_default_config_path_still_beats_env(
    monkeypatch, tmp_path
) -> None:
    """A deliberately configured non-default path remains the operator choice."""
    monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
    monkeypatch.setenv("AMUSSIS_BADGE_PATH", str(tmp_path / "env-badge.png"))

    path, disabled = get_badge_config(
        SimpleNamespace(no_badge=False, badge_path=None),
        {"badge_path": "badges/custom.png"},
    )

    assert disabled is False
    assert path is not None
    assert path.name == "custom.png"
