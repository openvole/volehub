"""Export a cutlist to an FCPXML timeline that DaVinci Resolve (free OR Studio) can import —
no scripting API required. Use this when Resolve can't be scripted (the free version): it writes
the silence-cut timeline, with an optional second-track overlay (facecam / reaction cam) cut in
sync, as a .fcpxml you import via **File > Import > Timeline**, then review and render by hand.

ffprobe is used only to read media length (falls back to the cutlist if unavailable). No Resolve.

Usage:
  python3 scripts/export_fcpxml.py --cutlist cutlist.json [--out timeline.fcpxml] [--name "Auto Cut"]
      [--overlay cam.mov] [--overlay-scale 0.25] [--overlay-corner bottom-left]
      [--overlay-margin 0.03] [--width 1920] [--height 1080]
"""
import argparse
import json
import math
import os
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
    try:
        r = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path])
        if r.returncode == 0:
            dur = float(json.loads(r.stdout or "{}").get("format", {}).get("duration", 0.0))
            if dur > 0:
                return int(round(dur * fps))
    except Exception:  # noqa: BLE001 — ffprobe optional here
        pass
    return fallback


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

    num, den = fps_rational(fps)
    frame_dur = f"{den}/{num}s"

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

    ov = a.overlay
    ov_frames = 0
    if ov:
        if not os.path.isfile(ov):
            die(f"overlay not found: {ov}")
        ov_frames = media_frames(ov, fps, total)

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
    if ov:
        res.append(
            f'<asset id="r3" name="{attr(os.path.basename(ov))}" start="0s" duration="{t(ov_frames)}" '
            f'hasVideo="1" format="r1" hasAudio="1" audioSources="1" audioChannels="2">'
            f'<media-rep kind="original-media" src="{attr(uri(ov))}"/></asset>')

    clips = []
    tl = 0  # cumulative timeline position, in frames
    for (i, o) in segs:
        length = o - i
        clip = [f'<asset-clip ref="r2" offset="{t(tl)}" name="cut" start="{t(i)}" '
                f'duration="{t(length)}" tcFormat="NDF">']
        if ov and i < ov_frames:
            ov_len = min(length, ov_frames - i)
            # A connected clip's offset is anchored at the parent's start, so offset == start aligns
            # it to the parent's left edge (both sources start together at 0).
            clip.append(
                f'<asset-clip ref="r3" lane="1" offset="{t(i)}" name="overlay" start="{t(i)}" '
                f'duration="{t(ov_len)}" tcFormat="NDF">'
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
       note=("import via File > Import > Timeline. The overlay comes in centered — set its Transform "
             "position once, then Paste Attributes (Transform) to the other overlay clips."))


if __name__ == "__main__":
    main()
