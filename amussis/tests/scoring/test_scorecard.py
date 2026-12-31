"""Tests for amussis.scorecard — helpers plus badge-write symlink pins."""

from __future__ import annotations

import math
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.output.scorecard as scorecard_mod
from amussis.base.config import ConfigView
from amussis.app.output.scorecard import (
    SCALE,
    _scorecard_ignore_warning,
    collapse_elegance_dimensions,
    generate_scorecard,
    get_badge_config,
    limit_scorecard_dimensions,
    prepare_scorecard_dimensions,
    resolve_scorecard_lang,
    load_font,
    score_color,
)
from amussis.app.output.scorecard_parts import draw as draw_parts_mod
from amussis.app.output.scorecard_parts.meta import (
    resolve_package_version,
    resolve_project_name,
)
from amussis.app.output.scorecard_parts.theme import SURFACE_BORDER, scale
from amussis.base.discovery.paths import get_project_root
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import BoundedCompletedProcess


class TestScoreColor:
    def test_high_score_returns_brand_teal(self):
        assert score_color(95) == (14, 122, 102)

    def test_score_exactly_90_returns_brand_teal(self):
        assert score_color(90) == (14, 122, 102)

    def test_mid_score_returns_brand_amber(self):
        assert score_color(80) == (176, 109, 12)

    def test_score_exactly_70_returns_brand_amber(self):
        assert score_color(70) == (176, 109, 12)

    def test_low_score_returns_brand_rust(self):
        assert score_color(50) == (180, 72, 46)

    def test_zero_score_returns_brand_rust(self):
        assert score_color(0) == (180, 72, 46)

    def test_score_100_returns_brand_teal(self):
        assert score_color(100) == (14, 122, 102)

    def test_unmeasured_score_returns_code_grey_marker(self):
        assert score_color(None) == (122, 133, 126)

    def test_unreadable_score_returns_code_grey_marker(self):
        assert score_color(float("nan")) == (122, 133, 126)

    def test_muted_compatibility_does_not_invent_off_palette_colors(self):
        assert score_color(95, muted=True) == (14, 122, 102)
        assert score_color(80, muted=True) == (176, 109, 12)
        assert score_color(50, muted=True) == (180, 72, 46)

    def test_boundary_at_69_is_brand_rust(self):
        assert score_color(69.9) == (180, 72, 46)

    def test_boundary_at_89_is_brand_amber(self):
        assert score_color(89.9) == (176, 109, 12)


class TestScaleHelper:
    def test_integer_scaling(self):
        assert scale(10) == 10 * SCALE

    def test_zero(self):
        assert scale(0) == 0

    def test_float_truncated_to_int(self):
        result = scale(5.9)
        assert result == 11
        assert type(result) is int

    def test_scale_factor_is_2(self):
        """Verify the module-level SCALE constant is 2 for retina."""
        assert SCALE == 2


class TestFontLoading:
    """The loader must return fonts scaled to the requested size.

    Regression pins: on hosts whose font layout is not the Debian
    ``truetype/`` tree, every candidate used to miss and Pillow's fixed-size
    default font collapsed the whole type hierarchy into one size.
    """

    def test_larger_requested_size_yields_larger_font(self):
        pytest.importorskip("PIL.ImageFont")
        small = load_font(10)
        large = load_font(44, bold=True)
        small_height = sum(small.getmetrics()[:2])
        large_height = sum(large.getmetrics()[:2])
        assert large_height > small_height * 2

    def test_basename_index_finds_fonts_outside_debian_layout(self, tmp_path, monkeypatch):
        """A Fedora-style vendor directory must resolve by basename."""
        pytest.importorskip("PIL.ImageFont")
        import amussis.app.output.scorecard_parts.theme as theme_mod

        # locate any real scalable font the host can already resolve, using
        # the production candidate list (covers Linux distros, macOS, Windows)
        source = None
        for candidate in theme_mod._font_candidates(serif=False, bold=False, mono=False):
            resolved = theme_mod._resolve_font_path(candidate)
            if resolved is not None:
                source = resolved
                break
        if source is None:
            pytest.skip("no scalable sans font resolvable on this host")

        vendor_dir = tmp_path / "liberation-sans-fonts"
        vendor_dir.mkdir()
        staged = vendor_dir / "LiberationSans-Regular.ttf"
        staged.write_bytes(Path(source).read_bytes())

        monkeypatch.setattr(theme_mod, "_FONT_SEARCH_DIRS", (str(tmp_path),))
        monkeypatch.setattr(theme_mod, "_FONT_BASENAME_INDEX", None)
        # The candidate path must not exist on any host: only then does
        # resolution fall through to the basename index — the behavior under
        # test. Ubuntu ships the real Liberation tree, so the production
        # candidate would resolve as a file before the index is consulted.
        resolved = theme_mod._resolve_font_path(
            "/nonexistent-truetype-layout/LiberationSans-Regular.ttf"
        )
        assert resolved == str(staged)

    def test_missing_font_returns_sized_default_not_fixed_bitmap(self):
        """The last-resort default must still honor the requested size."""
        image_font_mod = pytest.importorskip("PIL.ImageFont")
        font = load_font(20)
        assert sum(font.getmetrics()[:2]) >= 20


class TestIgnoreWarning:
    def test_none_when_no_ignored_issues(self):
        assert _scorecard_ignore_warning({"ignore_integrity": {"ignored": 0, "suppressed_pct": 80.0}}) is None

    def test_warning_when_suppression_medium(self):
        msg = _scorecard_ignore_warning({"ignore_integrity": {"ignored": 10, "suppressed_pct": 35.0}})
        assert msg is not None
        assert "35%" in msg

    def test_warning_when_suppression_high(self):
        msg = _scorecard_ignore_warning({"ignore_integrity": {"ignored": 10, "suppressed_pct": 60.0}})
        assert msg is not None
        assert "high" in msg.lower()


