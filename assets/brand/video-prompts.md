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
repo — that is a broken embed on the front door. Once you have the rendered
video, drop it at `assets/brand/loop.mp4` plus a poster frame
`assets/brand/loop-poster.png`, then paste this block into the README right
after the `explained.png` diagram (the Scan→review→plan→execute→rescan
caption, just before `## Quickstart`):

```html
<p align="center">
  <video src="assets/brand/loop.mp4" poster="assets/brand/loop-poster.png"
         width="720" autoplay loop muted playsinline></video>
</p>
<p align="center">
  <sub>The scan: chaos resolving into order, one verified pass at a time.</sub>
</p>
```

GitHub renders `<video>` in READMEs. `autoplay` only fires when `muted` +
`playsinline` are present, so keep all three. If the file is large, prefer a
`.gif` fallback (`<img src="assets/brand/loop.gif">`) — GitHub shows it inline
without a play control, at the cost of size.
