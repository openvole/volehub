"""Extract vertical 9:16 Shorts/Reels clips around the loudest moments.

No Resolve needed. Center-crops to 9:16 (1080x1920) with an optional punch-in zoom.
Pass --overlay to composite a second clip (facecam / reaction cam recorded alongside the
gameplay) into a corner, cut to the same moment — same generic overlay as the main timeline.

Usage:
  python3 scripts/shorts.py <video> [--cutlist cutlist.json] [--outdir shorts]
                            [--count 3] [--pre 6] [--post 12] [--zoom 1.15]
                            [--at 45.2 --at 300]   # explicit timestamps override cutlist
                            [--overlay cam.mp4] [--overlay-scale 0.30]
                            [--overlay-corner bottom-left] [--overlay-margin 0.03]
"""
import argparse
import os

from _common import die, ffprobe_info, ok, read_json, require_bin, run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--cutlist", default=None)
    ap.add_argument("--outdir", default="shorts")
    ap.add_argument("--count", type=int, default=3)
    ap.add_argument("--pre", type=float, default=6.0)
    ap.add_argument("--post", type=float, default=12.0)
    ap.add_argument("--zoom", type=float, default=1.15)
    ap.add_argument("--at", type=float, action="append", default=[])
    ap.add_argument("--overlay", default=None,
                    help="second clip (facecam) to composite in a corner, cut to the same moment")
    ap.add_argument("--overlay-scale", type=float, default=0.30,
                    help="overlay width as a fraction of the 1080px frame (Shorts read best ~0.3-0.4)")
    ap.add_argument("--overlay-corner", default="bottom-left",
                    choices=["bottom-left", "bottom-right", "top-left", "top-right"])
    ap.add_argument("--overlay-margin", type=float, default=0.03,
                    help="gap from the frame edge as a fraction of 1080px")
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    if a.overlay and not os.path.isfile(a.overlay):
        die(f"overlay not found: {a.overlay}")
    duration, _ = ffprobe_info(a.video)

    times = list(a.at)
    if not times and a.cutlist and os.path.isfile(a.cutlist):
        times = [m["t"] for m in read_json(a.cutlist).get("loud_moments", [])[: a.count]]
    if not times:
        die("no moments given — pass --at <t> or a --cutlist with loud_moments")

    os.makedirs(a.outdir, exist_ok=True)
    # Crop 9:16 from center, then scale to 1080x1920. Zoom tightens the crop for a punch-in.
    z = max(1.0, a.zoom)
    bg = (
        f"crop=ih*9/16/{z}:ih/{z}:(iw-ih*9/16/{z})/2:(ih-ih/{z})/2,"
        "scale=1080:1920,setsar=1"
    )

    ov = a.overlay
    if ov:
        # Facecam is start-aligned with the gameplay, so the same [start,end] window cuts both.
        # Scale to a fraction of the 1080px width (even height), pin to a corner with a pixel margin.
        ow = int(round(1080 * a.overlay_scale))
        ow -= ow % 2
        m = int(round(1080 * a.overlay_margin))
        corner = {
            "top-left": (f"{m}", f"{m}"),
            "top-right": (f"W-w-{m}", f"{m}"),
            "bottom-left": (f"{m}", f"H-h-{m}"),
            "bottom-right": (f"W-w-{m}", f"H-h-{m}"),
        }[a.overlay_corner]
        # setpts=PTS-STARTPTS zeroes each branch's start so a 30fps cam and 60fps gameplay align at
        # frame 0 (else the cam pops in a few frames late). eof_action=pass: if the facecam runs
        # short, the tail stays gameplay-only instead of erroring.
        filt = (f"[0:v]{bg},setpts=PTS-STARTPTS[base];"
                f"[1:v]scale={ow}:-2,setpts=PTS-STARTPTS[cam];"
                f"[base][cam]overlay=x={corner[0]}:y={corner[1]}:eof_action=pass[v]")

    outputs = []
    for i, t in enumerate(sorted(times)):
        start = max(0.0, t - a.pre)
        end = min(duration, t + a.post)
        out = os.path.join(a.outdir, f"short_{i:02d}_{t:.0f}s.mp4")
        if ov:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", str(start), "-to", str(end), "-i", a.video,
                "-ss", str(start), "-to", str(end), "-i", ov,
                "-filter_complex", filt, "-map", "[v]", "-map", "0:a?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "160k", out,
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", str(start), "-to", str(end), "-i", a.video,
                "-vf", bg, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "160k", out,
            ]
        r = run(cmd)
        if r.returncode == 0 and os.path.isfile(out):
            outputs.append({"t": t, "start": round(start, 2), "end": round(end, 2),
                            "path": os.path.abspath(out)})
        else:
            outputs.append({"t": t, "error": r.stderr.strip()[-200:]})
    made = [o for o in outputs if "path" in o]
    if not made:
        die("no shorts were produced", detail=outputs)
    ok(outdir=os.path.abspath(a.outdir), shorts=outputs, count=len(made),
       size="1080x1920", overlay=bool(ov))


if __name__ == "__main__":
    main()
