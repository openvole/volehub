"""Drop the overlay from timeline splits where the camera was not keeping up.

A capture that stalls does not freeze cleanly. It misses one frame slot at a time and repeats the
previous picture to fill it, so the file stays perfectly constant-rate while the motion hitches —
scattered, never a long frozen run. Measured on a real 40-minute facecam: 3,417 repeated frames in
3,409 separate runs, median run length **one frame**, never longer than three. Cutting those out
individually would strobe the picture in and out over a thousand times.

What a viewer actually notices is the *rate* collapsing for a stretch: whole seconds delivering 18
of 30 frames. So this measures effective frame rate over a sliding second, finds the stretches that
sit below a threshold, and removes the overlay from any timeline split those stretches touch. The
split keeps its gameplay — full frame, no picture-in-picture — which is a clean edit rather than a
flicker.

The input timeline is never modified; a new file is written.

Usage:
  python3 scripts/trim_overlay.py --xml timeline.fcpxml --overlay-source facecam.mp4
      [--out trimmed.fcpxml] [--min-fps 22] [--min-duration 0.7] [--merge-gap 1.0]
"""
import argparse
import os
import re
import subprocess
from fractions import Fraction
from urllib.parse import unquote

from _common import die, ok, require_bin


# Files this skill derives from a capture. Judging one of these instead of the original is the
# trap this function exists to close.
DERIVED = re.compile(r"^(?P<base>.+)\.(?:conform|exact)\d+\.(?P<ext>[A-Za-z0-9]+)$")


def resolve_capture(xml, requested):
    """The original capture to judge, and whether we had to walk back to it.

    A re-encoded copy cannot be judged. Lossy compression perturbs a repeated frame just enough to
    break the byte-for-byte match the whole measure rests on, so a conformed overlay reads as clean
    no matter how badly the camera actually stalled — measured on a real pair: 4.6% duplicates in
    the capture, 0.6% in its conformed copy. That is not a small error; it is the finding inverted.

    So the timeline's own overlay is usually the wrong file to look at, because the exporter
    conforms differing-rate overlays by default. Both `--overlay-source` and the default are walked
    back to the capture the recorder wrote whenever the name says the file was derived.
    """
    candidate = requested
    if not candidate:
        m = re.search(r'<asset id="r3"[^>]*>\s*<media-rep[^>]*src="file://([^"]+)"', xml)
        if not m:
            die("no overlay asset in that timeline — pass --overlay-source")
        candidate = unquote(m.group(1))

    d = DERIVED.match(candidate)
    if not d:
        return candidate, False
    original = f"{d.group('base')}.{d.group('ext')}"
    if os.path.isfile(original):
        return original, True
    die(f"{os.path.basename(candidate)} is a derived copy and its original "
        f"({os.path.basename(original)}) is missing. A re-encoded copy cannot be judged: "
        f"compression breaks the frame match this measure depends on, so it would read as clean. "
        f"Point --overlay-source at the capture the recorder wrote.")


def frame_hashes(video):
    """(time, hash) per frame. Downscaled — an exact duplicate stays exact, and decode dominates."""
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", "-v", "error", "-i", video,
         "-vf", "scale=160:90", "-map", "0:v", "-f", "framehash", "-hash", "murmur3", "-"],
        capture_output=True, text=True)
    if p.returncode != 0:
        die(f"could not read frames from {os.path.basename(video)}")
    tb, out = 1 / 30.0, []
    for line in (p.stdout or "").splitlines():
        if line.startswith("#"):
            m = re.match(r"#tb 0:\s*(\d+)/(\d+)", line)
            if m:
                tb = int(m.group(1)) / int(m.group(2))
            continue
        c = [x.strip() for x in line.split(",")]
        if len(c) >= 6:
            try:
                out.append((int(c[2]) * tb, c[5]))
            except ValueError:
                continue
    return out


