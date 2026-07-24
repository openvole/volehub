"""Analyze a video: detect silent spans → keep-list, and loudness peaks → highlight moments.

No DaVinci Resolve needed (pure ffmpeg). Writes a cutlist.json the other scripts consume.

Two-track gaming mode: OBS-style recordings often carry the mic and the game as separate
audio streams. Passing --mic-stream/--game-stream cuts only where the mic is silent AND the
game is idle — speech OR in-game action both keep the segment, so a loud fight without
commentary no longer gets chopped. The game track is judged against its own loudness
baseline ("action"), not silencedetect — game audio is almost never literally silent.

Usage:
  python3 scripts/analyze.py <video> [--out cutlist.json] [--db -35] [--min-silence 0.6]
                             [--pad 0.15] [--min-clip 0.4] [--top-moments 12]
                             [--mic-stream N --game-stream M] [--action-sense 0.35]
"""
import argparse
import json
import re

from _common import die, ffprobe_info, ok, require_bin, run


def audio_streams(path):
    """List audio streams: [{index, title, channels}] (index is the 0-based a:N position)."""
    r = run([
        "ffprobe", "-v", "error", "-select_streams", "a",
        "-show_entries", "stream=index,channels:stream_tags=title,handler_name",
        "-of", "json", path,
    ])
    if r.returncode != 0:
        die(f"ffprobe failed listing audio streams: {r.stderr.strip()[:300]}")
    streams = json.loads(r.stdout or "{}").get("streams", [])
    out = []
    for pos, s in enumerate(streams):
        tags = s.get("tags", {}) or {}
        out.append({"index": pos, "title": tags.get("title") or tags.get("handler_name") or "",
                    "channels": s.get("channels", 0)})
    return out


def detect_silences(path, db, min_silence, stream=None):
    """Return list of (start, end) silent spans via ffmpeg silencedetect.
    stream: 0-based audio stream index (None = ffmpeg's default audio pick)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", path]
    if stream is not None:
        cmd += ["-map", f"0:a:{stream}"]
    cmd += ["-af", f"silencedetect=noise={db}dB:d={min_silence}", "-f", "null", "-"]
    r = run(cmd)
    log = r.stderr  # silencedetect writes to stderr
    starts = [float(m) for m in re.findall(r"silence_start:\s*(-?[\d.]+)", log)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*(-?[\d.]+)", log)]
    spans = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else None
        spans.append((max(0.0, s), e))
    return spans


def action_spans(series, sense, min_span=0.3, merge_gap=0.5):
    """Spans where a track is loud vs its own baseline — 'something is happening'.
    sense 0..1: fraction of the median→peak range that counts as action (lower = more
    sensitive). Returns [(start, end)]."""
    if not series:
        return []
    vals = sorted(v for _, v in series)
    median = vals[len(vals) // 2]
    loudest = max(vals)
    if loudest <= median:
        return []
    thresh = median + (loudest - median) * sense
    spans = []
    for t, v in series:
        if v < thresh:
            continue
        if spans and t - spans[-1][1] <= merge_gap:
            spans[-1][1] = t
        else:
            spans.append([t, t])
    # A single ebur128 sample is ~100ms; give point-spans that width.
    return [(s, max(e, s + 0.1)) for s, e in spans if max(e, s + 0.1) - s >= min_span]


def subtract_spans(cuts, protect):
    """Remove protected (action) intervals from candidate cut spans."""
    result = []
    for s, e in cuts:
        pieces = [[s, e]]
        for ps, pe in protect:
            nxt = []
            for a, b in pieces:
                if pe <= a or ps >= b:      # no overlap
                    nxt.append([a, b])
                    continue
                if ps > a:
                    nxt.append([a, ps])
                if pe < b:
                    nxt.append([pe, b])
            pieces = nxt
        result.extend((a, b) for a, b in pieces if b - a > 0.01)
    return result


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


def loudness_series(path, stream=None):
    """Return list of (t, momentary_LUFS) from ffmpeg's ebur128 filter.
    stream: 0-based audio stream index (None = ffmpeg's default audio pick).

    Reads the per-frame values via ametadata=print on stdout — ffmpeg 8 stopped
    emitting ebur128 frame lines to stderr at the default loglevel, so parsing the
    filter log broke silently. The metadata print format is stable across versions."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", path]
    if stream is not None:
        cmd += ["-map", f"0:a:{stream}"]
    cmd += ["-af", "ebur128=metadata=1,ametadata=mode=print:key=lavfi.r128.M:file=-",
            "-f", "null", "-"]
    r = run(cmd)
    series = []
    t = None
    for line in (r.stdout or "").splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.match(r"lavfi\.r128\.M=(-?[\d.]+|-inf|nan)", line)
        if m and t is not None and m.group(1) not in ("-inf", "nan"):
            series.append((t, float(m.group(1))))
    return series


def peak_moments(series, top_n, source=None):
    """Pick the loudest local peaks (candidate highlights / shorts / thumbnails).
    source labels where a peak came from ('mic' = reaction, 'game' = action)."""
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
         "score": round(min(1.0, max(0.0, (v - median) / span)), 3),
         **({"source": source} if source else {})}
        for t, v in sorted(chosen)
    ]


