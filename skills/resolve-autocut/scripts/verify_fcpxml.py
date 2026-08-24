"""Check an exported FCPXML against the media it references, without opening Resolve.

The failure this exists for: an overlay that looks correct in the XML and drifts on import. Every
time value in the file is a rational number of seconds, so arithmetic errors are easy to rule out —
and ruling them out is what leaves you staring at a timeline with no idea what is wrong. The errors
that actually bite are the ones the XML cannot show you:

  * an asset declared with a format that is not its own (a 30fps facecam announced as 60fps), which
    invites the NLE to conform the clip or to resolve its in-points however it likes;
  * a clip in/out that is not a whole frame of the media it points at, leaving the NLE to snap it
    silently and by an amount nobody wrote down;
  * a connected overlay that does not sit at its parent's left edge, which reads as lip-sync drift.

Reports every one of those as a number, so "the cut is in sync" is something you check rather than
something you assert.

Usage:
  python3 scripts/verify_fcpxml.py --xml timeline.fcpxml [--tolerance-ms 20]
"""
import argparse
import json
import os
import re
from fractions import Fraction
from urllib.parse import unquote, urlparse

from _common import die, ok, run


def T(s):
    """FCPXML time attribute -> exact Fraction of seconds."""
    s = (s or "0s").strip().rstrip("s")
    if not s:
        return Fraction(0)
    return Fraction(s)


def probe(path):
    try:
        r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=avg_frame_rate,r_frame_rate,width,height", "-of", "json", path])
        if r.returncode != 0:
            return {}
        st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
        out = {"width": st.get("width"), "height": st.get("height")}
        for key in ("avg_frame_rate", "r_frame_rate"):
            v = st.get(key) or ""
            if "/" in v:
                n, d = v.split("/", 1)
                if float(d or 0):
                    out["fps"] = float(n) / float(d)
                    break
        return out
    except Exception:  # noqa: BLE001
        return {}


STANDARD_RATES = [23.976, 24, 25, 29.97, 30, 48, 50, 59.94, 60, 100, 119.88, 120]


