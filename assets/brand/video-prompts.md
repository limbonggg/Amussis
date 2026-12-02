# Amussis README video — AI-generation prompts

Concept (orchestrator-chosen): since AI video cannot render crisp terminal UI, the video is a **cinematic abstract brand loop** — the scan metaphor made physical. A scanning lens/beam sweeps across a dark field of chaotic code; whatever the beam passes over resolves into clean, aligned, luminous order. Loop-friendly, 6–10s, silent (README videos autoplay muted).

Aspect: 16:9 for the README hero strip. Generate at highest available resolution.

---

## Prompt A — the scan sweep (primary)

> Macro cinematic shot, dark matte background the color of deep forest ink. Horizontal rows of glowing monospaced code glyphs drift in subtle parallax, but they are tangled, glitching, misaligned and decaying — visual noise, technical debt made visible. From the left, a thin vertical beam of soft teal light sweeps slowly and steadily across the frame like a scanning line. Wherever the beam passes, the chaotic code snaps into perfect alignment: clean rows, uniform spacing, calm mint-green glow, ordered and serene. Behind the beam the order holds; the chaos never returns. Volumetric teal glow, shallow depth of field, subtle film grain, premium tech-brand aesthetic, color palette of deep teal, mint and off-white on near-black, no text overlays, no logos, seamless slow motion, loopable.

## Prompt B — the lens resolving structure (alternate)

> Extreme close-up of a precision glass lens hovering over a dark surface etched with dense, chaotic circuitry of light — fractured, sparking, disordered green-on-black patterns. As the lens glides forward, the chaos beneath it refracts and resolves into crisp geometric order: clean parallel lines and a calm lattice of mint light. Dust particles drift through the beam. Cool teal volumetrics, deep depth, macro lens compression, elegant slow push-in, photoreal CGI in the style of a high-end developer-tool brand film, restrained and minimal, no text, loopable motion.

## Prompt C — order emerging (most abstract, safest for loop)

> Abstract dark field of scattered, jittering particles and broken fragments of glowing code. A slow wave of teal light travels across the frame; each fragment it touches stops trembling, brightens to a steady mint glow, and slots into a vast clean grid formation. By the end the whole field is a calm, ordered constellation of aligned light rows. Then a gentle fade resets to chaos for a seamless loop. Minimal, meditative, premium, deep teal and mint on near-black, soft bloom, fine grain, no text, no people, cinematic 24fps motion.

---

## Production notes for whoever generates/edits it
- Pick ONE prompt; generate 2–3 variations; choose the cleanest loop.
- Keep it **silent** — README videos autoplay muted; never rely on audio.
- Duration 6–10s, **seamless loop** (end frame ≈ start frame) so it can repeat in the README.
- Trim/export as MP4 (H.264) + optionally a `.gif` or poster frame for fallback.
- In the README embed with `<video>` + poster, or fall back to the GIF — decide at integration time.
- Optional outro: last ~1s can crossfade to the logo lockup if you composite it in an editor (AI won't render the logo accurately — composite the real SVG/PNG in post, don't ask the model to draw it).

## README integration (do this only after the video file exists)

Do NOT merge a README that references a video file that is not yet in the
repo — that is a broken embed on the front door. Two repository facts
constrain the integration:

1. GitHub's Markdown pipeline does **not** render repo-relative `<video
   src="assets/...">` tags (it strips or rewrites them). A repo-relative
   **GIF via `<img>`** does render, so ship the loop as a GIF.
2. The binary gate (`make scan-blobs`, pre-commit `--staged`, CI `--all`)
   rejects unregistered binaries. Every new binary asset needs a sha256
   row in `.github/blob-allowlist.txt` — that is how `explained.png` and
   `logo-lockup.png` pass.

Once you have the rendered loop:

1. Convert/export it to `assets/brand/loop.gif` — 720px wide, ≤10s,
   palette-reduced (ffmpeg palette or a converter); keep it under ~8 MB or
   GitHub's own limits will bite.
2. Append the sha256 row:
   `sha256sum assets/brand/loop.gif` →
   `<hash>  assets/brand/loop.gif  # README loop video` in
   `.github/blob-allowlist.txt`.
3. Paste this block into the README right after the `explained.png`
   diagram caption (just before `## Quickstart`):

```html
<p align="center">
  <img src="assets/brand/loop.gif" alt="The Amussis scan: chaotic code resolving into clean order as a lens sweeps across it" width="720">
</p>
```

The asset-existence test (`amussis/tests/core/test_readme_assets_exist.py`)
pins `.gif`/`.mp4` references too: if the README names a loop file that is
missing, the suite fails. If you later prefer a `<video>` embed anyway,
upload it as a user-attachment (absolute URL from an issue/PR upload) —
never a repo-relative path.