def stalled_moments(video, min_fps, min_duration, merge_gap):
    """Stretches where effective frame rate sits below min_fps."""
    frames = frame_hashes(video)
    if len(frames) < 60:
        die(f"too few frames to judge: {os.path.basename(video)}")
    span = frames[-1][0] - frames[0][0]
    fps = round(len(frames) / span) if span > 0 else 30
    dup = [0] * len(frames)
    for i in range(1, len(frames)):
        if frames[i][1] == frames[i - 1][1]:
            dup[i] = 1

    share = sum(dup) / len(dup)
    # A conformed copy (30fps resampled to 60) repeats every single frame, so nearly half the
    # stream is a duplicate and the measure means nothing. Refuse rather than return nonsense.
    if share > 0.45:
        die(f"{os.path.basename(video)} is {100 * share:.0f}% duplicate frames — this looks like a "
            f"rate-conformed copy, not an original capture. Analyze the source the capture wrote.")

    # Effective fps over a sliding one-second window.
    w = fps
    running = sum(dup[:w])
    eff = []
    for i in range(len(frames) - w):
        eff.append(fps - running)
        running += dup[i + w] - dup[i]

    runs, start = [], None
    for i, v in enumerate(eff):
        if v < min_fps and start is None:
            start = i
        elif v >= min_fps and start is not None:
            runs.append((start / fps, (i + w) / fps))
            start = None
    if start is not None:
        runs.append((start / fps, (len(eff) + w) / fps))

    merged = []
    for a, b in runs:
        if merged and a - merged[-1][1] < merge_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return [(a, b) for a, b in merged if b - a >= min_duration], fps, share


def seconds(v):
    return float(Fraction(v.strip().rstrip("s"))) if v and v.strip().rstrip("s") else 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xml", required=True, help="timeline to read; never modified")
    ap.add_argument("--overlay-source", default=None,
                    help="the ORIGINAL capture to judge. Defaults to the timeline's overlay, "
                         "resolved back to the capture it was derived from")
    ap.add_argument("--out", default=None)
    ap.add_argument("--min-fps", type=float, default=22.0,
                    help="effective frame rate below which a stretch counts as stalled")
    ap.add_argument("--min-duration", type=float, default=0.7,
                    help="ignore stalls shorter than this")
    ap.add_argument("--merge-gap", type=float, default=1.0,
                    help="join stalls closer together than this")
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.xml):
        die(f"not found: {a.xml}")
    xml = open(a.xml, encoding="utf-8").read()

    source, resolved = resolve_capture(xml, a.overlay_source)
    if not os.path.isfile(source):
        die(f"not found: {source}")

    moments, fps, share = stalled_moments(source, a.min_fps, a.min_duration, a.merge_gap)

    # Each overlay is a connected clip inside its gameplay split; dropping the whole element
    # leaves that split full-frame. The spine is not touched, so the cut itself is unchanged.
    pattern = re.compile(
        r'<asset-clip ref="r3" lane="1" offset="[^"]*" name="overlay" '
        r'start="([^"]+)" duration="([^"]+)"[^>]*>.*?</asset-clip>', re.S)

    dropped, kept_s, dropped_s = [], 0.0, 0.0

    def replace(m):
        nonlocal kept_s, dropped_s
        start, dur = seconds(m.group(1)), seconds(m.group(2))
        if any(x < start + dur and y > start for x, y in moments):
            dropped.append({"start": round(start, 2), "duration": round(dur, 2)})
            dropped_s += dur
            return ""
        kept_s += dur
        return m.group(0)

    out_xml, total = pattern.subn(replace, xml)
    if total == 0:
        die("no overlay clips found in that timeline — is it a two-track export?")

    out = a.out or f"{os.path.splitext(a.xml)[0]}.trimmed.fcpxml"
    with open(out, "w", encoding="utf-8") as f:
        f.write(out_xml)

    ok(output=out, source_xml=a.xml, overlay_source=os.path.basename(source),
       overlay_source_resolved=resolved,
       native_fps=fps, duplicate_share=round(share, 4),
       stalled_moments=[{"start": round(x, 2), "end": round(y, 2), "duration": round(y - x, 2)}
                        for x, y in moments],
       overlay_clips=total, overlay_dropped=len(dropped),
       overlay_seconds_dropped=round(dropped_s, 1), overlay_seconds_kept=round(kept_s, 1),
       dropped_clips=dropped[:40],
       note=("Splits listed above play full-frame with no picture-in-picture; their gameplay and "
             "the cut itself are unchanged. The input timeline was not modified."))


if __name__ == "__main__":
    main()
