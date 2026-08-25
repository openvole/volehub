"""Quality-control pass: flag black frames, frozen frames, dropped frames, and dead audio.

No Resolve needed. Run before you look at a draft so the brain can report issues.

Usage:
  python3 scripts/qc.py <video> [--black-min 0.5] [--freeze-min 2.0] [--silence-db -50]
      [--silence-min 3.0] [--no-dropped-frames] [--dropped-window 15] [--dropped-flag 0.10]
"""
import argparse
import os
import re
import subprocess

from _common import die, ffprobe_info, ok, require_bin, run


def dropped_frames(video, window, flag_share):
    """Find where the capture stalled and the same picture was written twice.

    This is the glitch you see and the timeline cannot show you. A capture that could not
    keep up — a busy machine, an unresponsive app — writes the previous frame again rather
    than skipping a slot, so the container stays perfectly constant-rate while the picture
    stops moving. Every timing check passes; the video still judders.

    A duplicated frame is **bit-identical** to the one before it. A person merely sitting
    still never is: sensor noise guarantees that two genuine captures differ. That is the
    whole discriminator, and it is why the cheaper proxies do not work here —

      * frame timestamps show nothing at all; the stream is flawless CFR;
      * encoded frame size misses it, because a stall often lands inside busy motion where
        duplicates hide among large frames (measured: 6% caught against a 16.7% truth);
      * `mpdecimate` over-reports, dropping frames that merely *look* alike, so a still
        subject reads as a total freeze.

    So the frames are decoded and hashed. Scaling to 160x90 first costs nothing in accuracy
    — an exact duplicate stays exact — and decode dominates either way: about 25 seconds for
    40 minutes of 720p30.

    Under-reports on re-encoded material, and deliberately so: lossy compression perturbs a
    duplicate just enough to break the match, so a clip that has been through an encoder since
    capture shows fewer than were really there (measured: 45 of 59 injected into an x264 clip).
    On an original capture the duplicates survive intact. A conservative count is the right
    error for a flag a human acts on — every window it reports is real.
    """
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-i", video,
         "-vf", "scale=160:90", "-map", "0:v", "-f", "framehash", "-hash", "murmur3", "-"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        return None

    tb = 1 / 30.0
    hashes = []
    for line in (proc.stdout or "").splitlines():
        if line.startswith("#"):
            m = re.match(r"#tb 0:\s*(\d+)/(\d+)", line)
            if m:
                tb = int(m.group(1)) / int(m.group(2))
            continue
        parts = [c.strip() for c in line.split(",")]
        if len(parts) >= 6:
            try:
                hashes.append((int(parts[2]) * tb, parts[5]))
            except ValueError:
                continue
    if len(hashes) < 2:
        return None

    dupes = [hashes[i][0] for i in range(1, len(hashes)) if hashes[i][1] == hashes[i - 1][1]]
    total = len(hashes)
    fps = total / (hashes[-1][0] - hashes[0][0]) if hashes[-1][0] > hashes[0][0] else 30.0

    # Report windows, not individual frames: a lone duplicate is nothing, and what a human
    # needs is "this stretch is unusable", with a timestamp they can scrub to.
    per_window = window * fps
    counts = {}
    for t in dupes:
        counts[int(t // window)] = counts.get(int(t // window), 0) + 1
    bad = [
        {"start": round(k * window, 2), "end": round((k + 1) * window, 2),
         "share": round(v / per_window, 3), "frames": v}
        for k, v in sorted(counts.items()) if v / per_window >= flag_share
    ]
    return {
        "frames": total,
        "duplicated": len(dupes),
        "share": round(len(dupes) / total, 4),
        "seconds_lost": round(len(dupes) / fps, 1),
        "windows": bad,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--black-min", type=float, default=0.5)
    ap.add_argument("--freeze-min", type=float, default=2.0)
    ap.add_argument("--silence-db", type=float, default=-50.0)
    ap.add_argument("--silence-min", type=float, default=3.0)
    # Decoding every frame is the only reliable way to catch a capture stall, and it is the
    # one step here that costs real time — so it can be turned off for a quick look.
    ap.add_argument("--no-dropped-frames", dest="dropped", action="store_false", default=True,
                    help="skip the dropped-frame scan (the slow, decode-based check)")
    ap.add_argument("--dropped-window", type=float, default=15.0,
                    help="seconds per reported window")
    ap.add_argument("--dropped-flag", type=float, default=0.10,
                    help="share of duplicated frames that makes a window worth reporting")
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

    drops = dropped_frames(a.video, a.dropped_window, a.dropped_flag) if a.dropped else None

    issues = len(black) + len(freeze) + len(dead_audio) + len((drops or {}).get("windows", []))
    ok(duration=round(duration, 2), clean=(issues == 0), issue_count=issues,
       black_frames=black, frozen_frames=freeze, dead_audio=dead_audio,
       dropped_frames=drops)


if __name__ == "__main__":
    main()
