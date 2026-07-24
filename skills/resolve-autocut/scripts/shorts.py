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
                            [--captions captions/<stem>.json]  # burned big word captions
                            [--caption-size 96] [--caption-pos 0.70]

Moments come from the cutlist's loud_moments picked by SCORE (best first), then cut in
chronological order. --captions takes a whisper JSON with word timestamps (transcribe.py
--words; on two-track sources transcribe the MIC stream) and burns big, centered,
word-by-word subtitles — the vertical-video style — sized/positioned by --caption-size
and --caption-pos (fraction of frame height where the text baseline sits).
"""
import argparse
import os

from _common import die, ffprobe_info, ok, read_json, require_bin, run


def caption_chunks(words, start, end):
    """Group transcript words inside [start,end] into short display chunks
    (≤3 words, broken on speech gaps), times shifted to be clip-relative."""
    inside = [w for w in words if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    chunks, cur = [], []
    for w in inside:
        if cur and (len(cur) >= 3 or w["start"] - cur[-1]["end"] > 0.6
                    or w["end"] - cur[0]["start"] > 1.6):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    out = []
    for ch in chunks:
        t0 = max(0.0, ch[0]["start"] - start)
        t1 = max(t0 + 0.15, ch[-1]["end"] - start)
        text = " ".join(w["text"].strip() for w in ch).upper()
        out.append((t0, t1, text))
    return out


FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def render_caption_pngs(chunks, outdir, base, size):
    """Render each caption chunk to a transparent PNG (white bold text, black stroke).

    Composited with ffmpeg's plain `overlay` filter — slim ffmpeg builds (e.g. current
    Homebrew bottles) ship without ass/subtitles/drawtext, so burning text as images is
    the only path that works everywhere. Returns [(png_path, t0, t1)]."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        die("caption rendering needs Pillow (python3 -m pip install pillow) — "
            "this ffmpeg build has no text filters (ass/subtitles/drawtext)")
    font_path = next((p for p in FONT_CANDIDATES if os.path.isfile(p)), None)
    probe = ImageDraw.Draw(Image.new("RGBA", (4, 4)))
    out = []
    for j, (t0, t1, text) in enumerate(chunks):
        s = size
        while True:
            stroke = max(4, s // 12)
            font = ImageFont.truetype(font_path, s) if font_path else ImageFont.load_default()
            box = probe.textbbox((0, 0), text, font=font, stroke_width=stroke)
            w, h = box[2] - box[0], box[3] - box[1]
            if w <= 1000 or s <= 40 or not font_path:
                break
            s = int(s * 0.9)  # too wide for the 1080 frame — shrink until it fits
        img = Image.new("RGBA", (w + 2 * stroke + 8, h + 2 * stroke + 8), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.text((stroke + 4 - box[0], stroke + 4 - box[1]), text, font=font,
               fill=(255, 255, 255, 255), stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
        p = os.path.join(outdir, f"{base}_cap{j:02d}.png")
        img.save(p)
        out.append((p, t0, t1))
    return out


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
    ap.add_argument("--captions", default=None,
                    help="whisper JSON with word timestamps — burns big word-by-word subtitles")
    ap.add_argument("--caption-size", type=int, default=96)
    ap.add_argument("--caption-pos", type=float, default=0.70,
                    help="fraction of frame height where the captions sit (0=top, 1=bottom)")
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    if a.overlay and not os.path.isfile(a.overlay):
        die(f"overlay not found: {a.overlay}")
    duration, _ = ffprobe_info(a.video)

    times = list(a.at)
    if not times and a.cutlist and os.path.isfile(a.cutlist):
        # Best N by score (not the first N chronologically) — the whole point of a short
        # is the strongest moment, and two-track cutlists score mic and game peaks.
        moments = read_json(a.cutlist).get("loud_moments", [])
        best = sorted(moments, key=lambda m: m.get("score", 0), reverse=True)[: a.count]
        times = [m["t"] for m in best]
    if not times:
        die("no moments given — pass --at <t> or a --cutlist with loud_moments")

    words = None
    if a.captions:
        if not os.path.isfile(a.captions):
            die(f"captions JSON not found: {a.captions}")
        tr = read_json(a.captions)
        words = []
        for seg in tr.get("segments", []):
            for w in seg.get("words") or []:
                t = (w.get("word") or "").strip()
                if t and w.get("start") is not None:
                    words.append({"text": t, "start": float(w["start"]), "end": float(w["end"])})
        if not words:
            die("captions JSON has no word timestamps — transcribe with --words")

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

        # Burned captions: render chunk PNGs, then chain one overlay per chunk,
        # each enabled only during its word window (clip-relative — input seeking
        # restarts t at 0).
        pngs = []
        if words is not None:
            chunks = caption_chunks(words, start, end)
            if chunks:
                pngs = render_caption_pngs(chunks, a.outdir, f"short_{i:02d}_{t:.0f}s",
                                           a.caption_size)

        base_inputs = 2 if ov else 1
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-ss", str(start), "-to", str(end), "-i", a.video]
        if ov:
            cmd += ["-ss", str(start), "-to", str(end), "-i", ov]
        for p, _, _ in pngs:
            cmd += ["-i", p]

        if ov or pngs:
            f_i = (filt if ov else f"[0:v]{bg}[v]").replace("[v]", "[c0]")
            label = "c0"
            ypos = f"{int(1920 * a.caption_pos)}-h/2"
            for j, (_, t0, t1) in enumerate(pngs):
                f_i += (f";[{label}][{base_inputs + j}:v]overlay=x=(W-w)/2:y={ypos}"
                        f":enable='between(t,{t0:.3f},{t1:.3f})'[c{j + 1}]")
                label = f"c{j + 1}"
            cmd += ["-filter_complex", f_i, "-map", f"[{label}]", "-map", "0:a?"]
        else:
            cmd += ["-vf", bg]
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-c:a", "aac", "-b:a", "160k", out]
        r = run(cmd)
        if r.returncode == 0 and os.path.isfile(out):
            outputs.append({"t": t, "start": round(start, 2), "end": round(end, 2),
                            "path": os.path.abspath(out), "captioned": bool(pngs)})
        else:
            outputs.append({"t": t, "error": r.stderr.strip()[-200:]})
    made = [o for o in outputs if "path" in o]
    if not made:
        die("no shorts were produced", detail=outputs)
    ok(outdir=os.path.abspath(a.outdir), shorts=outputs, count=len(made),
       size="1080x1920", overlay=bool(ov))


if __name__ == "__main__":
    main()