class TestGetBadgeConfig:
    def test_default_returns_scorecard_png(self):
        args = SimpleNamespace()
        path, disabled = get_badge_config(args)
        assert disabled is False
        assert path is not None
        assert path.name == "scorecard.png"

    def test_no_badge_flag_disables(self):
        args = SimpleNamespace(no_badge=True)
        path, disabled = get_badge_config(args)
        assert disabled is True
        assert path is None

    def test_custom_badge_path(self):
        args = SimpleNamespace(no_badge=False, badge_path="/tmp/custom_badge.png")
        path, disabled = get_badge_config(args)
        assert disabled is False
        assert path == Path("/tmp/custom_badge.png")

    def test_relative_badge_path_resolved_from_project_root(self):
        args = SimpleNamespace(no_badge=False, badge_path="badges/score.png")
        path, disabled = get_badge_config(args)
        assert disabled is False
        assert path.is_absolute()
        assert path.name == "score.png"

    def test_env_var_disables(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_NO_BADGE", "true")
        args = SimpleNamespace()
        path, disabled = get_badge_config(args)
        assert disabled is True
        assert path is None

    def test_env_var_disable_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_NO_BADGE", "TRUE")
        args = SimpleNamespace()
        _, disabled = get_badge_config(args)
        assert disabled is True

    def test_env_var_disable_with_1(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_NO_BADGE", "1")
        args = SimpleNamespace()
        _, disabled = get_badge_config(args)
        assert disabled is True

    def test_env_var_disable_with_yes(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_NO_BADGE", "yes")
        args = SimpleNamespace()
        _, disabled = get_badge_config(args)
        assert disabled is True

    def test_env_var_badge_path(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_BADGE_PATH", "/custom/env/badge.png")
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace()
        path, disabled = get_badge_config(args)
        assert disabled is False
        assert path == Path("/custom/env/badge.png")

    def test_cli_badge_path_overrides_env(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_BADGE_PATH", "/env/path.png")
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace(no_badge=False, badge_path="/cli/path.png")
        path, disabled = get_badge_config(args)
        assert path == Path("/cli/path.png")

    def test_no_badge_flag_takes_precedence_over_env_path(self, monkeypatch):
        monkeypatch.setenv("AMUSSIS_BADGE_PATH", "/some/path.png")
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace(no_badge=True)
        path, disabled = get_badge_config(args)
        assert disabled is True
        assert path is None

    def test_unset_env_var_does_not_disable(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        monkeypatch.delenv("AMUSSIS_BADGE_PATH", raising=False)
        args = SimpleNamespace()
        path, disabled = get_badge_config(args)
        assert disabled is False
        assert path is not None

    def test_config_generate_scorecard_false_disables(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace()
        config = ConfigView.from_mapping({"generate_scorecard": False})
        path, disabled = get_badge_config(args, config)
        assert disabled is True
        assert path is None

    def test_config_badge_path_used(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        monkeypatch.delenv("AMUSSIS_BADGE_PATH", raising=False)
        args = SimpleNamespace()
        config = ConfigView.from_mapping({"badge_path": "badges/custom.png"})
        path, disabled = get_badge_config(args, config)
        assert disabled is False
        assert path.name == "custom.png"

    def test_cli_badge_path_overrides_config(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace(no_badge=False, badge_path="/cli/path.png")
        config = ConfigView.from_mapping({"badge_path": "config/path.png"})
        path, disabled = get_badge_config(args, config)
        assert path == Path("/cli/path.png")

    def test_malformed_configured_badge_path_raises_type_error(self, monkeypatch):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        monkeypatch.delenv("AMUSSIS_BADGE_PATH", raising=False)
        args = SimpleNamespace()
        config = ConfigView.from_mapping({"badge_path": 5})
        with pytest.raises(TypeError):
            get_badge_config(args, config)

    @pytest.mark.parametrize("generate_scorecard", [None, 0])
    def test_legacy_falsy_configured_generate_scorecard_disables(
        self, monkeypatch, generate_scorecard
    ):
        monkeypatch.delenv("AMUSSIS_NO_BADGE", raising=False)
        args = SimpleNamespace()
        config = ConfigView.from_mapping({"generate_scorecard": generate_scorecard})
        assert get_badge_config(args, config) == (None, True)


class TestGetProjectName:
    """Project metadata resolves gh/git through safe tool resolution.

    ``resolve_tool_path`` is the sanctioned lookup: a repository-planted
    binary must not win over PATH, and an unresolvable tool must skip the
    metadata source without running anything.
    """

    def _patch_resolution(self, monkeypatch, *, gh=None, git=None):
        import amussis.app.output.scorecard_parts.meta as meta

        monkeypatch.setattr(
            meta,
            "resolve_tool_path",
            lambda tool, _root, **_kw: {"gh": gh, "git": git}.get(tool),
        )
        return meta

    def test_gh_cli_success(self, monkeypatch):
        meta = self._patch_resolution(monkeypatch, gh="/usr/bin/gh")
        monkeypatch.setattr(
            meta,
            "run_bounded",
            lambda cmd, **kw: BoundedCompletedProcess(cmd, 0, "owner/repo\n", "")
            if cmd[0] == "/usr/bin/gh"
            else (_ for _ in ()).throw(FileNotFoundError),
        )
        assert resolve_project_name(get_project_root()) == "owner/repo"

    def test_falls_back_to_git_remote_ssh(self, monkeypatch):
        meta = self._patch_resolution(monkeypatch, git="/usr/bin/git")

        def mock_run_bounded(cmd, **kw):
            if cmd[0] == "/usr/bin/git":
                assert "core.fsmonitor=false" in cmd
                assert not any(arg.startswith("--attr-source=") for arg in cmd)
                assert cmd[-3:] == ["config", "--get", "remote.origin.url"]
                return BoundedCompletedProcess(
                    cmd, 0, "git@github.com:myuser/myrepo.git\n", ""
                )
            raise FileNotFoundError

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == "myuser/myrepo"

    def test_falls_back_to_git_remote_https(self, monkeypatch):
        meta = self._patch_resolution(monkeypatch, git="/usr/bin/git")

        def mock_run_bounded(cmd, **kw):
            if cmd[0] == "/usr/bin/git":
                return BoundedCompletedProcess(
                    cmd, 0, "https://github.com/owner/repo.git\n", ""
                )
            raise FileNotFoundError

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == "owner/repo"

    def test_unresolvable_tools_skip_subprocesses_and_use_folder_name(
        self, monkeypatch
    ):
        meta = self._patch_resolution(monkeypatch)

        def fail_if_called(cmd, **kw):
            raise AssertionError("unresolvable tools must not run subprocesses")

        monkeypatch.setattr(meta, "run_bounded", fail_if_called)
        result = resolve_project_name(get_project_root())
        assert isinstance(result, str)
        assert result == get_project_root().name

    def test_https_with_token_stripped(self, monkeypatch):
        meta = self._patch_resolution(monkeypatch, git="/usr/bin/git")

        def mock_run_bounded(cmd, **kw):
            if cmd[0] == "/usr/bin/git":
                return BoundedCompletedProcess(
                    cmd, 0, "https://TOKEN@github.com/owner/repo.git\n", ""
                )
            raise FileNotFoundError

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == "owner/repo"

    def test_truncated_gh_output_falls_back_to_git_remote(self, monkeypatch):
        """Capped gh output must not become a fabricated project name."""
        meta = self._patch_resolution(
            monkeypatch, gh="/usr/bin/gh", git="/usr/bin/git"
        )

        def mock_run_bounded(cmd, **kw):
            if "repo" in cmd:
                return BoundedCompletedProcess(
                    cmd, 0, "owner/repo\n", "", output_truncated=True
                )
            return BoundedCompletedProcess(
                cmd, 0, "git@github.com:myuser/myrepo.git\n", ""
            )

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == "myuser/myrepo"

    def test_truncated_git_remote_uses_folder_name(self, monkeypatch):
        """Capped remote output must not become a fabricated project name."""
        meta = self._patch_resolution(monkeypatch, git="/usr/bin/git")
        monkeypatch.setattr(
            meta,
            "run_bounded",
            lambda cmd, **kw: BoundedCompletedProcess(
                cmd, 0, "git@github.com:myuser/myrepo.git\n", "",
                output_truncated=True,
            ),
        )
        assert resolve_project_name(get_project_root()) == get_project_root().name

    def test_gh_unsafe_shim_falls_back_to_git_remote(self, monkeypatch):
        meta = self._patch_resolution(
            monkeypatch, gh="/usr/bin/gh", git="/usr/bin/git"
        )

        def mock_run_bounded(cmd, **kw):
            if cmd[0] == "/usr/bin/gh":
                raise UnsafeToolInvocationError(
                    "batch shim invocation refused: argv[1] contains '&'"
                )
            return BoundedCompletedProcess(
                cmd, 0, "git@github.com:myuser/myrepo.git\n", ""
            )

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == "myuser/myrepo"

    def test_git_unsafe_shim_uses_folder_name(self, monkeypatch):
        meta = self._patch_resolution(monkeypatch, git="/usr/bin/git")

        def mock_run_bounded(cmd, **kw):
            raise UnsafeToolInvocationError(
                "batch shim invocation refused: argv[1] contains '&'"
            )

        monkeypatch.setattr(meta, "run_bounded", mock_run_bounded)
        assert resolve_project_name(get_project_root()) == get_project_root().name

class TestGetPackageVersion:
    def test_uses_installed_package_metadata(self):
        from importlib.metadata import PackageNotFoundError

        result = resolve_package_version(
            get_project_root(),
            version_getter=lambda name: "0.6.0",
            package_not_found_error=PackageNotFoundError,
        )
        assert result == "0.6.0"

    def test_falls_back_to_pyproject_version(self, tmp_path):
        from importlib.metadata import PackageNotFoundError

        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "amussis"\nversion = "0.6.0"\n',
            encoding="utf-8",
        )
        result = resolve_package_version(
            tmp_path,
            version_getter=lambda name: (_ for _ in ()).throw(PackageNotFoundError),
            package_not_found_error=PackageNotFoundError,
        )
        assert result == "0.6.0"

    def test_returns_unknown_when_unavailable(self, tmp_path):
        from importlib.metadata import PackageNotFoundError

        result = resolve_package_version(
            tmp_path,
            version_getter=lambda name: (_ for _ in ()).throw(PackageNotFoundError),
            package_not_found_error=PackageNotFoundError,
        )
        assert result == "unknown"


def _mk_dim(
    score: float,
    *,
    strict: float | None = None,
    checks: int = 10,
    failing: int = 0,
    subjective: bool = True,
) -> dict:
    detectors = (
        {"subjective_assessment": {"failing": failing}}
        if subjective
        else {"structural": {}}
    )
    return {
        "score": score,
        "strict": score if strict is None else strict,
        "checks": checks,
        "failing": failing,
        "tier": 4 if subjective else 3,
        "detectors": detectors,
    }

def _install_draw_recorder(monkeypatch):
    """Install a delegating ImageDraw recorder that still renders the real PNG."""
    pytest.importorskip("PIL.Image")
    image_draw_mod = pytest.importorskip("PIL.ImageDraw")
    real_draw = image_draw_mod.Draw
    recorders = []

    class RecordingDraw:
        def __init__(self, image):
            self.image_size = image.size
            self._delegate = real_draw(image)
            self.text_calls = []
            self.rounded_rectangles = []
            self.rectangles = []
            self.lines = []

        def __getattr__(self, name):
            return getattr(self._delegate, name)

        def text(self, xy, text, *args, **kwargs):
            fill = kwargs.get("fill", args[0] if len(args) > 0 else None)
            font = kwargs.get("font", args[1] if len(args) > 1 else None)
            self.text_calls.append(
                {"xy": tuple(xy), "text": text, "fill": fill, "font": font}
            )
            return self._delegate.text(xy, text, *args, **kwargs)

        def rounded_rectangle(self, box, *args, **kwargs):
            self.rounded_rectangles.append(
                {"box": tuple(box), "fill": kwargs.get("fill"), "outline": kwargs.get("outline")}
            )
            return self._delegate.rounded_rectangle(box, *args, **kwargs)

        def rectangle(self, box, *args, **kwargs):
            self.rectangles.append(
                {"box": tuple(box), "fill": kwargs.get("fill"), "outline": kwargs.get("outline")}
            )
            return self._delegate.rectangle(box, *args, **kwargs)

        def line(self, xy, *args, **kwargs):
            self.lines.append({"xy": tuple(xy), "fill": kwargs.get("fill")})
            return self._delegate.line(xy, *args, **kwargs)

    def factory(image):
        recorder = RecordingDraw(image)
        recorders.append(recorder)
        return recorder

    monkeypatch.setattr(image_draw_mod, "Draw", factory)
    return recorders


def _final_recorder(recorders):
    return max(recorders, key=lambda recorder: recorder.image_size[0] * recorder.image_size[1])


def _stub_scorecard_metadata(monkeypatch, project_name="owner/demo"):
    monkeypatch.setattr(
        scorecard_mod, "resolve_project_name", lambda _root: project_name
    )
    monkeypatch.setattr(
        scorecard_mod,
        "resolve_package_version",
        lambda *_args, **_kwargs: "1.2.3",
    )

class _LegacyLatin1Font:
    """Pillow 9 default-font protocol: Latin-1, no modern metric methods.

    Simulates hosts that run a Pillow older than the ``scorecard`` extra's
    Pillow>=13 floor, where the production bitmap fallback stays active.
    """

    def __init__(self, delegate):
        self._delegate = delegate
        self.measured_texts: list[str] = []
        self.drawn_texts: list[str] = []

    @staticmethod
    def _require_latin1(text):
        if isinstance(text, str):
            text.encode("latin-1")
        return text

    def getsize(self, text, *args, **kwargs):
        del args, kwargs
        text = self._require_latin1(text)
        self.measured_texts.append(text)
        if hasattr(self._delegate, "getsize"):
            return self._delegate.getsize(text)
        if hasattr(self._delegate, "getlength") and hasattr(
            self._delegate, "getmetrics"
        ):
            ascent, descent = self._delegate.getmetrics()
            return (
                max(0, int(math.ceil(self._delegate.getlength(text)))),
                max(1, int(math.ceil(ascent + descent))),
            )
        left, top, right, bottom = self._delegate.getbbox(text)
        return (
            max(0, int(math.ceil(right - left))),
            max(1, int(math.ceil(bottom - top))),
        )

    def getmask(self, text, mode="", *args, **kwargs):
        text = self._require_latin1(text)
        self.drawn_texts.append(text)
        return self._delegate.getmask(text, mode, *args, **kwargs)


def _install_legacy_latin1_default_font(monkeypatch):
    """Simulate Pillow 9's default font and ImageDraw protocol on modern Pillow."""
    image_font_mod = pytest.importorskip("PIL.ImageFont")
    image_draw_mod = pytest.importorskip("PIL.ImageDraw")
    import amussis.app.output.scorecard_parts.theme as theme_mod

    delegate = image_font_mod.load_default()
    legacy_font = _LegacyLatin1Font(delegate)
    real_textlength = image_draw_mod.ImageDraw.textlength
    real_textbbox = image_draw_mod.ImageDraw.textbbox

    def pillow9_textbbox(self, xy, text, font=None, *args, **kwargs):
        if font is not None and not isinstance(font, image_font_mod.FreeTypeFont):
            raise ValueError("Only supported for TrueType fonts")
        return real_textbbox(self, xy, text, font=font, *args, **kwargs)

    def pillow9_textlength(self, text, font=None, *args, **kwargs):
        if font is not None and not hasattr(font, "getlength"):
            getsize = getattr(font, "getsize", None)
            if getsize is not None:
                return float(getsize(text)[0])
        return real_textlength(self, text, font, *args, **kwargs)

    monkeypatch.setattr(theme_mod, "_font_candidates", lambda **_kwargs: [])
    monkeypatch.setattr(image_font_mod, "load_default", lambda: legacy_font)
    monkeypatch.setattr(image_draw_mod.ImageDraw, "textbbox", pillow9_textbbox)
    monkeypatch.setattr(image_draw_mod.ImageDraw, "textlength", pillow9_textlength)
    return legacy_font


def _measured_state(
    dimensions: dict | None = None,
    *,
    overall: float = 91.4,
    strict: float = 84.2,
    verified: float = 68.8,
) -> dict:
    return {
        "last_scan": "scan-metadata-present",
        "overall_score": overall,
        "objective_score": 89.0,
        "strict_score": strict,
        "verified_strict_score": verified,
        "dimension_scores": dimensions
        if dimensions is not None
        else {"File health": _mk_dim(91.0, strict=88.0, subjective=False)},
    }


def _legacy_font_dimensions() -> dict:
    long_dimension = (
        "Operational ownership for resilient service ownership across "
        "bounded contexts and operational review responsibility "
        "with sustained operational ownership review evidence "
    ) * 3
    missing = _mk_dim(0.0, strict=0.0, subjective=False)
    del missing["score"]
    del missing["strict"]
    return {
        long_dimension: _mk_dim(82.0, strict=74.0, subjective=False),
        "File health": _mk_dim(91.0, strict=88.0, subjective=False),
        "Code quality": _mk_dim(86.0, strict=80.0, subjective=False),
        "Duplication": _mk_dim(77.0, strict=70.0, subjective=False),
        "Security": _mk_dim(94.0, strict=90.0, subjective=False),
        "Test health": _mk_dim(68.0, strict=61.0, subjective=False),
        "Unmeasured dimension": missing,
    }


def _render_with_recorder(
    state: dict,
    tmp_path,
    monkeypatch,
    *,
    project_name="owner/demo",
    filename="scorecard.png",
):
    pytest.importorskip("PIL.Image")
    recorders = _install_draw_recorder(monkeypatch)
    _stub_scorecard_metadata(monkeypatch, project_name)
    monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    output = tmp_path / filename
    generate_scorecard(state, output)
    assert output.read_bytes()[:8] == bytes.fromhex("89504e470d0a1a0a")
    return output, _final_recorder(recorders)


def _texts(recorder) -> list[str]:
    return [call["text"] for call in recorder.text_calls]


def _assert_text_within_image(recorder, image_size) -> None:
    width, height = image_size
    for call in recorder.text_calls:
        x, y = call["xy"]
        text = call["text"]
        font = call["font"]
        measured = recorder._delegate.textlength(text, font=font)
        try:
            bbox = recorder._delegate.textbbox((x, y), text, font=font)
        except ValueError as exc:
            if str(exc) != "Only supported for TrueType fonts":
                raise
            if hasattr(font, "getbbox"):
                left, top, right, bottom = font.getbbox(text)
            else:
                text_width, text_height = font.getsize(text)
                left, top, right, bottom = 0, 0, text_width, text_height
            bbox = (left + x, top + y, right + x, bottom + y)
        assert x >= 0, call
        assert y >= 0, call
        assert x + measured <= width + 1, (call, measured, image_size)
        assert bbox[3] <= height + 1, (call, bbox, image_size)


def _measured_long_project() -> str:
    """Build a path whose measured width is deterministically between 1x and 2x budget.

    The budget mirrors ``_layout_header``: report width minus both margins,
    the mark block, the stacked wordmark/title lockup, and a right-side gap.
    """
    image_mod = pytest.importorskip("PIL.Image")
    draw_mod = pytest.importorskip("PIL.ImageDraw")
    measure = draw_mod.Draw(image_mod.new("RGB", (8, 8)))
    production_fonts = draw_parts_mod._fonts()
    font = production_fonts["project"]
    brand_width = measure.textlength("Amussis", font=production_fonts["brand"])
    title_width = measure.textlength(
        "Code health report", font=production_fonts["report_title"]
    )
    lockup_width = max(brand_width, title_width)
    project_width = (
        scale(780)
        - scale(28)
        - (scale(28) + scale(40) + scale(18) + lockup_width)
        - scale(24)
    )
    stem = "example/"
    suffix = "scan-context"
    segment = "measurement-"

    def width(text: str) -> float:
        return float(measure.textlength(text, font=font))

    while width(stem + suffix) < project_width * 1.35:
        stem += segment
    project = stem + suffix
    assert project_width < width(project) < project_width * 1.8
    return project

class TestScorecardRendering:
    def test_unmeasured_state_renders_na_channels_and_measurement_guidance(
        self, tmp_path, monkeypatch
    ):
        _output, recorder = _render_with_recorder({}, tmp_path, monkeypatch)

        texts = _texts(recorder)
        assert texts.count("N/A") >= 3
        assert any("No scan measurement yet" in text for text in texts)
        assert "0%" not in texts
        assert "100%" not in texts

    def test_measured_state_renders_three_named_score_channels_and_table_headings(
        self, tmp_path, monkeypatch
    ):
        dimensions = {
            "File health": _mk_dim(91.0, strict=88.0, subjective=False),
            "Code quality": _mk_dim(86.5, strict=80.0, subjective=False),
        }
        _output, recorder = _render_with_recorder(
            _measured_state(dimensions), tmp_path, monkeypatch
        )

        texts = _texts(recorder)
        for label in ("Overall", "Strict", "Verified strict"):
            assert label in texts
        for value in ("91%", "84%", "68%"):
            assert value in texts
        for label, value in (
            ("Overall", "91%"),
            ("Strict", "84%"),
            ("Verified strict", "68%"),
        ):
            label_call = next(
                call for call in recorder.text_calls if call["text"] == label
            )
            value_call = next(
                call for call in recorder.text_calls if call["text"] == value
            )
            assert value_call["xy"][0] == label_call["xy"][0]
            assert value_call["xy"][1] > label_call["xy"][1]
        hero_calls = [
            call
            for call in recorder.text_calls
            if call["text"] in ("91%", "84%", "68%")
        ]
        assert len(hero_calls) == 3
        assert len({id(call["font"]) for call in hero_calls}) == 1
        assert any(
            "verified strict is whole-report" in text for text in texts
        )
        assert "Dimension" in texts
        assert "Failing" in texts
        assert "Verified" in texts
        assert texts.count("Overall") >= 2
        assert texts.count("Strict") >= 2

    def test_matching_scores_state_their_agreement(
        self, tmp_path, monkeypatch
    ):
        differing = _measured_state(
            {"File health": _mk_dim(91.0, strict=88.0, subjective=False)}
        )
        _output, recorder = _render_with_recorder(
            differing, tmp_path, monkeypatch
        )
        assert not any(
            "agree on this scan" in text for text in _texts(recorder)
        )

        matching = _measured_state(
            {"File health": _mk_dim(67.0, strict=67.0, subjective=False)},
            overall=67.0,
            strict=67.0,
            verified=67.0,
        )
        _output, recorder = _render_with_recorder(
            matching, tmp_path, monkeypatch, filename="matching.png"
        )
        assert any(
            "agree on this scan" in text for text in _texts(recorder)
        )

    def test_unassessed_dimensions_get_a_count_note_not_table_rows(
        self, tmp_path, monkeypatch
    ):
        dimensions = {
            "File health": _mk_dim(91.0, strict=88.0, subjective=False),
            "AI generated debt": _mk_dim(
                0.0, strict=0.0, checks=0, subjective=True
            ),
        }
        _output, recorder = _render_with_recorder(
            _measured_state(dimensions), tmp_path, monkeypatch
        )

        texts = _texts(recorder)
        assert any(
            "1 subjective dimension awaits review" in text for text in texts
        )
        assert not any("AI generated debt" in text for text in texts)

    def test_all_unassessed_state_still_states_the_count(
        self, tmp_path, monkeypatch
    ):
        dimensions = {
            "AI generated debt": _mk_dim(
                0.0, strict=0.0, checks=0, subjective=True
            )
        }
        _output, recorder = _render_with_recorder(
            _measured_state(dimensions), tmp_path, monkeypatch
        )

        texts = _texts(recorder)
        assert any(
            "1 subjective dimension awaits review" in text for text in texts
        )
        assert not any("lower is better" in text for text in texts)
        assert not any("AI generated debt" in text for text in texts)

    def test_latin1_default_bitmap_font_renders_the_full_measured_report(
        self, tmp_path, monkeypatch
    ):
        legacy_font = _install_legacy_latin1_default_font(monkeypatch)
        dimensions = _legacy_font_dimensions()
        project_name = "owner/bitmap-fallback"

        output, recorder = _render_with_recorder(
            _measured_state(dimensions),
            tmp_path,
            monkeypatch,
            project_name=project_name,
            filename="legacy-bitmap.png",
        )

        image_mod = pytest.importorskip("PIL.Image")
        with image_mod.open(output) as image:
            image_size = image.size
            raw_pixels = image.convert("RGB").tobytes()
            nonpaper = sum(
                tuple(raw_pixels[index : index + 3]) != (251, 249, 244)
                for index in range(0, len(raw_pixels), 3)
            )
        assert image_size[0] == scale(780)
        assert nonpaper > 1000

        texts = _texts(recorder)
        for value in ("91%", "84%", "68%", "n/a"):
            assert value in texts
        assert any("Operational ownership" in text for text in texts)
        _assert_text_within_image(recorder, image_size)

        assert legacy_font.measured_texts
        assert legacy_font.drawn_texts
        assert any(
            "every open issue counts; the lenient default" == text
            for text in legacy_font.drawn_texts
        )
        assert any(
            "n/a marks unmeasured scores" in text
            for text in legacy_font.drawn_texts
        )
        assert any(
            "bars run 0-100" in text for text in legacy_font.drawn_texts
        )
        assert any(
            "unverified -- verified strict" in text
            for text in legacy_font.drawn_texts
        )
        assert any(text.endswith("...") for text in legacy_font.drawn_texts)
        replacement_texts = {
            text
            for text in legacy_font.drawn_texts
            if "--" in text or ">=" in text or "\\u" in text or text.endswith("...")
        }
        assert replacement_texts <= set(legacy_font.measured_texts)

    def test_latin1_default_bitmap_font_escapes_unsupported_project_codepoints(
        self, tmp_path, monkeypatch
    ):
        legacy_font = _install_legacy_latin1_default_font(monkeypatch)
        project_name = "owner/" + chr(0x96EA) + "-scan-context"

        _output, _recorder = _render_with_recorder(
            _measured_state(),
            tmp_path,
            monkeypatch,
            project_name=project_name,
            filename="legacy-unicode-project.png",
        )

        escaped_project = "owner/\\u96ea-scan-context"
        assert escaped_project in legacy_font.measured_texts
        assert escaped_project in legacy_font.drawn_texts

    def test_ignore_suppression_warning_is_visible_in_the_report(
        self, tmp_path, monkeypatch
    ):
        state = _measured_state()
        state["ignore_integrity"] = {"ignored": 12, "suppressed_pct": 35.0}
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        assert "Ignore suppression is 35% (moderate) across 12 issues." in _texts(
            recorder
        )

    def test_report_header_contains_the_official_scan_lens_geometry(
        self, tmp_path, monkeypatch
    ):
        output, _recorder = _render_with_recorder(
            _measured_state(), tmp_path, monkeypatch
        )
        image_mod = pytest.importorskip("PIL.Image")

        with image_mod.open(output) as image:
            region = image.convert("RGB").crop((40, 30, 160, 180))

        raw_pixels = region.tobytes()
        pixels = [
            tuple(raw_pixels[index : index + 3])
            for index in range(0, len(raw_pixels), 3)
        ]
        teal = (14, 122, 102)
        ink = (22, 35, 31)
        paper = (251, 249, 244)
        teal_count = sum(pixel == teal for pixel in pixels)
        ink_positions = [
            (index % region.width, index // region.width)
            for index, pixel in enumerate(pixels)
            if pixel == ink
        ]
        assert teal_count > 20
        assert len(ink_positions) > 100
        assert 0.15 < teal_count / len(ink_positions) < 0.60
        xs = [x for x, _y in ink_positions]
        ys = [y for _x, y in ink_positions]
        mark_width = max(xs) - min(xs) + 1
        mark_height = max(ys) - min(ys) + 1
        assert 0.80 < mark_width / mark_height < 1.20
        assert region.getpixel((3, 3)) == paper

    def test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card(
        self, tmp_path, monkeypatch
    ):
        long_project = _measured_long_project()
        long_dimension = (
            "Operational operational operational operational operational "
            "Responsibility for resilient service ownership across bounded contexts"
        )
        state = _measured_state(
            {long_dimension: _mk_dim(82.0, strict=74.0)}
        )
        output, recorder = _render_with_recorder(
            state, tmp_path, monkeypatch, project_name=long_project
        )
        image_mod = pytest.importorskip("PIL.Image")
        with image_mod.open(output) as image:
            image_size = image.size

        texts = _texts(recorder)
        assert long_project not in texts
        assert long_dimension not in texts
        assert any(
            "Responsibility" in text and len(text) < len(long_dimension)
            for text in texts
        )
        project_calls = sorted(
            (
                call
                for call in recorder.text_calls
                if call["text"] and call["text"] in long_project
            ),
            key=lambda call: (call["xy"][1], call["xy"][0]),
        )
        project_lines = [call["text"] for call in project_calls]
        assert len(project_lines) == 2
        assert "".join(project_lines) == long_project
        assert all(
            left.endswith(("-", "/", "_", ".", ":"))
            for left, _right in zip(project_lines, project_lines[1:])
        )

        right_edge = scale(780) - scale(28)
        for call in project_calls:
            measured = recorder._delegate.textlength(
                call["text"], font=call["font"]
            )
            assert right_edge - scale(4) <= call["xy"][0] + measured <= (
                right_edge + 1
            )

        _assert_text_within_image(recorder, image_size)

    def test_sparse_state_uses_one_full_width_dimension_table(
        self, tmp_path, monkeypatch
    ):
        _output, recorder = _render_with_recorder(
            _measured_state(), tmp_path, monkeypatch
        )

        full_rules = [
            line
            for line in recorder.lines
            if len(line["xy"]) == 4
            and line["xy"][1] == line["xy"][3]
            and line["xy"][2] - line["xy"][0] >= scale(600)
        ]
        assert len(full_rules) == 3
        assert all(line["fill"] == SURFACE_BORDER for line in full_rules)

    def test_dimension_cap_sparse_and_odd_states_have_content_driven_heights(
        self, tmp_path, monkeypatch
    ):
        def many_dimensions(count):
            return {
                f"Dimension {index:02d}": _mk_dim(
                    70.0 + (index % 25), strict=65.0 + (index % 25), subjective=False
                )
                for index in range(count)
            }

        sparse_output, _sparse_recorder = _render_with_recorder(
            _measured_state(many_dimensions(1)),
            tmp_path,
            monkeypatch,
            filename="sparse.png",
        )
        odd_output, odd_recorder = _render_with_recorder(
            _measured_state(many_dimensions(19)),
            tmp_path,
            monkeypatch,
            filename="odd.png",
        )
        capped_output, capped_recorder = _render_with_recorder(
            _measured_state(many_dimensions(25)),
            tmp_path,
            monkeypatch,
            filename="capped.png",
        )
        image_mod = pytest.importorskip("PIL.Image")
        with image_mod.open(sparse_output) as sparse, image_mod.open(odd_output) as odd, image_mod.open(capped_output) as capped:
            assert capped.size[0] == odd.size[0] == scale(780)
            assert capped.size[1] > sparse.size[1]
            assert odd.size[1] == capped.size[1]

        capped_dimension_rows = {
            text
            for text in _texts(capped_recorder)
            if text.startswith("Dimension ")
        }
        assert len(capped_dimension_rows) == 20
        _assert_text_within_image(odd_recorder, odd.size)

    @pytest.mark.parametrize(
        "bad_score",
        [None, float("nan"), float("inf"), [], 500.0, -1.0, True],
        ids=["null", "nan", "inf", "list", "over-100", "negative", "bool"],
    )
    def test_corrupt_dimension_scores_remain_na_in_the_table(
        self, bad_score, tmp_path, monkeypatch
    ):
        dimension = _mk_dim(0.0, strict=0.0, subjective=False)
        dimension["score"] = bad_score
        dimension["strict"] = bad_score
        state = _measured_state({"Code quality": dimension})
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        texts = _texts(recorder)
        assert texts.count("n/a") == 3
        assert "100%" not in texts

    def test_absent_dimension_scores_do_not_invent_a_perfect_score(
        self, tmp_path, monkeypatch
    ):
        dimension = _mk_dim(0.0, strict=0.0, subjective=False)
        del dimension["score"]
        del dimension["strict"]
        state = _measured_state({"Code quality": dimension})
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        texts = _texts(recorder)
        assert texts.count("n/a") == 3
        assert "100%" not in texts

    def test_numeric_string_dimension_scores_render_as_measurements(
        self, tmp_path, monkeypatch
    ):
        dimension = _mk_dim(0.0, strict=0.0, subjective=False)
        dimension["score"] = "85"
        dimension["strict"] = "72.5"
        state = _measured_state({"Code quality": dimension})
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        texts = _texts(recorder)
        assert "85.0%" in texts
        assert "72.5%" in texts

    def test_missing_dimension_strict_score_falls_back_to_overall_score(
        self, tmp_path, monkeypatch
    ):
        dimension = _mk_dim(85.0, strict=85.0, subjective=False)
        del dimension["strict"]
        state = _measured_state({"Code quality": dimension})
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        assert _texts(recorder).count("85.0%") >= 2

    def test_small_dimension_numbers_use_readable_ink_not_semantic_marker_colors(
        self, tmp_path, monkeypatch
    ):
        dimensions = {
            "Code quality": _mk_dim(80.0, strict=70.0, subjective=False),
            "AI generated debt": _mk_dim(60.0, strict=50.0, subjective=False),
            "File health": _mk_dim(95.0, strict=90.0, subjective=False),
        }
        state = _measured_state(dimensions)
        _output, recorder = _render_with_recorder(state, tmp_path, monkeypatch)

        table_value_calls = [
            call
            for call in recorder.text_calls
            if call["text"] in {"80.0%", "70.0%", "60.0%", "50.0%", "95.0%", "90.0%"}
        ]
        assert table_value_calls
        assert all(call["fill"] == (22, 35, 31) for call in table_value_calls)

    def test_sparse_dimension_row_is_centered_without_excess_blank_panel_space(
        self, tmp_path, monkeypatch
    ):
        _output, recorder = _render_with_recorder(
            _measured_state(), tmp_path, monkeypatch
        )

        footer_rule_y = max(
            line["xy"][1]
            for line in recorder.lines
            if len(line["xy"]) == 4
            and line["xy"][1] == line["xy"][3]
            and line["fill"] == SURFACE_BORDER
        )
        label_call = next(
            call for call in recorder.text_calls if call["text"] == "File health"
        )
        bbox = recorder._delegate.textbbox(
            label_call["xy"], label_call["text"], font=label_call["font"]
        )
        blank_below_row = footer_rule_y - bbox[3]
        assert scale(12) <= blank_below_row <= scale(52)


class TestScorecardDimensionDisplay:
    def test_resolve_scorecard_lang_prefers_latest_scan_history(self):
        state = {
            "scan_history": [
                {"lang": "typescript"},
                {"lang": "python"},
            ]
        }
        assert resolve_scorecard_lang(state) == "python"

    def test_collapse_elegance_dimensions_averages_components(self):
        dims = [
            ("Naming quality", _mk_dim(90, strict=90)),
            ("High elegance", _mk_dim(80, strict=70, failing=1)),
            ("Mid elegance", _mk_dim(60, strict=50, failing=2)),
            ("Low elegance", _mk_dim(100, strict=90, failing=0)),
        ]
        collapsed = collapse_elegance_dimensions(dims, lang_key="python")
        names = [name for name, _ in collapsed]
        assert "High elegance" not in names
        assert "Mid elegance" not in names
        assert "Low elegance" not in names
        assert "Elegance" in names
        combined = dict(collapsed)["Elegance"]
        assert combined["score"] == 80.0
        assert combined["strict"] == 70.0
        assert combined["failing"] == 3

    def test_collapse_elegance_weights_components_like_the_scoring_pool(self):
        """The aggregate row must match the weighted pool math, not a plain mean.

        High/Mid carry weight 22 each and Low carries 12 in the configured
        pool, so the collapsed row of 80/60/100 is 76.4 — not the unweighted
        80.0 that rows without dimension keys (custom dimensions) produce.
        """
        def keyed(score, strict, key, failing=0):
            dim = _mk_dim(score, strict=strict, failing=failing)
            dim["detectors"]["subjective_assessment"]["dimension_key"] = key
            return dim

        dims = [
            ("High elegance", keyed(80, 70, "high_level_elegance", failing=1)),
            ("Mid elegance", keyed(60, 50, "mid_level_elegance", failing=2)),
            ("Low elegance", keyed(100, 90, "low_level_elegance", failing=0)),
        ]
        collapsed = dict(collapse_elegance_dimensions(dims, lang_key="python"))
        combined = collapsed["Elegance"]
        # (80*22 + 60*22 + 100*12) / 56 = 76.43; strict (70*22+50*22+90*12)/56 = 66.43
        assert combined["score"] == 76.4
        assert combined["strict"] == 66.4

    def test_collapse_elegance_excludes_placeholders_like_the_pool(self):
        """Placeholder rows carry configured_weight 0.0 — the pool zeroes them,
        so the display row must not let an unreviewed 0 drag the aggregate.

        High 80 + Mid 60 assessed (w22 each) with a placeholder Low 0 must
        display the pool-consistent 70.0, not 55.0.
        """
        def keyed(score, strict, key, weight):
            dim = _mk_dim(score, strict=strict)
            dim["detectors"]["subjective_assessment"]["dimension_key"] = key
            dim["detectors"]["subjective_assessment"]["configured_weight"] = weight
            return dim

        dims = [
            ("High elegance", keyed(80, 80, "high_level_elegance", 22.0)),
            ("Mid elegance", keyed(60, 60, "mid_level_elegance", 22.0)),
            ("Low elegance", keyed(0, 0, "low_level_elegance", 0.0)),
        ]
        collapsed = dict(collapse_elegance_dimensions(dims, lang_key="python"))
        combined = collapsed["Elegance"]
        # pool math: (80*22 + 60*22 + 0*0) / 44 = 70.0 — placeholder excluded
        assert combined["score"] == 70.0
        assert combined["strict"] == 70.0

    def test_collapse_elegance_names_components_and_suffix_reports_them(self, capsys):
        """The rendered aggregate row must say it stands for three components.

        A collapsed "Elegance 80.0" beside three per-row elegance dimensions is
        an unexplained average. Pinned through
        ``show_scorecard_subjective_measures`` — the previous version fed the
        collapse helper's ``detectors`` payload straight to the suffix, so it
        stayed green while the real projection dropped that payload.
        """
        from amussis.app.output.dimensions import (
            show_scorecard_subjective_measures,
        )

        state = {
            "dimension_scores": {
                "High elegance": _mk_dim(80, strict=70, failing=1),
                "Mid elegance": _mk_dim(60, strict=50, failing=2),
                "Low elegance": _mk_dim(100, strict=90, failing=0),
            }
        }
        show_scorecard_subjective_measures(state)
        elegance_line = next(
            line for line in capsys.readouterr().out.splitlines() if "Elegance" in line
        )
        assert "[3 components]" in elegance_line

        low = _mk_dim(0, strict=0, failing=0, checks=0)
        low["detectors"]["subjective_assessment"]["placeholder"] = True
        state = {
            "dimension_scores": {
                "High elegance": _mk_dim(80, strict=70, failing=1),
                "Mid elegance": _mk_dim(60, strict=50, failing=2),
                "Low elegance": low,
            }
        }
        show_scorecard_subjective_measures(state)
        elegance_line = next(
            line
            for line in capsys.readouterr().out.splitlines()
            if "Elegance" in line
        )
        assert "[3 components] [unassessed]" in elegance_line

        state = {"dimension_scores": {"Naming quality": _mk_dim(80)}}
        show_scorecard_subjective_measures(state)
        naming_line = next(
            line
            for line in capsys.readouterr().out.splitlines()
            if "Naming quality" in line
        )
        assert "components" not in naming_line

    def test_limit_scorecard_dimensions_python_drops_highest_score_extra(self):
        """When budget forces truncation, extras are sorted ascending by score
        so the lowest-score (worst) dimensions are shown first."""
        active_dims = [
            ("File health", _mk_dim(99, subjective=False)),
            ("Code quality", _mk_dim(95, subjective=False)),
            ("Duplication", _mk_dim(98, subjective=False)),
            ("Security", _mk_dim(97, subjective=False)),
            ("Test health", _mk_dim(96, subjective=False)),
            ("Naming quality", _mk_dim(80)),
            ("Error consistency", _mk_dim(81)),
            ("Abstraction fit", _mk_dim(82)),
            ("Logic clarity", _mk_dim(83)),
            ("AI generated debt", _mk_dim(84)),
            ("Type safety", _mk_dim(85)),
            ("Contracts", _mk_dim(86)),
            ("Elegance", _mk_dim(87)),
        ]
        limited = limit_scorecard_dimensions(
            active_dims, lang_key="python", max_rows=12
        )
        names = {name for name, _ in limited}
        assert len(limited) == 12
        assert "Contracts" not in names
        assert "Type safety" in names

    def test_limit_scorecard_dimensions_typescript_keeps_type_safety_not_contracts(
        self,
    ):
        active_dims = [
            ("File health", _mk_dim(99, subjective=False)),
            ("Code quality", _mk_dim(95, subjective=False)),
            ("Duplication", _mk_dim(98, subjective=False)),
            ("Security", _mk_dim(97, subjective=False)),
            ("Test health", _mk_dim(96, subjective=False)),
            ("Naming quality", _mk_dim(80)),
            ("Error consistency", _mk_dim(81)),
            ("Abstraction fit", _mk_dim(82)),
            ("Logic clarity", _mk_dim(83)),
            ("AI generated debt", _mk_dim(84)),
            ("Type safety", _mk_dim(85)),
            ("Contracts", _mk_dim(86)),
            ("Elegance", _mk_dim(87)),
        ]
        limited = limit_scorecard_dimensions(
            active_dims, lang_key="typescript", max_rows=12
        )
        names = {name for name, _ in limited}
        assert len(limited) == 12
        assert "Type safety" in names
        assert "Contracts" not in names

    def test_limit_scorecard_dimensions_reads_the_policy_table(self, monkeypatch):
        """The language order comes from ``_SCORECARD_DIMENSIONS_BY_LANG``.

        Mutating the table must change the subjective pick order; a second
        hardcoded copy would silently keep the stale order and fail here.
        """
        import amussis.engine.scorecard.policy as scorecard_policy_mod

        monkeypatch.setitem(
            scorecard_policy_mod._SCORECARD_DIMENSIONS_BY_LANG,
            "python",
            (
                "File health",
                "Code quality",
                "Duplication",
                "Test health",
                "Security",
                "Custom B",
                "Custom A",
            ),
        )
        active_dims = [
            ("File health", _mk_dim(99, subjective=False)),
            ("Custom A", _mk_dim(90)),
            ("Custom B", _mk_dim(10)),
            ("Custom C", _mk_dim(50)),
        ]
        limited = limit_scorecard_dimensions(
            active_dims, lang_key="python", max_rows=3
        )
        assert [name for name, _ in limited] == [
            "File health",
            "Custom B",
            "Custom A",
        ]

    def test_prepare_scorecard_dimensions_collapses_elegance(self):
        state = {
            "scan_history": [{"lang": "typescript"}],
            "dimension_scores": {
                "File health": _mk_dim(99, subjective=False),
                "Code quality": _mk_dim(95, subjective=False),
                "Duplication": _mk_dim(98, subjective=False),
                "Security": _mk_dim(97, subjective=False),
                "Test health": _mk_dim(96, subjective=False),
                "Naming quality": _mk_dim(80),
                "Error consistency": _mk_dim(81),
                "Abstraction fit": _mk_dim(82),
                "Logic clarity": _mk_dim(83),
                "AI generated debt": _mk_dim(84),
                "Type safety": _mk_dim(85),
                "Contracts": _mk_dim(86),
                "High elegance": _mk_dim(87),
                "Mid elegance": _mk_dim(88),
                "Low elegance": _mk_dim(89),
            },
        }

        rows = prepare_scorecard_dimensions(state)
        names = [name for name, _ in rows]
        assert len(rows) == 13
        assert "Elegance" in names
        assert "High elegance" not in names
        assert "Mid elegance" not in names
        assert "Low elegance" not in names

    def test_prepare_scorecard_dimensions_omits_missing_dimensions(self):
        """Dynamic scorecard only shows dimensions with real data — missing
        dimensions are not fabricated as 0-score placeholders."""
        state = {
            "scan_history": [{"lang": "typescript"}],
            "dimension_scores": {
                "File health": _mk_dim(99, subjective=False),
                "Code quality": _mk_dim(95, subjective=False),
                "Duplication": _mk_dim(98, subjective=False),
                "Security": _mk_dim(97, subjective=False),
                "Test health": _mk_dim(96, subjective=False),
                "Naming quality": _mk_dim(80),
                "Error consistency": _mk_dim(81),
                "Abstraction fit": _mk_dim(82),
                "Logic clarity": _mk_dim(83),
                "AI generated debt": _mk_dim(84),
            },
        }

        rows = prepare_scorecard_dimensions(state)
        values = dict(rows)
        assert len(rows) == 10
        assert "Type safety" not in values
        assert "Elegance" not in values


class TestBadgeSymlinkRefusal:
    """The badge writer never follows a repository symlink.

    The default badge lands at ``<root>/scorecard.png``; a shipped link there
    used to redirect the PNG bytes onto whatever it reached. The writer now
    refuses loudly (warning + OSError naming the link) and writes nothing.
    """

    def test_final_symlink_is_refused_and_canary_survives(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
        monkeypatch.chdir(tmp_path)
        canary = tmp_path / "victim.txt"
        canary.write_text("ORIGINAL-CONTENT")
        link = tmp_path / "scorecard.png"
        link.symlink_to(canary)

        with caplog.at_level(logging.WARNING, logger="amussis.app.output.scorecard"):
            with pytest.raises(OSError, match="symlink"):
                generate_scorecard({}, link)

        assert canary.read_text() == "ORIGINAL-CONTENT"
        assert link.is_symlink(), "the refusal must not consume the shipped link"
        assert "scorecard.png" in caplog.text

    def test_symlinked_parent_directory_is_refused(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
        monkeypatch.chdir(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (tmp_path / "badges").symlink_to(outside)

        with caplog.at_level(logging.WARNING, logger="amussis.app.output.scorecard"):
            with pytest.raises(OSError, match="badges"):
                generate_scorecard({}, tmp_path / "badges" / "score.png")

        assert list(outside.iterdir()) == []
        assert "badges" in caplog.text

    def test_normal_write_is_a_deterministic_png(self, tmp_path, monkeypatch):
        pytest.importorskip("PIL.Image")
        monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
        monkeypatch.chdir(tmp_path)

        first = generate_scorecard({}, tmp_path / "scorecard.png")
        second = generate_scorecard({}, tmp_path / "scorecard-copy.png")

        assert first.read_bytes()[:8] == bytes.fromhex("89504e470d0a1a0a")
        assert first.read_bytes() == second.read_bytes()
        assert list(tmp_path.glob("*.tmp")) == []
