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


def motion(video, width=96, height=54):
    """Per-frame motion: mean absolute difference against the previous frame, 0-255.

    One decode pass yields both signals below. Downscaled to 96x54 grayscale, which keeps a
    repeated frame at exactly zero while costing about 25 seconds for 40 minutes of 720p.
    """
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", video,
         "-vf", f"scale={width}:{height},format=gray", "-f", "rawvideo", "-"],
        stdout=subprocess.PIPE)
    n = width * height
    prev, out = None, []
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        if prev is not None:
            out.append(sum(abs(a - b) for a, b in zip(buf, prev)) / n)
        prev = buf
    p.stdout.close()
    p.wait()
    if p.returncode != 0 and not out:
        die(f"could not read frames from {os.path.basename(video)}")
    return out


def as_runs(flags, fps, window, min_duration, merge_gap):
    """Contiguous stretches where a per-window flag is set, merged and length-filtered."""
    runs, start = [], None
    for i, bad in enumerate(flags):
        if bad and start is None:
            start = i
        elif not bad and start is not None:
            runs.append((start / fps, (i + window) / fps))
            start = None
    if start is not None:
        runs.append((start / fps, (len(flags) + window) / fps))
    merged = []
    for a, b in runs:
        if merged and a - merged[-1][1] < merge_gap:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return [(a, b) for a, b in merged if b - a >= min_duration]


def stalled_moments(video, min_fps, min_advancing, min_duration, merge_gap, quiet_floor=0.15,
                    carries=0.25):
    """Two faults, one decode pass, because they look different and neither finds the other.

    **Frozen** — the capture missed a slot and repeated the previous picture, so the frame is
    identical and its motion is exactly zero. Counting those per second gives an effective frame
    rate; below `min_fps` the stretch is frozen. This is the strict signal and it works even when
    nothing in shot is moving.

    **Slow** — the picture keeps changing but arrives in lurches: a few frames carry all the
    movement and the rest are dead. Motion never reaches zero, so the frozen test never fires,
    yet it reads on screen as juddering. Measured relative to the window's own motion — how many
    frames of each second actually carry any — so a subject who is simply sitting still is not
    mistaken for a stalling camera.

    Windows quieter than `quiet_floor` are skipped by the slow test on purpose: nothing is moving,
    so nothing can judder, and there is no fault to see.
    """
    m = motion(video)
    if len(m) < 60:
        die(f"too few frames to judge: {os.path.basename(video)}")
    fps = native_fps(video)
    w = int(round(fps))

    # Frozen: repeated frames per sliding second -> effective frame rate.
    still = [1 if v == 0.0 else 0 for v in m]
    running = sum(still[:w])
    effective = []
    for i in range(len(m) - w):
        effective.append(fps - running)
        running += still[i + w] - still[i]
    frozen = as_runs([v < min_fps for v in effective], fps, w, min_duration, merge_gap)

    # Slow: of each second's frames, how many actually carry its motion.
    slow, advancing = [], []
    for i in range(len(m) - w):
        seg = m[i:i + w]
        mean = sum(seg) / w
        advancing.append(None if mean < quiet_floor
                         else sum(1 for v in seg if v >= carries * mean))
    if min_advancing > 0:
        slow = as_runs([(v is not None and v < min_advancing) for v in advancing],
                       fps, w, min_duration, merge_gap)

    combined = []
    for a, b in sorted(frozen + slow):
        if combined and a <= combined[-1][1] + merge_gap:
            combined[-1] = (combined[-1][0], max(combined[-1][1], b))
        else:
            combined.append((a, b))

    judged = [v for v in advancing if v is not None]
    stats = {
        "native_fps": fps,
        "repeated_share": round(sum(still) / len(still), 4),
        "median_advancing_per_second": (sorted(judged)[len(judged) // 2] if judged else None),
        "frozen_moments": len(frozen),
        "slow_moments": len(slow),
    }
    return combined, stats


def native_fps(video):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=avg_frame_rate", "-of", "csv=p=0", video],
        capture_output=True, text=True)
    txt = (r.stdout or "").strip()
    if "/" in txt:
        a, b = txt.split("/", 1)
        if float(b or 0):
            return round(float(a) / float(b), 3)
    return 30.0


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
                    help="frozen test: effective frame rate below which a stretch counts as stalled")
    ap.add_argument("--min-advancing", type=float, default=0.0,
                    help="slow test: frames per second that must carry the motion, or 0 to skip. "
                         "Healthy footage runs 18-24; a stalling camera drops to 1-5. Start at 5.")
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

    moments, stats = stalled_moments(
        source, a.min_fps, a.min_advancing, a.min_duration, a.merge_gap)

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
       **stats,
       stalled_moments=[{"start": round(x, 2), "end": round(y, 2), "duration": round(y - x, 2)}
                        for x, y in moments],
       overlay_clips=total, overlay_dropped=len(dropped),
       overlay_seconds_dropped=round(dropped_s, 1), overlay_seconds_kept=round(kept_s, 1),
       dropped_clips=dropped[:40],
       note=("Splits listed above play full-frame with no picture-in-picture; their gameplay and "
             "the cut itself are unchanged. The input timeline was not modified."))


if __name__ == "__main__":
    main()
