---
name: resolve-autocut
description: "Auto-edit gaming footage with DaVinci Resolve — cut silence, build a cut timeline, add captions, punch-ins, Shorts, thumbnails, loudness, and QC"
version: 0.1.0
requiredTools:
  - skill_run_script
tags:
  - video
  - editing
  - davinci-resolve
  - ffmpeg
  - gaming
metadata:
  openclaw:
    emoji: "🎬"
    requires:
      bins:
        - ffmpeg
        - ffprobe
        - python3
      env:
        - RESOLVE_SCRIPT_API
        - RESOLVE_SCRIPT_LIB
        - WHISPER_CMD
---

# Resolve Autocut

Turn raw gameplay recordings into edited videos with DaVinci Resolve. You do the
**judgment** (thresholds, which moments matter, titles); the bundled scripts do the
**grunt work** (silence detection, cutting, rendering). Run each script with
`skill_run_script` — pass `name: "resolve-autocut"`, a `script` path, and `args`. Every
script returns one JSON object; **check `ok` and stop on `ok:false`**, reporting the `error`.

Requires **DaVinci Resolve Studio** running with a project open for the timeline/render
steps. The ffmpeg steps (analyze, captions, shorts, thumbnails, QC, normalize) work without it.

## The core pipeline (what the human mostly wants)

1. **Analyze** — detect silence → keep-list, and loudness peaks → highlight moments:
   `scripts/analyze.py <video.mp4> --out cutlist.json`
   Tune per game if cuts feel wrong: `--db -35` (silence threshold), `--min-silence 0.6`,
   `--pad 0.15` (breathing room around cuts). Louder games → lower `--db` (e.g. -30).
2. **Build the timeline** in Resolve from the keep-list (adds highlight markers):
   `scripts/build_timeline.py --cutlist cutlist.json --timeline "Auto Cut"`
   Source is `.mkv`/`.webm`? Resolve won't import it reliably — **remux to `.mov` first**
   (`scripts/remux.py <in.mkv>`) and run the pipeline on the result. See *Resolve-friendly source*.
   **On the first run for a new game, STOP HERE** and ask the human to eyeball the cuts —
   bad thresholds eat punchlines. Re-analyze with adjusted `--db`/`--pad` if needed.
3. **Render** the reviewed timeline (only after the human approves):
   `scripts/render.py --outdir <drafts_dir> --name <VideoName> --preset "<preset>"`

## The payoffs (add these on top)

- **Captions** — `scripts/transcribe.py <video> --outdir captions --model base` → `.srt` + `.json`.
  Add to the timeline with `build_timeline.py --srt captions/<name>.srt`.
- **Shorts / Reels** — vertical 9:16 (1080x1920) clips at the loudest moments:
  `scripts/shorts.py <video> --cutlist cutlist.json --count 3` (or `--at <sec>` for exact spots).
  Combine loud moments with transcript keywords ("no way", "let's go", laughter) to pick the best.
  Recorded a facecam alongside? Add `--overlay cam.mp4` to composite it into a corner of each short,
  cut to the same moment (both sources assumed start-aligned at 0). Tune with `--overlay-scale 0.30`
  (Shorts read best ~0.3-0.4 of the narrow frame), `--overlay-corner`, `--overlay-margin`. The short's
  audio comes from the base `<video>` track — point that at whichever file carries the commentary.
- **Punch-ins** — add `--punch-in --zoom 1.08` to `build_timeline.py` to zoom on loud moments.
- **Overlay / picture-in-picture** — composite a second clip onto a corner, cut in lockstep with the
  base track: `build_timeline.py --cutlist cutlist.json --overlay clip.mp4`. Works for a facecam,
  reaction cam, or webcam bug recorded alongside the gameplay. The overlay is assumed to start
  aligned at 0 and is clamped if it ends early. Tune with `--overlay-scale 0.25`,
  `--overlay-corner bottom-left|bottom-right|top-left|top-right`, and `--overlay-margin 0.03`.
- **Titles / description / tags / chapters** — read `captions/<name>.json` and the analyze result;
  write these yourself from the transcript. Chapters = timestamps of topic/scene changes.
- **Thumbnails** — `scripts/thumbnails.py <video> --cutlist cutlist.json --count 5`, then pick the
  best frame and propose a caption.
- **Loudness** — `scripts/normalize.py <video> --lufs -14` (YouTube target) before rendering, if
  the source is quiet/inconsistent.
- **Intro / outro / music** — pass `--intro intro.mov --outro outro.mov` to `build_timeline.py`.
- **QC** — `scripts/qc.py <video>` flags black frames, freezes, and dead audio; run it on the draft
  before telling the human it's ready.
- **Big capture? Make a proxy first** — a raw recording is often far more bitrate than a YouTube edit
  needs (e.g. a 9 GB gameplay file). `scripts/proxy.py <in>` transcodes it to a compact 1080p H.264
  `.mp4` (usually a fraction of the size) that's also Resolve-friendly, so it *replaces* the remux
  step. Analyze/edit on the proxy; publish from it, or relink to the original in Resolve for the final
  export (cuts are frame-accurate). Tune with `--height 1080` and `--crf 21` (lower = better/larger).
- **Resolve-friendly source** — DaVinci Resolve won't reliably import `.mkv`/`.webm` (often no audio).
  Remux to a `.mov` first: `scripts/remux.py <in.mkv>` — copies the video stream when it's already
  edit-friendly (H.264/HEVC/ProRes/…) and converts audio to PCM. For VP9/AV1 sources add
  `--transcode` (defaults to ProRes; `--video-codec h264|dnxhr` to choose). The ffmpeg steps
  (analyze, captions, shorts, thumbnails, QC) read `.mkv` directly — only the Resolve steps need this.
- **No DaVinci Resolve Studio? Export a timeline to import.** The free version can't be scripted
  (so `build_timeline.py` / `render.py` won't connect), but it *can* import a timeline. Build the cut
  — including a synced second-track overlay — as FCPXML and import it by hand:
  `scripts/export_fcpxml.py --cutlist cutlist.json [--overlay cam.mp4 --overlay-scale 0.25]`
  → in Resolve, **File > Import > Timeline**. The cuts and both tracks come in ready at the overlay's
  scale; Resolve ignores FCPXML transform *position* on import, so the overlay lands **centered** — set
  its Transform position once, then Paste Attributes (Transform) to the other overlay clips. Then render.

## Rules

- Pass **absolute** paths for videos and outputs. Put working files (cutlist.json, captions/,
  shorts/, thumbs/) in the space workspace or the footage folder — never inside the skill dir.
- Long jobs: `transcribe.py` and `render.py` can be slow. Use a small whisper `--model` for long
  videos, and `render.py --wait-seconds 0` to queue a long render without blocking.
- **Never auto-publish.** Produce drafts, report what you did (cuts made, duration before/after,
  markers, shorts, QC issues), and let the human approve the final render/upload.
- If Resolve isn't running, the timeline/render scripts return a clear error — do the ffmpeg
  steps, then ask the human to open Resolve.
