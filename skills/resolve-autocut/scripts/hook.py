"""Cold-open hook — prepend the best moment as a teaser before everything else.

Gaming retention 101: open on the peak, then let the video happen. This is a pure
cutlist transform: it picks the strongest highlight (or the moment you name) and
prepends a short window around it to the keep list, so BOTH timeline builders
(build_timeline.py and export_fcpxml.py consume keep in order) get a cold open with
zero changes. The moment still plays later in context — that repetition is the point.

Usage:
  python3 scripts/hook.py --cutlist cutlist.json [--out cutlist.hook.json]
                          [--duration 5] [--lead 1.5]
                          [--pick best|game|mic | --at <sec>]

Result JSON: { ok, out, hook: {start, end, moment_t, source} }
"""
import argparse
import json
import os

from _common import die, ok, read_json


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutlist", required=True)
    ap.add_argument("--out", default=None, help="default: <cutlist>.hook.json alongside")
    ap.add_argument("--duration", type=float, default=5.0, help="teaser length in seconds")
    ap.add_argument("--lead", type=float, default=1.5,
                    help="seconds of run-up before the moment inside the teaser")
    ap.add_argument("--pick", choices=["best", "game", "mic"], default="best",
                    help="which moment pool to draw from (two-track cutlists tag sources)")
    ap.add_argument("--at", type=float, default=None, help="exact moment override")
    a = ap.parse_args()

    if not os.path.isfile(a.cutlist):
        die(f"cutlist not found: {a.cutlist}")
    cut = read_json(a.cutlist)
    duration = float(cut.get("duration") or 0)
    keep = cut.get("keep") or []
    if not keep or duration <= 0:
        die("cutlist has no keep segments / duration")

    if a.at is not None:
        t, source = a.at, "manual"
    else:
        moments = cut.get("loud_moments") or []
        if a.pick in ("game", "mic"):
            moments = [m for m in moments if m.get("source") == a.pick]
        if not moments:
            die(f"no loud_moments to pick a hook from (pick={a.pick}) — "
                "re-run analyze.py or pass --at")
        best = max(moments, key=lambda m: m.get("score", 0))
        t, source = float(best["t"]), best.get("source", "mix")

    start = max(0.0, t - a.lead)
    end = min(duration, start + a.duration)
    if end - start < 1.0:
        die(f"hook window too short ({end - start:.2f}s) — moment at {t:.2f}s of {duration:.2f}s")

    hook = {"start": round(start, 3), "end": round(end, 3),
            "moment_t": round(t, 2), "source": source}
    cut["keep"] = [[hook["start"], hook["end"]]] + keep
    cut["hook"] = hook

    out = a.out or os.path.join(
        os.path.dirname(os.path.abspath(a.cutlist)),
        os.path.splitext(os.path.basename(a.cutlist))[0] + ".hook.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(cut, f, indent=2)
    ok(out=os.path.abspath(out), hook=hook, keep_segments=len(cut["keep"]))


if __name__ == "__main__":
    main()
