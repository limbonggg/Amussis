# Amussis README video — AI-generation prompts

Concept (orchestrator-chosen): since AI video cannot render crisp terminal UI, the video is a **cinematic abstract brand loop** — the scan metaphor made physical. A scanning lens/beam sweeps across a dark field of chaotic code; whatever the beam passes over resolves into clean, aligned, luminous order. Loop-friendly, 6–10s, silent (README videos autoplay muted).

Aspect: 16:9 for the README hero strip. Generate at highest available resolution.

---

## Hero cut — WITH logo insertion (recommended; this is the one to use)

One prompt, engineered so the clip **ends on a locked-off, centered
composition with open space** — a landing pad for the real logo, composited
in post (AI must never draw the logo itself):

> Macro cinematic shot, locked-off composition, dark matte background in
> deep forest ink. Rows of glowing monospaced code glyphs fill the frame,
> drifting in slow parallax — tangled, overlapping, glitching, misaligned:
> technical debt made visible. A thin vertical beam of soft teal light
> enters from the left and sweeps slowly, steadily across the frame.
> Wherever the beam passes, the chaos snaps into order: monospaced rows
> align perfectly, their spacing becomes uniform, the glow steadies into
> calm mint-teal. The beam exits right. In the final two seconds the camera
> holds perfectly still on the ordered field, glow gently breathing, with
> clear open space at the center of frame. Volumetric teal glow, shallow
> depth of field, subtle film grain, premium developer-tool brand
> aesthetic; deep teal, mint and off-white on near-black; no people, no
> text overlays, no logos; slow steady motion, 24fps, 9 seconds.

The phrases doing the work: **"locked-off composition"** (no camera drift, so
a composited logo will not slide against the plate), **"in the final two
seconds the camera holds perfectly still … clear open space at the center"**
(the landing pad), and **"no logos"** (the model leaves the space clean for
the real one).

### Compositing the real logo (in your editor)

1. **Asset:** `assets/brand/logo-mark-on-dark.png` — the mark in its
   dark-background colors (white ring, light bars) on a transparent
   background, 1024px. It exists precisely for this shot.
2. **Timing:** drop it into the final hold (≈ last 1.8s), centered on the
   open space, sized to ~30% of frame width.
3. **Motion, two keyframes only:** fade 0→100% over 0.45s ease-out, scale
   0.96→1.0 settle. Optional soft teal outer glow (~2% frame radius,
   ~40% opacity) so the mark sits *in* the light rather than *on* it.
4. **Loop or hold:** for a seamless loop GIF, crossfade 10–12 frames from the
   logo hold back to the chaos first frame. For a one-shot intro (MP4),
   just hold to the end.
5. **Row rhythm:** the mark's aperture bars echo the ordered code rows —
   place it so its rows sit on the same visual rhythm.

Export to GIF for the README: `ffmpeg -i outro.mp4 -vf
"fps=24,scale=720:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse"
loop.gif`, then register its sha256 in `.github/blob-allowlist.txt` (see the
integration section below).

---

## Prompt A — the scan sweep (alternate, pure loop without logo outro)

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
