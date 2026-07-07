"""Make a smaller, Resolve-friendly editing proxy from a large capture.

A raw gameplay capture is often far more bitrate/resolution than a YouTube edit needs (e.g. 9 GB).
This transcodes it to a compact 1080p H.264 `.mp4` — much smaller, faster to analyze and edit, and
importable by DaVinci Resolve free. You can publish straight from the proxy, or relink to the
original in Resolve for the final export (cuts are frame-accurate, so they carry over).

ffmpeg/ffprobe only — no DaVinci Resolve required.

Usage:
  python3 scripts/proxy.py <input> [--out out.mp4] [--height 1080] [--crf 21]
      [--preset fast] [--container mp4|mov]
"""
import argparse
import json
import os

from _common import die, ok, require_bin, run


def video_height(path):
    """Source video height via ffprobe (0 = unknown → don't scale)."""
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=height", "-of", "json", path])
    if r.returncode == 0:
        streams = json.loads(r.stdout or "{}").get("streams", [])
        if streams:
            try:
                return int(streams[0].get("height") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--height", type=int, default=1080, help="max output height; never upscales")
    ap.add_argument("--crf", type=int, default=21,
                    help="H.264 quality — lower is better/larger; 18–24 is the useful range")
    ap.add_argument("--preset", default="fast")
    ap.add_argument("--container", default="mp4", choices=["mp4", "mov"])
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.input):
        die(f"input not found: {a.input}")

    out = a.out or f"{os.path.splitext(a.input)[0]}.proxy.{a.container}"
    if os.path.abspath(out) == os.path.abspath(a.input):
        die("output path is the same as the input — choose a different --out")

    src_mb = os.path.getsize(a.input) / 1e6
    # Only downscale (never upscale); a literal height avoids comma-in-expression filter pitfalls.
    h = video_height(a.input)
    scale = ["-vf", f"scale=-2:{a.height}"] if (h and h > a.height) else []

    cmd = ["ffmpeg", "-y", "-i", a.input, "-map", "0:v:0", "-map", "0:a?", *scale,
           "-c:v", "libx264", "-crf", str(a.crf), "-preset", a.preset, "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "256k", out]
    r = run(cmd)
    if r.returncode != 0:
        die(f"ffmpeg failed: {r.stderr.strip()[-400:]}")
    if not os.path.isfile(out):
        die("ffmpeg reported success but produced no output file")

    out_mb = os.path.getsize(out) / 1e6
    ok(output=out,
       source_size_mb=round(src_mb, 1),
       output_size_mb=round(out_mb, 1),
       reduction=(f"{round(100 * (1 - out_mb / src_mb))}%" if src_mb else "n/a"),
       scaled_to=(a.height if scale else h or "source"),
       crf=a.crf)


if __name__ == "__main__":
    main()
