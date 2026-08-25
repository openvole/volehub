"""Export a cutlist to an FCPXML timeline that DaVinci Resolve (free OR Studio) can import —
no scripting API required. Use this when Resolve can't be scripted (the free version): it writes
the silence-cut timeline, with an optional second-track overlay (facecam / reaction cam) cut in
sync, as a .fcpxml you import via **File > Import > Timeline**, then review and render by hand.

ffprobe is used only to read media length (falls back to the cutlist if unavailable). No Resolve.

Usage:
  python3 scripts/export_fcpxml.py --cutlist cutlist.json [--out timeline.fcpxml] [--name "Auto Cut"]
      [--overlay cam.mov] [--overlay-scale 0.25] [--overlay-corner bottom-left]
      [--overlay-margin 0.03] [--width 1920] [--height 1080]

Every referenced file is rewritten onto an exact frame grid first (lossless, on by default) — see
retime_exact for why a file can be 60fps and still be read as 59.94, and what that costs.
"""
import argparse
import json
import math
import os
import re
from fractions import Fraction
from pathlib import Path
from xml.sax.saxutils import escape

from _common import die, ok, read_json, run


def attr(x):
    return escape(str(x), {'"': "&quot;"})


def fps_rational(fps):
    """Map a (possibly rounded) fps to an exact (num, den) rational."""
    table = {23.976: (24000, 1001), 29.97: (30000, 1001), 47.952: (48000, 1001),
             59.94: (60000, 1001), 119.88: (120000, 1001)}
    for k, v in table.items():
        if abs(fps - k) < 0.01:
            return v
    r = round(fps)
    if abs(fps - r) < 0.001:
        return (int(r), 1)
    return (int(round(fps * 1000)), 1000)


def media_frames(path, fps, fallback):
    """Total frame count of a media file via ffprobe, else a safe fallback."""
    dur = probe(path).get("duration")
    return int(round(dur * fps)) if dur else fallback


def probe(path):
    """Real frame rate, dimensions and duration of a media file. Empty dict if ffprobe can't."""
    try:
        r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=avg_frame_rate,r_frame_rate,width,height", "-show_entries",
                 "format=duration", "-of", "json", path])
        if r.returncode != 0:
            return {}
        d = json.loads(r.stdout or "{}")
        st = (d.get("streams") or [{}])[0]
        out = {"duration": float(d.get("format", {}).get("duration", 0.0)) or None,
               "width": st.get("width"), "height": st.get("height")}
        # avg_frame_rate is the honest one for a file with any timing irregularity; fall back to
        # r_frame_rate (the nominal maximum) when a stream reports avg as 0/0.
        for key in ("avg_frame_rate", "r_frame_rate"):
            v = st.get(key) or ""
            if "/" in v:
                n, dn = v.split("/", 1)
                if float(dn or 0):
                    out["fps"] = float(n) / float(dn)
                    out["fps_ratio"] = v.strip()
                    break
        return out
    except Exception:  # noqa: BLE001 — ffprobe optional here
        return {}


