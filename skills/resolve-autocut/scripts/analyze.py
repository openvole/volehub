"""Analyze a video: detect silent spans → keep-list, and loudness peaks → highlight moments.

No DaVinci Resolve needed (pure ffmpeg). Writes a cutlist.json the other scripts consume.

Usage:
  python3 scripts/analyze.py <video> [--out cutlist.json] [--db -35] [--min-silence 0.6]
                             [--pad 0.15] [--min-clip 0.4] [--top-moments 12]
"""
import argparse
import re

from _common import die, ffprobe_info, ok, require_bin, run


def detect_silences(path, db, min_silence):
    """Return list of (start, end) silent spans via ffmpeg silencedetect."""
    r = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", path,
        "-af", f"silencedetect=noise={db}dB:d={min_silence}", "-f", "null", "-",
    ])
    log = r.stderr  # silencedetect writes to stderr
    starts = [float(m) for m in re.findall(r"silence_start:\s*(-?[\d.]+)", log)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*(-?[\d.]+)", log)]
    spans = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else None
        spans.append((max(0.0, s), e))
    return spans


def keep_from_silences(silences, duration, pad, min_clip):
    """Invert silent spans into keep segments, pad boundaries, merge, drop tiny clips."""
    keep = []
    cursor = 0.0
    for s, e in silences:
        if s > cursor:
            keep.append([cursor, s])
        cursor = e if e is not None else duration
    if cursor < duration:
        keep.append([cursor, duration])
    # Pad each keep outward (into the trimmed silence) so cuts aren't razor-tight.
    padded = [[max(0.0, a - pad), min(duration, b + pad)] for a, b in keep]
    # Merge overlaps created by padding.
    merged = []
    for seg in sorted(padded):
        if merged and seg[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], seg[1])
        else:
            merged.append(seg)
    return [[round(a, 3), round(b, 3)] for a, b in merged if (b - a) >= min_clip]


def loudness_series(path):
    """Return list of (t, momentary_LUFS) from ffmpeg's ebur128 filter."""
    r = run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", path,
        "-af", "ebur128=metadata=1", "-f", "null", "-",
    ])
    series = []
    for m in re.finditer(r"t:\s*([\d.]+)\s+.*?M:\s*(-?[\d.]+|-inf)", r.stderr):
        t = float(m.group(1))
        val = m.group(2)
        if val == "-inf":
            continue
        series.append((t, float(val)))
    return series


def peak_moments(series, top_n):
    """Pick the loudest local peaks (candidate highlights / shorts / thumbnails)."""
    if not series:
        return []
    vals = sorted(v for _, v in series)
    median = vals[len(vals) // 2]
    loudest = max(v for _, v in series)
    thresh = median + (loudest - median) * 0.5
    peaks = []
    for i, (t, v) in enumerate(series):
        prev_v = series[i - 1][1] if i > 0 else v
        next_v = series[i + 1][1] if i + 1 < len(series) else v
        if v >= thresh and v >= prev_v and v >= next_v:
            peaks.append((t, v))
    peaks.sort(key=lambda p: p[1], reverse=True)
    # De-dup peaks within 5s of a stronger one.
    chosen = []
    for t, v in peaks:
        if all(abs(t - ct) > 5.0 for ct, _ in chosen):
            chosen.append((t, v))
        if len(chosen) >= top_n:
            break
    span = (loudest - median) or 1.0
    return [
        {"t": round(t, 2), "loudness_lufs": round(v, 1),
         "score": round(min(1.0, max(0.0, (v - median) / span)), 3)}
        for t, v in sorted(chosen)
    ]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", default="cutlist.json")
    ap.add_argument("--db", type=float, default=-35.0)
    ap.add_argument("--min-silence", type=float, default=0.6)
    ap.add_argument("--pad", type=float, default=0.15)
    ap.add_argument("--min-clip", type=float, default=0.4)
    ap.add_argument("--top-moments", type=int, default=12)
    a = ap.parse_args()

    require_bin("ffmpeg")
    import os
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")

    duration, fps = ffprobe_info(a.video)
    silences = detect_silences(a.video, a.db, a.min_silence)
    keep = keep_from_silences(silences, duration, a.pad, a.min_clip)
    moments = peak_moments(loudness_series(a.video), a.top_moments)

    kept = round(sum(b - a2 for a2, b in keep), 2)
    result = {
        "source": os.path.abspath(a.video),
        "duration": round(duration, 3),
        "fps": fps,
        "params": {"db": a.db, "min_silence": a.min_silence, "pad": a.pad, "min_clip": a.min_clip},
        "keep": keep,
        "silence_spans": len(silences),
        "kept_duration": kept,
        "removed_duration": round(duration - kept, 2),
        "loud_moments": moments,
    }
    import json
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    ok(out=os.path.abspath(a.out), duration=result["duration"], kept_duration=kept,
       removed_duration=result["removed_duration"], keep_segments=len(keep),
       loud_moments=len(moments))


if __name__ == "__main__":
    main()