def stated_rate(path):
    """The rate an NLE is likely to read off this file's timing table, vs the rate it really is.

    NLEs do not average a file's frame deltas; they take the common one and snap it to the nearest
    broadcast rate. OBS writes on a 16000-tick timebase, which divides by neither 60 nor 30, so a
    60fps capture alternates 272 and 256 ticks — and 16000/272 is 58.82, which snaps to 59.94. The
    file is 60fps, averages 60fps, plays at 60fps, and still gets read as 59.94.

    That is invisible until a second clip is laid against it: 59.94 against a correctly-read 30.000
    is a ratio of 1.998 where the truth is 2.000, and 0.1% of a 41-minute recording is 2.4 seconds
    of drift that grows from nothing and looks exactly like two devices with different clocks.

    Returns (read_as, true_rate) or None.
    """
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "packet=pts_time", "-of", "csv=p=0", path])
    if r.returncode != 0:
        return None
    pts = sorted(float(x) for x in (r.stdout or "").split() if x.strip())
    if len(pts) < 100:
        return None
    tb = 0
    tbr = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=time_base", "-of", "csv=p=0", path])
    m = re.match(r"1/(\d+)", (tbr.stdout or "").strip())
    if not m:
        return None
    tb = int(m.group(1))
    ticks = [round(p * tb) for p in pts]
    deltas = {}
    for i in range(1, len(ticks)):
        d = ticks[i] - ticks[i - 1]
        deltas[d] = deltas.get(d, 0) + 1
    modal = max(deltas, key=lambda k: deltas[k])
    if modal <= 0:
        return None
    read_as = min(STANDARD_RATES, key=lambda c: abs(c - tb / modal))
    true_rate = (len(pts) - 1) / (pts[-1] - pts[0])
    return read_as, true_rate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xml", required=True)
    ap.add_argument("--tolerance-ms", type=float, default=20.0,
                    help="per-clip sync error to accept. One frame at 30fps is 33ms; half a frame "
                         "is the most an honest grid snap can cost.")
    a = ap.parse_args()

    if not os.path.isfile(a.xml):
        die(f"fcpxml not found: {a.xml}")
    xml = open(a.xml, encoding="utf-8").read()

    formats = {m.group("id"): m.groupdict() for m in re.finditer(
        r'<format id="(?P<id>[^"]+)"[^>]*frameDuration="(?P<fd>[^"]+)"'
        r'(?:[^>]*width="(?P<w>\d+)")?(?:[^>]*height="(?P<h>\d+)")?', xml)}
    assets = {m.group("id"): m.groupdict() for m in re.finditer(
        r'<asset id="(?P<id>[^"]+)"[^>]*format="(?P<fmt>[^"]+)"[^>]*>\s*'
        r'<media-rep[^>]*src="(?P<src>[^"]+)"', xml)}
    if not assets:
        die("no assets with media-rep found — is this an FCPXML?")

    problems = []

    # 1. Does each asset's declared format match the file it points at?
    media = {}
    for aid, info in assets.items():
        path = unquote(urlparse(info["src"]).path)
        fmt = formats.get(info["fmt"])
        if not fmt:
            problems.append(f"asset {aid} references unknown format {info['fmt']}")
            continue
        declared = 1 / float(T(fmt["fd"]))
        real = probe(path)
        media[aid] = {"path": path, "declared_fps": declared, "grid": T(fmt["fd"])}
        if not real.get("fps"):
            continue
        media[aid]["real_fps"] = real["fps"]
        if abs(real["fps"] - declared) > 0.05:
            problems.append(
                f"{os.path.basename(path)} is {real['fps']:.3f}fps but is declared as "
                f"{declared:.3f}fps (format {info['fmt']}) — the NLE may conform it")
        if fmt.get("w") and real.get("width") and int(fmt["w"]) != real["width"]:
            problems.append(
                f"{os.path.basename(path)} is {real['width']}x{real['height']} but format "
                f"{info['fmt']} says {fmt['w']}x{fmt.get('h')} — overlay scale will be wrong")

    # 1b. Will the NLE read each file's rate the way the file actually runs? Two clips that
    # disagree about their own rates drift apart in proportion, however exact the XML is.
    read_rates = {}
    for aid, info in media.items():
        got = stated_rate(info["path"])
        if not got:
            continue
        read_as, true_rate = got
        read_rates[aid] = read_as
        info["read_as"] = read_as
        if abs(read_as - true_rate) > 0.02:
            problems.append(
                f"{os.path.basename(info['path'])} runs at {true_rate:.4f}fps but its timing table "
                f"reads as {read_as}fps — the timebase cannot express its rate exactly. Fix with "
                f"export_fcpxml.py (--exact-fps is on by default), do not correct for it downstream")

    # Two files read at rates that are not in the ratio their real rates are is the drift itself.
    if len(read_rates) == 2:
        (a1, r1), (a2, r2) = read_rates.items()
        t1 = media[a1].get("real_fps") or r1
        t2 = media[a2].get("real_fps") or r2
        if r1 and r2 and t1 and t2:
            skew = abs((r1 / r2) / (t1 / t2) - 1)
            if skew > 1e-4:
                problems.append(
                    f"the two sources will be read as {r1} and {r2}fps, a ratio {skew * 100:.2f}% "
                    f"off the one they actually run at — that is {skew * 2460:.1f}s of drift per "
                    f"41 minutes, growing from zero")

    # 2. Walk the spine: timeline continuity, and each overlay against its parent.
    pat = re.compile(
        r'<asset-clip ref="(?P<pref>[^"]+)" offset="(?P<poff>[^"]+)" name="[^"]*" '
        r'start="(?P<pstart>[^"]+)" duration="(?P<pdur>[^"]+)"[^>]*>'
        r'(?:<asset-clip ref="(?P<oref>[^"]+)" lane="1" offset="(?P<ooff>[^"]+)" name="[^"]*" '
        r'start="(?P<ostart>[^"]+)" duration="(?P<odur>[^"]+)")?')

    tl = Fraction(0)
    pairs = worst = 0
    worst_at = None
    offgrid = gaps = misanchored = 0
    total_err = Fraction(0)
    clips = 0
    for m in pat.finditer(xml):
        g = m.groupdict()
        clips += 1
        if T(g["poff"]) != tl:
            gaps += 1
        tl += T(g["pdur"])
        if not g.get("oref"):
            continue
        pairs += 1
        # The overlay must sit at its parent's left edge: a connected clip's offset lives in the
        # parent's time frame, whose origin is the parent's start.
        if T(g["ooff"]) != T(g["pstart"]):
            misanchored += 1
        # ...and must point at the same moment of the recording as the parent.
        err = abs(T(g["ostart"]) - T(g["pstart"]))
        total_err += err
        if err > worst:
            worst, worst_at = err, float(T(g["pstart"]))
        grid = media.get(g["oref"], {}).get("grid")
        if grid and (T(g["ostart"]) / grid).denominator != 1:
            offgrid += 1

    worst_ms = float(worst) * 1000
    if worst_ms > a.tolerance_ms:
        problems.append(f"overlay in-point is up to {worst_ms:.1f}ms off the cut "
                        f"(at source t={worst_at:.1f}s), over the {a.tolerance_ms}ms tolerance")
    if gaps:
        problems.append(f"{gaps} clip(s) do not start where the previous one ends — "
                        "the timeline has a gap or an overlap")
    if misanchored:
        problems.append(f"{misanchored} overlay clip(s) are not anchored to their parent's start")
    if offgrid:
        problems.append(f"{offgrid} overlay in-point(s) are not a whole frame of the overlay media "
                        "— the NLE will snap them silently")

    ok(xml=a.xml, clips=clips, overlay_pairs=pairs,
       read_as={os.path.basename(i["path"]): i.get("read_as") for i in media.values()},
       timeline_seconds=round(float(tl), 3),
       worst_overlay_error_ms=round(worst_ms, 3),
       mean_overlay_error_ms=round(float(total_err / pairs) * 1000, 3) if pairs else None,
       overlay_offgrid=offgrid, misanchored=misanchored, timeline_gaps=gaps,
       verdict=("clean" if not problems else "problems"), problems=problems)


if __name__ == "__main__":
    main()
