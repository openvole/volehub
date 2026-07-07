"""Two-pass loudness normalization to a target LUFS (YouTube = -14).

No Resolve needed. Produces a new file with normalized audio (video stream copied).

Usage:
  python3 scripts/normalize.py <video> [--out normalized.mp4] [--lufs -14] [--tp -1.5] [--lra 11]
"""
import argparse
import json
import os
import re

from _common import die, ok, require_bin, run


def measure(path, lufs, tp, lra):
    r = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", path,
        "-af", f"loudnorm=I={lufs}:TP={tp}:LRA={lra}:print_format=json",
        "-f", "null", "-",
    ])
    m = re.search(r"\{[^{}]*\"input_i\"[\s\S]*?\}", r.stderr)
    if not m:
        die("loudnorm measurement failed", stderr=r.stderr.strip()[:300])
    return json.loads(m.group(0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", default="normalized.mp4")
    ap.add_argument("--lufs", type=float, default=-14.0)
    ap.add_argument("--tp", type=float, default=-1.5)
    ap.add_argument("--lra", type=float, default=11.0)
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")

    stats = measure(a.video, a.lufs, a.tp, a.lra)
    af = (
        f"loudnorm=I={a.lufs}:TP={a.tp}:LRA={a.lra}"
        f":measured_I={stats['input_i']}:measured_TP={stats['input_tp']}"
        f":measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']}:linear=true"
    )
    r = run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", a.video,
        "-af", af, "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", a.out,
    ])
    if r.returncode != 0:
        die("normalization render failed", stderr=r.stderr.strip()[:300])
    ok(out=os.path.abspath(a.out), target_lufs=a.lufs,
       measured_lufs=float(stats["input_i"]))


if __name__ == "__main__":
    main()
