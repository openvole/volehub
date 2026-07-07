"""Quality-control pass: flag black frames, frozen frames, and dead audio.

No Resolve needed. Run before you look at a draft so the brain can report issues.

Usage:
  python3 scripts/qc.py <video> [--black-min 0.5] [--freeze-min 2.0] [--silence-db -50] [--silence-min 3.0]
"""
import argparse
import os
import re

from _common import die, ffprobe_info, ok, require_bin, run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--black-min", type=float, default=0.5)
    ap.add_argument("--freeze-min", type=float, default=2.0)
    ap.add_argument("--silence-db", type=float, default=-50.0)
    ap.add_argument("--silence-min", type=float, default=3.0)
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    duration, _ = ffprobe_info(a.video)

    r = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", a.video,
        "-vf", f"blackdetect=d={a.black_min}:pic_th=0.98,freezedetect=n=-60dB:d={a.freeze_min}",
        "-af", f"silencedetect=noise={a.silence_db}dB:d={a.silence_min}",
        "-f", "null", "-",
    ])
    log = r.stderr

    black = [
        {"start": round(float(s), 2), "end": round(float(e), 2)}
        for s, e in re.findall(r"black_start:(-?[\d.]+)\s+black_end:(-?[\d.]+)", log)
    ]
    freeze = [round(float(t), 2) for t in re.findall(r"freeze_start:\s*(-?[\d.]+)", log)]
    dead_audio = []
    starts = re.findall(r"silence_start:\s*(-?[\d.]+)", log)
    ends = re.findall(r"silence_end:\s*(-?[\d.]+)", log)
    for i, s in enumerate(starts):
        e = float(ends[i]) if i < len(ends) else duration
        dead_audio.append({"start": round(float(s), 2), "end": round(e, 2)})

    issues = len(black) + len(freeze) + len(dead_audio)
    ok(duration=round(duration, 2), clean=(issues == 0), issue_count=issues,
       black_frames=black, frozen_frames=freeze, dead_audio=dead_audio)


if __name__ == "__main__":
    main()