def merge_moments(mic_moments, game_moments, top_n):
    """Union mic + game peaks, best score wins within 5s, capped at top_n."""
    merged = []
    for m in sorted(mic_moments + game_moments, key=lambda x: x["score"], reverse=True):
        if all(abs(m["t"] - o["t"]) > 5.0 for o in merged):
            merged.append(m)
        if len(merged) >= top_n:
            break
    return sorted(merged, key=lambda x: x["t"])


def pick_streams(streams, mic_arg, game_arg):
    """Resolve mic/game stream indices: explicit flags win; else match OBS-style
    stream titles. Dies with the stream listing when it can't decide."""
    if mic_arg is not None and game_arg is not None:
        return mic_arg, game_arg
    mic = game = None
    for s in streams:
        title = (s["title"] or "").lower()
        if mic is None and re.search(r"mic|voice|aux|comment", title):
            mic = s["index"]
        elif game is None and re.search(r"game|desktop|system", title):
            game = s["index"]
    if mic_arg is not None:
        mic = mic_arg
    if game_arg is not None:
        game = game_arg
    if mic is None or game is None or mic == game:
        die("cannot tell mic from game stream — pass --mic-stream N --game-stream M",
            audio_streams=streams)
    return mic, game


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out", default="cutlist.json")
    ap.add_argument("--db", type=float, default=-35.0)
    ap.add_argument("--min-silence", type=float, default=0.6)
    ap.add_argument("--pad", type=float, default=0.15)
    ap.add_argument("--min-clip", type=float, default=0.4)
    ap.add_argument("--top-moments", type=int, default=12)
    ap.add_argument("--mic-stream", type=int, default=None,
                    help="0-based audio stream index of the commentary mic")
    ap.add_argument("--game-stream", type=int, default=None,
                    help="0-based audio stream index of the game/desktop audio")
    ap.add_argument("--action-sense", type=float, default=0.35,
                    help="game-action sensitivity 0..1 — fraction of the game track's "
                         "median→peak loudness range that protects a span from cutting "
                         "(lower keeps more game action)")
    a = ap.parse_args()

    require_bin("ffmpeg")
    import os
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")

    duration, fps = ffprobe_info(a.video)
    streams = audio_streams(a.video)
    two_track = a.mic_stream is not None or a.game_stream is not None or (
        len(streams) >= 2 and any(
            re.search(r"mic|voice|aux|comment", (s["title"] or "").lower()) for s in streams))

    # Multiple audio streams but nothing to tell them apart (mp4/mov often drop
    # titles) — don't silently fall back to single-track and eat game action:
    # surface the streams so the caller re-runs with explicit --mic/--game-stream.
    warning = None
    if not two_track and len(streams) >= 2:
        warning = ("multiple audio streams but none titled like a mic — analyzed the "
                   "default stream only; pass --mic-stream/--game-stream for two-track cuts")

    if two_track:
        mic, game = pick_streams(streams, a.mic_stream, a.game_stream)
        # Cut only where the mic is silent AND the game is idle: speech keeps, action keeps.
        mic_silences = detect_silences(a.video, a.db, a.min_silence, stream=mic)
        game_series = loudness_series(a.video, stream=game)
        protect = action_spans(game_series, a.action_sense)
        cuts = [(s, e if e is not None else duration) for s, e in mic_silences]
        cuts = [(s, e) for s, e in subtract_spans(cuts, protect) if e - s >= a.min_silence]
        silences = cuts
        mic_moments = peak_moments(loudness_series(a.video, stream=mic), a.top_moments, "mic")
        game_moments = peak_moments(game_series, a.top_moments, "game")
        moments = merge_moments(mic_moments, game_moments, a.top_moments)
    else:
        silences = detect_silences(a.video, a.db, a.min_silence)
        moments = peak_moments(loudness_series(a.video), a.top_moments)
        protect = []

    keep = keep_from_silences(silences, duration, a.pad, a.min_clip)

    kept = round(sum(b - a2 for a2, b in keep), 2)
    result = {
        "source": os.path.abspath(a.video),
        "duration": round(duration, 3),
        "fps": fps,
        "params": {"db": a.db, "min_silence": a.min_silence, "pad": a.pad, "min_clip": a.min_clip,
                   **({"mic_stream": a.mic_stream, "game_stream": a.game_stream,
                       "action_sense": a.action_sense} if two_track else {})},
        "two_track": two_track,
        **({"warning": warning, "audio_streams": streams} if warning else {}),
        "keep": keep,
        "silence_spans": len(silences),
        **({"game_action_spans": len(protect)} if two_track else {}),
        "kept_duration": kept,
        "removed_duration": round(duration - kept, 2),
        "loud_moments": moments,
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    ok(out=os.path.abspath(a.out), duration=result["duration"], kept_duration=kept,
       removed_duration=result["removed_duration"], keep_segments=len(keep),
       loud_moments=len(moments), two_track=two_track,
       **({"game_action_spans": len(protect)} if two_track else {}),
       **({"warning": warning, "audio_streams": streams} if warning else {}))


if __name__ == "__main__":
    main()