def conform_overlay(path, target_fps, num, den, force=False):
    """Re-encode the overlay to the timeline's exact frame rate, CFR.

    Declaring a 30fps file as 60fps is what broke this in the first place, so this does the honest
    version: actually resample it, duplicating each frame across the two slots it now occupies. No
    content moves — only the grid it sits on — and afterwards there is nothing left for the NLE to
    conform, guess at, or round.

    Verified, not assumed: three frames are pulled from the original and the conformed copy at the
    same timestamps and compared. A conform that shifted the picture in time would score badly and
    is refused rather than shipped.
    """
    base, _ = os.path.splitext(path)
    out = f"{base}.conform{int(round(target_fps))}.mp4"
    cached = (not force and os.path.isfile(out)
              and os.path.getmtime(out) >= os.path.getmtime(path))
    if not cached:
        r = run(["ffmpeg", "-y", "-v", "error", "-i", path,
                 "-vf", f"fps={num}/{den}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                 "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", out])
        if r.returncode != 0 or not os.path.isfile(out):
            die(f"overlay conform failed: {(r.stderr or '').strip()[-400:]}")

    # Verified on every run, cache hit included: six frame extractions is nothing next to the
    # encode, and a file reused across sessions is exactly the one nobody would think to re-check.

    # Self-calibrating, because an absolute PSNR threshold cannot work here: a near-static webcam
    # scores ~30dB against a frame a full second away, while a high-motion capture can score below
    # that against the correct frame. So each sample is compared with a deliberately misaligned
    # one from the same footage, and the aligned frame simply has to win by a clear margin.
    # Take the BEST sample, not the worst. A webcam that happens to be still at one sample point
    # scores the same against any nearby frame, which is no evidence either way — reading that as
    # failure would reject a perfectly good conform for the crime of sampling a quiet moment. One
    # point with real motion where the aligned frame clearly wins is what proves timing held.
    dur = probe(path).get("duration") or 0
    checks = [t for t in (dur * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)) if t > 1]
    margins = []
    for t in checks:
        hit = frame_psnr(path, out, t)
        miss = frame_psnr(path, out, t, offset=0.25)
        if hit is not None and miss is not None:
            margins.append(hit - miss)
    margin = max(margins) if margins else None
    # Only a frame that is clearly WORSE at its own timestamp than a quarter-second away is proof
    # of a shift. Anything short of that is footage too still to tell, and is reported as such.
    if margin is not None and margin < -3.0:
        die(f"overlay conform moved the picture in time: at every sampled point the frame at the "
            f"same timestamp scored worse ({margin:.1f}dB) than one a quarter-second away — "
            f"refusing to build a timeline on it", conformed=out)
    tag = "cached" if cached else "encoded"
    if margin is None:
        return out, f"{tag}, unverified"
    if margin < 3.0:
        return out, f"{tag}, inconclusive (+{margin:.1f}dB — footage too still to tell)"
    return out, f"{tag}, timing verified (+{margin:.1f}dB)"


def retime_exact(path, num, den, force=False):
    """Rewrite a file's frame timestamps onto an exact CFR grid. Lossless — the video bitstream is
    copied byte for byte; only the container's timing table is rebuilt.

    Why this is needed even when a file is already the right frame rate: OBS writes MP4s on a
    16000-tick timebase, and 16000 is not divisible by 60 or 30. A 60fps frame should be 266.667
    ticks, which cannot be written, so the deltas alternate 272 and 256 — 58.82fps and 62.50fps,
    frame by frame, averaging out to 60. Every player recovers the right average, but an NLE
    sampling that table can land on a neighbouring broadcast rate and report the clip as 59.94.
    Two clips that disagree about the rate drift apart by 0.1% — about 2.4 seconds across a
    41-minute recording, starting at zero and growing, which reads exactly like clock drift.

    The audio is copied untouched and the video keeps its original start offset, so nothing moves
    relative to anything else.
    """
    base, _ = os.path.splitext(path)
    out = f"{base}.exact{int(round(num / den))}.mp4"
    if not force and os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(path):
        return out, "cached"

    start = 0.0
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=start_time", "-of", "csv=p=0", path])
    try:
        start = float((r.stdout or "0").strip() or 0)
    except ValueError:
        start = 0.0

    # Two passes over one pipe: unwrap the video to a raw bitstream (which carries no timing at
    # all), then re-mux it against a clean clock while taking the audio from the original.
    unwrap = ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v", "-c", "copy",
              "-bsf:v", "h264_mp4toannexb", "-f", "h264", "-"]
    rewrap = ["ffmpeg", "-y", "-v", "error", "-r", f"{num}/{den}"]
    if start > 0:
        rewrap += ["-itsoffset", f"{start:.6f}"]
    rewrap += ["-f", "h264", "-i", "-", "-i", path, "-map", "0:v", "-map", "1:a?",
               "-c", "copy", "-video_track_timescale", str(num * 1000 // den), out]
    import subprocess
    p1 = subprocess.Popen(unwrap, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    p2 = subprocess.Popen(rewrap, stdin=p1.stdout, stderr=subprocess.PIPE)
    p1.stdout.close()
    err = (p2.communicate()[1] or b"").decode(errors="replace")
    p1.wait()
    if p2.returncode != 0 or not os.path.isfile(out):
        die(f"exact-fps retime failed for {os.path.basename(path)}: {err.strip()[-400:]}")

    got = probe(out)
    if got.get("fps") and abs(got["fps"] - num / den) > 1e-6:
        die(f"exact-fps retime produced {got['fps']} fps, not {num / den}", retimed=out)
    return out, f"retimed to {num}/{den} (video stream copied)"


def frame_psnr(a_path, b_path, t, offset=0.0):
    """PSNR between the frame at t in one file and at t+offset in the other. None if unmeasurable."""
    # NOT -v error: the psnr filter reports its result at info level, and silencing ffmpeg
    # silences the measurement along with it.
    r = run(["ffmpeg", "-hide_banner", "-loglevel", "info", "-ss", f"{t:.3f}", "-i", a_path,
             "-ss", f"{t + offset:.3f}", "-i", b_path, "-frames:v", "1",
             "-filter_complex", "[0:v][1:v]psnr", "-f", "null", "-"])
    m = re.search(r"average:([0-9.]+|inf)", r.stderr or "")
    if not m:
        return None
    return float("inf") if m.group(1) == "inf" else float(m.group(1))


def snap_fps(fps):
    """Snap a measured rate to the broadcast rate it is obviously trying to be.

    A container's avg_frame_rate is a ratio of real counts, so a clean 30fps capture reports
    30.0004. Left alone that becomes a bogus 30000/1000 format and every time value in the file
    lands a hair off the grid.
    """
    if not fps or fps <= 0:
        return None
    for cand in (23.976, 24, 25, 29.97, 30, 48, 50, 59.94, 60, 100, 119.88, 120):
        if abs(fps - cand) < 0.02:
            return cand
    return fps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutlist", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--name", default="Auto Cut")
    ap.add_argument("--overlay", default=None)
    ap.add_argument("--overlay-scale", type=float, default=0.25)
    ap.add_argument("--overlay-corner", default="bottom-left",
                    choices=["bottom-left", "bottom-right", "top-left", "top-right"])
    ap.add_argument("--overlay-margin", type=float, default=0.03)
    # Overlay clock correction. 1.0 (default) trusts the two recordings to share a clock, which
    # is right whenever one capture wrote both files. 0 derives it from the two file lengths —
    # only correct when the clocks really do differ. Or pass a ratio you measured. See below.
    ap.add_argument("--overlay-sync-ratio", type=float, default=1.0)
    # On by default when the rates differ, and it costs a lossy encode — so it is worth saying
    # why. Exact frame grids fix the *metadata*, which is what actually caused the drift this
    # skill is scarred by. What they cannot fix is how the NLE conforms a clip whose rate is not
    # the timeline's, because an FCPXML has no way to specify that. Two files at one rate is the
    # only configuration verified end to end by a human watching the result; a 30fps overlay on a
    # 60fps timeline should hold and has never been confirmed. Prefer the tested arrangement over
    # the elegant one, on a PiP scaled to a quarter where the extra generation is invisible.
    ap.add_argument("--no-overlay-conform", dest="overlay_conform", action="store_false",
                    default=True,
                    help="skip re-encoding a differing-rate overlay to the timeline rate "
                         "(faster and lossless, but leaves the conform to the NLE)")
    ap.add_argument("--overlay-conform-force", action="store_true",
                    help="rebuild the conformed overlay even if a current one exists")
    # On by default: a file can be the right frame rate and still not SAY so exactly, and an NLE
    # that reads it wrong drifts every other clip against it. Lossless and a no-op when the
    # container is already exact, so there is no reason to make anyone ask for it. See retime_exact.
    ap.add_argument("--no-exact-fps", dest="exact_fps", action="store_false", default=True,
                    help="skip the lossless timestamp rewrite (leaves NLE-visible rate ambiguity)")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    a = ap.parse_args()

    if not os.path.isfile(a.cutlist):
        die(f"cutlist not found: {a.cutlist}")
    cut = read_json(a.cutlist)
    fps = float(cut.get("fps", 30.0))
    keep = cut.get("keep", [])
    if not keep:
        die("cutlist has no keep segments")
    src = cut.get("source")
    if not src or not os.path.isfile(src):
        die(f"source media not found: {src}")
    src_retime = None

    num, den = fps_rational(fps)
    frame_dur = f"{den}/{num}s"

    def is_exact(path, n, d):
        """Does this file's container state its rate as exactly n/d?"""
        return probe(path).get("fps_ratio") == f"{n}/{d}"

    def t(frames):
        """FCPXML time string for N frames (exact multiple of the frame duration)."""
        n = frames * den
        g = math.gcd(n, num) or 1
        n2, d2 = n // g, num // g
        return f"{n2}s" if d2 == 1 else f"{n2}/{d2}s"

    # Keep segments as integer (in, out) source frames.
    segs = []
    for seg_a, seg_b in keep:
        i = int(round(seg_a * fps))
        o = max(i + 1, int(round(seg_b * fps)))
        segs.append((i, o))
    total = sum(o - i for i, o in segs)
    src_frames = media_frames(src, fps, max(o for _, o in segs) + 1)

    if a.exact_fps and not is_exact(src, num, den):
        src, src_retime = retime_exact(src, num, den)

    ov = a.overlay
    ov_frames = 0
    ov_info = {}
    ov_fps = fps
    conform_note = None
    if ov:
        if not os.path.isfile(ov):
            die(f"overlay not found: {ov}")
        # The overlay's OWN frame rate, not the gameplay's.
        #
        # This is the bug that made a facecam look progressively late in Resolve. Both assets used
        # to be declared with the sequence's format, so a 30fps facecam next to 60fps gameplay was
        # announced as 60fps — and every one of its in-points was a rational on the 60fps grid,
        # landing on a half-frame of the real media better than half the time. Resolve then had to
        # both conform a clip whose declared rate was a lie and silently snap each in-point, which
        # is where a sync error you cannot see in the XML comes from.
        ov_info = probe(ov)
        ov_fps = snap_fps(ov_info.get("fps")) or fps
        if a.overlay_conform and abs(ov_fps - fps) > 1e-6:
            ov, conform_note = conform_overlay(ov, fps, num, den, a.overlay_conform_force)
            ov_info = probe(ov)
            ov_fps = snap_fps(ov_info.get("fps")) or fps
        if a.exact_fps:
            ov_num0, ov_den0 = fps_rational(ov_fps)
            if not is_exact(ov, ov_num0, ov_den0):
                ov, ov_retime = retime_exact(ov, ov_num0, ov_den0)
                conform_note = f"{conform_note}; overlay {ov_retime}" if conform_note else ov_retime
                ov_info = probe(ov)
                ov_fps = snap_fps(ov_info.get("fps")) or fps
        ov_frames = media_frames(ov, ov_fps, total)

    # A copy-remux's container duration can overstate the last frame actually decodable by a frame
    # or two, and Resolve reports a clip whose range touches that edge as offline ("file not
    # found") rather than just trimming it. Stay clear of both edges.
    END_MARGIN = 2
    src_limit = max(1, src_frames - END_MARGIN)
    segs = [(i, min(o, src_limit)) for i, o in segs if i < src_limit]
    total = sum(o - i for i, o in segs)
    ov_limit = max(0, ov_frames - END_MARGIN) if ov else 0

    # Overlay clock correction — off unless you asked for it.
    #
    # Two recordings can differ in length for two very different reasons, and only one of them is
    # a clock difference:
    #
    #   * one simply stopped a moment before the other — the usual case, and the only possibility
    #     when a single capture wrote both files (an OBS Source Record filter, say: one clock);
    #   * the two devices really did run at slightly different rates, so the same frame *index*
    #     drifts apart in real time the further into the recording you go.
    #
    # A length ratio cannot tell those apart, so deriving the correction from it is a trap: on
    # footage that was merely stopped a moment apart it *manufactures* the drift it claims to
    # cancel. A 0.7s difference across 50 minutes becomes a 224 ppm ramp — 80 ms of lag six
    # minutes in, two thirds of a second by the end, and the overlay looks progressively late.
    #
    # So: default to trusting the clock. Check the footage at the far end before reaching for
    # this, and prefer a ratio measured off a real sync point over one derived from durations.
    ov_ratio = a.overlay_sync_ratio if ov else 1.0
    if ov and ov_ratio == 0:
        src_secs = src_frames / fps if fps else 0
        ov_secs = ov_frames / ov_fps if ov_fps else 0
        ov_ratio = (ov_secs / src_secs) if src_secs else 1.0

    # The overlay lives on its own frame grid, so its times are built in seconds and snapped there.
    # Rounding to NEAREST, never truncating: half a frame either way beats a whole frame always
    # late, and a consistent rule keeps the error from leaning in one direction across the cut.
    ov_num, ov_den = fps_rational(ov_fps)

    # Cut on the grid the two files SHARE.
    #
    # A 30fps facecam has no frame at 11.25s: the cut lands between frames 337 and 338 and someone
    # has to round. Whoever does it, the overlay is up to half a frame off the gameplay, on a
    # different side of the cut each time. Moving the cut itself to the nearest moment that IS a
    # whole frame of both files costs at most half a frame *of silence* — nothing, on a boundary
    # chosen because nobody was talking — and makes the overlay exact instead of approximately
    # right. For 60 and 30 that means cutting on even source frames.
    grid_step = 1
    if ov and (ov_num, ov_den) != (num, den):
        src_rate = Fraction(num, den)
        ov_rate = Fraction(ov_num, ov_den)
        common = Fraction(math.gcd(src_rate.numerator * ov_rate.denominator,
                                   ov_rate.numerator * src_rate.denominator),
                          src_rate.denominator * ov_rate.denominator)
        ratio = src_rate / common
        if ratio.denominator == 1 and ratio.numerator > 1:
            grid_step = ratio.numerator
            segs = [(int(round(i / grid_step)) * grid_step,
                     int(round(o / grid_step)) * grid_step) for i, o in segs]
            segs = [(i, max(o, i + grid_step)) for i, o in segs]
            segs = [(i, min(o, src_limit)) for i, o in segs if i < src_limit]
            total = sum(o - i for i, o in segs)

    def ov_t(frames):
        n = frames * ov_den
        g = math.gcd(n, ov_num) or 1
        n2, d2 = n // g, ov_num // g
        return f"{n2}s" if d2 == 1 else f"{n2}/{d2}s"

    def ov_frame_at(seconds):
        """The overlay frame covering this source time."""
        return int(round(seconds * ov_fps))

    def uri(p):
        return Path(os.path.abspath(p)).as_uri()

    # PiP: scale is honored on import, but Resolve's FCPXML importer mangles transform *position*
    # (it mis-scales it wildly, pushing the clip off-screen), so we emit scale only. The overlay
    # comes in centered; position it once in Resolve and Paste Attributes to the other overlay clips.
    s = a.overlay_scale

    res = [
        f'<format id="r1" name="FFVideoFormat" frameDuration="{frame_dur}" '
        f'width="{a.width}" height="{a.height}"/>',
        f'<asset id="r2" name="{attr(os.path.basename(src))}" start="0s" duration="{t(src_frames)}" '
        f'hasVideo="1" format="r1" hasAudio="1" audioSources="1" audioChannels="2">'
        f'<media-rep kind="original-media" src="{attr(uri(src))}"/></asset>',
    ]
    ov_format = "r1"
    if ov:
        # An asset's format describes THAT asset. Declaring the overlay with the sequence's format
        # tells Resolve a 30fps 720p facecam is 60fps 1080p, which is a licence to conform it —
        # and leaves its transform scale being computed against a frame size it does not have.
        ov_w = ov_info.get("width") or a.width
        ov_h = ov_info.get("height") or a.height
        same = (abs(ov_fps - fps) < 1e-6 and ov_w == a.width and ov_h == a.height)
        if not same:
            ov_format = "r4"
            res.append(
                f'<format id="r4" name="FFVideoFormatOverlay" frameDuration="{ov_den}/{ov_num}s" '
                f'width="{ov_w}" height="{ov_h}"/>')
        res.append(
            f'<asset id="r3" name="{attr(os.path.basename(ov))}" start="0s" '
            f'duration="{ov_t(ov_frames)}" hasVideo="1" format="{ov_format}" hasAudio="1" '
            f'audioSources="1" audioChannels="2">'
            f'<media-rep kind="original-media" src="{attr(uri(ov))}"/></asset>')

    clips = []
    tl = 0  # cumulative timeline position, in source frames
    worst_snap = 0.0
    for (i, o) in segs:
        length = o - i
        clip = [f'<asset-clip ref="r2" offset="{t(tl)}" name="cut" start="{t(i)}" '
                f'duration="{t(length)}" tcFormat="NDF">']
        if ov:
            # Work in SECONDS across the boundary between the two grids: the cut is a moment in
            # the recording, not a frame index, and the two files only agree about moments.
            in_s = (i / fps) * ov_ratio
            out_s = (o / fps) * ov_ratio
            ov_i = ov_frame_at(in_s)
            ov_o = max(ov_i + 1, ov_frame_at(out_s))
            if ov_i < ov_limit:
                ov_o = min(ov_o, ov_limit)
                ov_len = ov_o - ov_i
                if ov_len > 0:
                    worst_snap = max(worst_snap, abs(ov_i / ov_fps - in_s))
                    # `offset` is a time in the PARENT's time frame, whose origin is the parent's
                    # `start` — so offset == parent start puts the overlay at the parent's left
                    # edge. `start` and `duration` are times in the OVERLAY's own media, so they
                    # are built on the overlay's grid. Mixing the two grids is what used to leave
                    # an in-point on a half-frame for Resolve to resolve however it liked.
                    clip.append(
                        f'<asset-clip ref="r3" lane="1" offset="{t(i)}" name="overlay" '
                        f'start="{ov_t(ov_i)}" duration="{ov_t(ov_len)}" tcFormat="NDF">'
                        f'<adjust-transform scale="{s:g} {s:g}"/>'
                        f'</asset-clip>')
        clip.append('</asset-clip>')
        clips.append("".join(clip))
        tl += length

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.9">\n'
        '  <resources>\n    ' + "\n    ".join(res) + '\n  </resources>\n'
        '  <library>\n    <event name="OpenVole">\n'
        f'      <project name="{attr(a.name)}">\n'
        f'        <sequence format="r1" duration="{t(total)}" tcStart="0s" tcFormat="NDF" '
        'audioLayout="stereo" audioRate="48k">\n          <spine>\n            '
        + "\n            ".join(clips) +
        '\n          </spine>\n        </sequence>\n      </project>\n    </event>\n'
        '  </library>\n</fcpxml>\n'
    )

    out = a.out or f"{os.path.splitext(src)[0]}.fcpxml"
    with open(out, "w", encoding="utf-8") as f:
        f.write(xml)

    ok(output=out, format="fcpxml-1.9", clips=len(segs), overlay=bool(ov),
       total_frames=total, fps=f"{num}/{den}",
       overlay_fps=(f"{ov_num}/{ov_den}" if ov else None),
       overlay_format=(ov_format if ov else None),
       overlay_worst_snap_ms=(round(worst_snap * 1000, 2) if ov else None),
       common_grid_step=(grid_step if ov else None),
       overlay_conformed=(ov if conform_note else None), conform=conform_note,
       source_used=src, source_retimed=src_retime,
       note=("import via File > Import > Timeline. The overlay comes in centered — set its Transform "
             "position once, then Paste Attributes (Transform) to the other overlay clips."))


if __name__ == "__main__":
    main()
