#!/usr/bin/env python3
"""demo-studio post — raw.webm + manifest.json -> demo.mp4 with title card and captions.

Usage: post.py <demo-out-dir> [--speed 1.0] [--no-title] [--fps 30] [--out demo.mp4]

Captions come from the manifest's per-step timings, so they land exactly on their step even
after --speed re-times the video. Text is rendered with Pillow and overlaid as PNGs — the
Homebrew ffmpeg has no libass/drawtext, a lesson learned in resolve-autocut.
"""
import json
import math
import subprocess
import sys
from pathlib import Path

TITLE_SECONDS = 1.6
CAPTION_MIN_SECONDS = 1.4

FONT_CANDIDATES = [
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def load_font(size):
    from PIL import ImageFont

    for p in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(out.stdout.strip())


def render_title(path, w, h, title):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (w, h), (14, 14, 20))
    d = ImageDraw.Draw(img)
    size = max(28, w // 18)
    font = load_font(size)
    # crude wrap: split when wider than 84% of the frame
    words, lines, cur = title.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if d.textlength(trial, font=font) > w * 0.84 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    total = len(lines) * (size + 10)
    y = (h - total) // 2
    for line in lines:
        tw = d.textlength(line, font=font)
        d.text(((w - tw) // 2, y), line, fill=(240, 240, 245), font=font)
        y += size + 10
    img.save(path)


def render_caption(path, w, text):
    from PIL import Image, ImageDraw

    size = max(20, w // 46)
    font = load_font(size)
    pad_x, pad_y = size, int(size * 0.6)
    tmp = Image.new("RGB", (10, 10))
    d = ImageDraw.Draw(tmp)
    words, lines, cur = text.split(), [], ""
    for word in words:
        trial = (cur + " " + word).strip()
        if d.textlength(trial, font=font) > w * 0.8 and cur:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    tw = max(int(d.textlength(line, font=font)) for line in lines)
    th = len(lines) * (size + 6)
    band = Image.new("RGBA", (tw + 2 * pad_x, th + 2 * pad_y), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    bd.rounded_rectangle([0, 0, band.width - 1, band.height - 1], radius=size // 2, fill=(10, 10, 16, 210))
    y = pad_y
    for line in lines:
        lw = bd.textlength(line, font=font)
        bd.text(((band.width - lw) // 2, y), line, fill=(245, 245, 250, 255), font=font)
        y += size + 6
    band.save(path)
    return band.width, band.height


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        print("Usage: post.py <demo-out-dir> [--speed N] [--no-title] [--fps N] [--out name.mp4]", file=sys.stderr)
        sys.exit(2)
    out_dir = Path(args[0]).resolve()

    def opt(name, default=None, cast=str):
        if name in args:
            return cast(args[args.index(name) + 1])
        return default

    speed = float(opt("--speed", 1.0, float))
    fps = int(opt("--fps", 30, int))
    out_name = opt("--out", "demo.mp4")
    with_title = "--no-title" not in args

    raw = out_dir / "raw.webm"
    manifest = json.loads((out_dir / "manifest.json").read_text())
    if not raw.exists():
        print(f"no raw.webm in {out_dir}", file=sys.stderr)
        sys.exit(1)
    w = manifest["viewport"]["width"]
    h = manifest["viewport"]["height"]
    raw_dur = probe_duration(raw)
    title_offset = TITLE_SECONDS if (with_title and manifest.get("title")) else 0.0

    work = out_dir / ".post"
    work.mkdir(exist_ok=True)

    inputs = []
    if title_offset:
        title_png = work / "title.png"
        render_title(title_png, w, h, manifest["title"])
        inputs += ["-loop", "1", "-t", f"{TITLE_SECONDS}", "-i", str(title_png)]
    inputs += ["-i", str(raw)]

    # Captions: manifest times are ms from recording start, scaled by 1/speed. NO title offset —
    # overlays run on the main stream BEFORE the title is concatenated in front, so their clock
    # starts at the recording's zero. (Adding the offset here scheduled every caption 1.6s late.)
    # Clamp to the probed duration so a caption can never outlive the video.
    captions = []
    for step in manifest["steps"]:
        if not step.get("narrate"):
            continue
        t_start = min(step["t0"] / 1000.0, raw_dur) / speed
        t_end = min(step["t1"] / 1000.0, raw_dur) / speed
        t_end = max(t_end, t_start + CAPTION_MIN_SECONDS)
        png = work / f"cap{len(captions)}.png"
        bw, bh = render_caption(png, w, step["narrate"])
        captions.append((png, t_start, t_end, bw, bh))
        inputs += ["-i", str(png)]

    main_idx = 1 if title_offset else 0
    cap_base = main_idx + 1
    parts = []
    parts.append(
        f"[{main_idx}:v]setpts=PTS/{speed},scale={w}:{h},fps={fps},format=yuv420p[m0]"
    )
    cur = "m0"
    for i, (_, t_start, t_end, bw, bh) in enumerate(captions):
        nxt = f"m{i + 1}"
        x = f"(W-{bw})/2"
        y = f"H-{bh}-{max(24, h // 24)}"
        parts.append(
            f"[{cur}][{cap_base + i}:v]overlay={x}:{y}:enable='between(t,{t_start:.3f},{t_end:.3f})'[{nxt}]"
        )
        cur = nxt
    if title_offset:
        parts.append(f"[0:v]scale={w}:{h},fps={fps},format=yuv420p[t0]")
        parts.append(f"[t0][{cur}]concat=n=2:v=1:a=0[outv]")
        cur = "outv"
    graph = ";".join(parts)

    out_path = out_dir / out_name
    cmd = (
        ["ffmpeg", "-y", "-v", "error"]
        + inputs
        + ["-filter_complex", graph, "-map", f"[{cur}]", "-an", "-c:v", "libx264", "-crf", "20",
           "-preset", "veryfast", "-movflags", "+faststart", str(out_path)]
    )
    subprocess.run(cmd, check=True)
    final = probe_duration(out_path)
    expected = raw_dur / speed + title_offset
    print(json.dumps({
        "ok": abs(final - expected) < 1.5,
        "out": str(out_path),
        "duration": round(final, 2),
        "captions": len(captions),
        "title": bool(title_offset),
    }))
    if abs(final - expected) >= 1.5:
        print(f"duration drift: got {final:.2f}s, expected ~{expected:.2f}s", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
