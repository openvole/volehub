"""Grab thumbnail candidate frames — at the loudest moments (from cutlist) or evenly spaced.

No Resolve needed. The brain then picks/captions the best one.

Usage:
  python3 scripts/thumbnails.py <video> [--cutlist cutlist.json] [--outdir thumbs] [--count 5] [--width 1280]
"""
import argparse
import os

from _common import die, ffprobe_info, ok, read_json, require_bin, run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--cutlist", default=None, help="use loud_moments from this cutlist.json")
    ap.add_argument("--outdir", default="thumbs")
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--width", type=int, default=1280)
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    duration, _ = ffprobe_info(a.video)

    times = []
    if a.cutlist and os.path.isfile(a.cutlist):
        moments = read_json(a.cutlist).get("loud_moments", [])
        times = [m["t"] for m in moments[: a.count]]
    if not times:
        # Evenly spaced, avoiding the very start/end.
        n = max(1, a.count)
        times = [round(duration * (i + 1) / (n + 1), 2) for i in range(n)]

    os.makedirs(a.outdir, exist_ok=True)
    outputs = []
    for i, t in enumerate(sorted(times)):
        out = os.path.join(a.outdir, f"thumb_{i:02d}_{t:.0f}s.png")
        r = run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", str(t), "-i", a.video, "-frames:v", "1",
            "-vf", f"scale={a.width}:-2", out,
        ])
        if r.returncode == 0 and os.path.isfile(out):
            outputs.append({"t": t, "path": os.path.abspath(out)})
    if not outputs:
        die("no thumbnails were produced")
    ok(outdir=os.path.abspath(a.outdir), thumbnails=outputs, count=len(outputs))


if __name__ == "__main__":
    main()
