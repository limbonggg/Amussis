"""Visual style primitives shared by scorecard rendering modules."""

from __future__ import annotations

import importlib
import logging

from amussis.base.coercions import coerce_percent
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.rounding import display_score

SCALE = 2

logger = logging.getLogger(__name__)

# Approved Amussis brand tokens.
TEAL = (14, 122, 102)  # #0E7A66 — scanned/clean health
DEEP_TEAL = (11, 95, 80)  # #0B5F50 — dark brand support
INK = (22, 35, 31)  # #16231F — primary text and mono mark
PAPER = (251, 249, 244)  # #FBF9F4 — report background
MUTED = (92, 104, 98)  # #5C6862 — secondary/unmeasured text
CODE_GREY = (122, 133, 126)  # #7A857E — unmeasured semantic markers
AMBER = (154, 106, 18)  # #9A6A12 — 70–<90 health marker
RUST = (169, 84, 60)  # #A9543C — <70 health marker

# Restrained paper-family surfaces. These are non-semantic report surfaces;
# small reading text on them stays INK or MUTED rather than amber/rust.
PANEL = (245, 241, 233)
ROW_ALT = (239, 234, 224)
SURFACE_BORDER = (216, 206, 188)


def score_color(score: object, *, muted: bool = False) -> tuple[int, int, int]:
    """Return the approved semantic health-marker colour for a score.

    The helper colours markers and large score numerals only. Small table text
    must use :data:`INK` (or :data:`MUTED` for n/a) because amber is below the
    normal-text contrast ratio on the paper-family row tint. ``muted`` remains
    in the signature for compatibility with the former strict-column use; the
    redesign deliberately does not invent off-palette lightened health hues.
    """
    del muted
    value = coerce_percent(score)
    if value is None:
        return CODE_GREY
    if value >= 90:
        return TEAL
    if value >= 70:
        return AMBER
    return RUST


