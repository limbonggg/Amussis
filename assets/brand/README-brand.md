# Amussis brand

The mark is a **scanning lens over code**. Ragged, fragmented code sits outside
the lens; inside the aperture the same rows are whole, aligned, and teal. It is
the product made visible: a scan passes over a codebase and leaves it cleaner,
verified by rescanning. The magnifier handle (lower right) distinguishes the
mark from a generic "menu in a circle" at medium sizes.

The mark is pure vector. Compose it through the SVG sources here; never ask an
image generator to draw it, and never trace or raster-edit it.

## Files

| File | Use |
| --- | --- |
| `logo-mark.svg` | The standalone mark, full color, 512 viewBox. Preferred glyph. |
| `logo-mark-mono.svg` | Flat single-ink version (lens + clean rows). For stamps, engraving, single-color print, or contexts that permit only one ink. |
| `logo-lockup.svg` | Mark + `Amussis` wordmark + tagline, horizontal. README hero and documents with room for the full name. |
| `logo-avatar.svg` | Mark on a teal rounded tile, optically centered. GitHub org/repo avatar, social profiles, release-notes header. |
| `favicon.svg` | Small-size master: no outer stubs, heavier strokes, longer handle, no reliance on color contrast. Designed for 16–32px browser tabs and inline icons. |
| `video-prompts.md` | AI-generation prompts for the cinematic scan-loop video, plus README integration instructions. |

## Palette

| Token | Hex | Role |
| --- | --- | --- |
| Teal | `#0E7A66` | Scanned / clean signal |
| Deep teal | `#0B5F50` | Lens rim, avatar tile |
| Ink | `#16231F` | Mono mark, wordmark |
| Code grey | `#7A857E` | Unscanned / debt |
| Muted | `#5C6862` | Secondary text, tagline |
| Paper | `#FBF9F4` | Light background |

Do not recolor outside this palette. No violet or purple.

## Rules

- **Clearspace:** keep at least one quarter of the mark's outer diameter clear
  on every side. The avatar tile already builds this in optically: do not crop
  it tighter, and do not re-center the mark geometrically (the handle carries
  visual mass, so the group is nudged deliberately).
- **Minimum size:** use the dedicated `favicon.svg` at 32px and below; do not
  just scale `logo-mark.svg` down — the small stubs are intentionally absent in
  the favicon master and the strokes are heavier.
- **Single ink:** use `logo-mark-mono.svg` wherever the output permits only one
  color. Do not simulate a mono look by desaturating the full-color mark.
- **Background:** the mark reads on light paper; the avatar supplies its own
  dark tile. Do not put the full-color mark on a dark background without the
  tile treatment.
- **Video:** the video prompt file explains how to generate the loop and where
  to embed it. Do not merge a readme referencing a video file that is not yet
  in the repo.

Typeface: Ubuntu Sans, with a DejaVu Sans / system sans-serif fallback in SVG.