def _font_candidates(*, serif: bool, bold: bool, mono: bool) -> list[str]:
    if mono:
        if bold:
            return [
                "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono[wght].ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
                "C:/Windows/Fonts/consolab.ttf",
                "C:/Windows/Fonts/courbd.ttf",
            ]
        return [
            "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono[wght].ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
            "C:/Windows/Fonts/consola.ttf",
            "C:/Windows/Fonts/cour.ttf",
        ]
    if serif and bold:
        return [
            "/System/Library/Fonts/Supplemental/Georgia Bold.ttf",
            "/System/Library/Fonts/NewYork.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
            "C:/Windows/Fonts/georgiab.ttf",
            "C:/Windows/Fonts/timesbd.ttf",
        ]
    if serif:
        return [
            "/System/Library/Fonts/Supplemental/Georgia.ttf",
            "/System/Library/Fonts/NewYork.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
            "C:/Windows/Fonts/georgia.ttf",
            "C:/Windows/Fonts/times.ttf",
        ]
    if bold:
        return [
            "/usr/share/fonts/truetype/ubuntu/UbuntuSans[wdth,wght].ttf",
            "/System/Library/Fonts/SFCompact.ttf",
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/segoeuib.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
    return [
        "/usr/share/fonts/truetype/ubuntu/UbuntuSans[wdth,wght].ttf",
        "/System/Library/Fonts/SFCompact.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]


def _select_variable_weight(font, path: str, *, bold: bool):
    """Select a real Ubuntu Sans weight when the candidate is variable."""
    if "UbuntuSans" not in path:
        return font
    if not bold:
        try:
            font.set_variation_by_axes([100, 400])
        except (AttributeError, OSError, ValueError) as exc:
            log_best_effort_failure(logger, "select Ubuntu Sans regular weight", exc)
        return font
    try:
        font.set_variation_by_name("Bold")
        return font
    except (AttributeError, OSError, ValueError) as exc:
        log_best_effort_failure(logger, "select Ubuntu Sans Bold variation", exc)
    try:
        font.set_variation_by_axes([100, 700])
    except (AttributeError, OSError, ValueError) as exc:
        log_best_effort_failure(logger, "select Ubuntu Sans bold weight", exc)
    return font


_BITMAP_ASCII_EQUIVALENTS = {
    "≥": ">=",
    "–": "-",
    "—": "--",
    "…": "...",
}


def _bitmap_latin1_text(text):
    """Return text the Latin-1 bitmap font can encode, without dropping codepoints."""
    if not isinstance(text, str):
        return text
    normalized: list[str] = []
    for char in text:
        replacement = _BITMAP_ASCII_EQUIVALENTS.get(char)
        if replacement is not None:
            normalized.append(replacement)
            continue
        codepoint = ord(char)
        if codepoint <= 0xFF:
            normalized.append(char)
        elif codepoint <= 0xFFFF:
            normalized.append(f"\\u{codepoint:04x}")
        else:
            normalized.append(f"\\U{codepoint:08x}")
    return "".join(normalized)


class _Latin1BitmapFontAdapter:
    """Normalize text at every metric and glyph boundary of a bitmap font.

    Pillow's default bitmap font encodes text as Latin-1. Pillow 9 exposes the
    older ``getsize``/``getmask`` protocol, while newer Pillow versions may add
    modern metric methods to the same core font. Normalizing inside the adapter
    keeps wrapping, alignment, and rendered glyphs on exactly the same text.
    """

    def __init__(self, font):
        self._font = font

    def __getattr__(self, name):
        attribute = getattr(self._font, name)
        if name == "getmask2" and callable(attribute):
            def getmask2(text, *args, **kwargs):
                return attribute(_bitmap_latin1_text(text), *args, **kwargs)

            return getmask2
        return attribute

    def _size(self, text):
        getsize = getattr(self._font, "getsize", None)
        if getsize is not None:
            return getsize(text)
        getbbox = getattr(self._font, "getbbox", None)
        if getbbox is not None:
            left, top, right, bottom = getbbox(text)
            return right - left, bottom - top
        return self._font.getmask(text).size

    def getsize(self, text, *args, **kwargs):
        normalized = _bitmap_latin1_text(text)
        getsize = getattr(self._font, "getsize", None)
        if getsize is not None:
            return getsize(normalized, *args, **kwargs)
        return self._size(normalized)

    def getlength(self, text, *args, **kwargs):
        normalized = _bitmap_latin1_text(text)
        getlength = getattr(self._font, "getlength", None)
        if getlength is not None:
            return getlength(normalized, *args, **kwargs)
        return self._size(normalized)[0]

    def getbbox(self, text, *args, **kwargs):
        normalized = _bitmap_latin1_text(text)
        getbbox = getattr(self._font, "getbbox", None)
        if getbbox is not None:
            return getbbox(normalized, *args, **kwargs)
        width, height = self._size(normalized)
        return 0, 0, width, height

    def getmetrics(self):
        getmetrics = getattr(self._font, "getmetrics", None)
        if getmetrics is not None:
            return getmetrics()
        _width, height = self._size("Ag")
        return height, 0

    def getmask(self, text, mode="", *args, **kwargs):
        return self._font.getmask(
            _bitmap_latin1_text(text), mode, *args, **kwargs
        )


def _is_latin1_only_font(font) -> bool:
    """Probe public metrics for the bitmap core's Latin-1 encoding failure."""
    for method_name in ("getlength", "getsize", "getbbox"):
        measure = getattr(font, method_name, None)
        if measure is None:
            continue
        try:
            measure("≥")
        except UnicodeEncodeError:
            return True
        except TypeError:
            continue
        return False
    return False


def _adapt_default_font(font):
    if _is_latin1_only_font(font):
        return _Latin1BitmapFontAdapter(font)
    return font


def load_font(
    size: int, *, serif: bool = False, bold: bool = False, mono: bool = False
) -> object:
    """Load a report font with cross-platform fallback.

    Ubuntu Sans is preferred because it is the Amussis brand typeface. The
    DejaVu/system fallback chain remains intact for hosts without it; no font
    is bundled or required at runtime.
    """
    image_font_mod = importlib.import_module("PIL.ImageFont")

    pixel_size = int(round(size * SCALE))
    for path in _font_candidates(serif=serif, bold=bold, mono=mono):
        try:
            font = image_font_mod.truetype(path, pixel_size)
        except OSError as exc:
            log_best_effort_failure(
                logger, f"load scorecard font candidate {path}", exc
            )
            continue
        return _select_variable_weight(font, path, bold=bold)
    return _adapt_default_font(image_font_mod.load_default())


def scale(v: int | float) -> int:
    """Scale a layout value."""
    return int(v * SCALE)


def fmt_score(score: object) -> str:
    """Format a persisted score without .0 for whole numbers, or ``n/a``.

    A score that cannot be read as a percentage (``null``, ``nan``, a
    container, out of 0-100) prints ``n/a``: the same cell the status
    dashboard shows for an unmeasured value. It used to raise out of the
    panel -- and the panel is drawn after the scan persisted its state, so the
    traceback aborted a scan that had already succeeded.
    """
    value = coerce_percent(score)
    if value is None:
        return "n/a"
    shown = display_score(value)
    if shown == int(shown):
        return f"{int(shown)}"
    return f"{shown:.1f}"


__all__ = [
    "AMBER",
    "CODE_GREY",
    "DEEP_TEAL",
    "INK",
    "MUTED",
    "PANEL",
    "PAPER",
    "ROW_ALT",
    "RUST",
    "SCALE",
    "SURFACE_BORDER",
    "TEAL",
    "fmt_score",
    "load_font",
    "scale",
    "score_color",
]
