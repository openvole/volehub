"""Build a DaVinci Resolve timeline from a cutlist: import media, append only the keep
segments, drop highlight markers, and (optionally) add intro/outro, subtitles, punch-ins,
and a picture-in-picture overlay (facecam / reaction cam / webcam bug) cut in sync.

Requires DaVinci Resolve **Studio** running with a project open, and RESOLVE_SCRIPT_API set.

Usage:
  python3 scripts/build_timeline.py --cutlist cutlist.json [--timeline "Auto Cut"]
      [--srt captions.srt] [--intro intro.mov] [--outro outro.mov]
      [--punch-in] [--zoom 1.08]
      [--overlay cam.mp4] [--overlay-scale 0.25] [--overlay-corner bottom-left]
      [--overlay-margin 0.03]
"""
import argparse
import os

from _common import die, ok, read_json, resolve_app


def import_one(media_pool, path):
    items = media_pool.ImportMedia([path])
    return items[0] if items else None


def source_to_timeline_seconds(t, keep):
    """Map a source-time moment onto the cut timeline (None if it fell inside a removed gap)."""
    offset = 0.0
    for a, b in keep:
        if a <= t <= b:
            return offset + (t - a)
        offset += (b - a)
    return None


def _int(v, default):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def add_overlay(project, timeline, media_pool, a, keep, fps, has_intro):
    """Composite a second clip on a new top video track as a corner picture-in-picture, cut in
    lockstep with the base clips already on V1: each keep segment is placed on the overlay track
    at the same source in/out and the same timeline position as its base clip, so the two never
    drift.

    Generic — the overlay can be a facecam, reaction cam, or webcam bug. It is assumed to start
    aligned with the base source at 00:00; if it runs short, the tail is left base-only.
    Returns (clips_placed, notes)."""
    notes = []
    if not os.path.isfile(a.overlay):
        return 0, [f"overlay not found: {a.overlay}"]
    ov = import_one(media_pool, a.overlay)
    if ov is None:
        return 0, [f"could not import overlay into Resolve: {a.overlay}"]

    # Clamp to the overlay's length so we never request frames past its end (0 = unknown → no clamp).
    ov_frames = _int(ov.GetClipProperty("Frames"), 0)

    if not timeline.AddTrack("video"):
        return 0, ["could not add a video track for the overlay"]
    ov_track = timeline.GetTrackCount("video")  # the newly added top track

    # The base body clips on V1 (skip the intro clip if one was prepended) tell us where each
    # keep segment landed — place the matching overlay segment at the same spot.
    v1 = timeline.GetItemListInTrack("video", 1) or []
    body = v1[1:] if has_intro else v1
    infos = []
    for idx, (seg_a, seg_b) in enumerate(keep):
        if idx >= len(body):
            break
        start_f = int(round(seg_a * fps))
        end_f = max(start_f + 1, int(round(seg_b * fps)) - 1)
        if ov_frames:
            if start_f >= ov_frames:
                continue  # overlay ended before this segment — leave it base-only
            end_f = min(end_f, ov_frames - 1)
            if end_f <= start_f:
                continue
        infos.append({
            "mediaPoolItem": ov,
            "startFrame": start_f,
            "endFrame": end_f,
            "trackIndex": ov_track,
            "recordFrame": body[idx].GetStart(),
        })
    if not infos:
        return 0, ["no overlay segments placed (is the overlay much shorter than the base?)"]
    if not media_pool.AppendToTimeline(infos):
        return 0, ["overlay AppendToTimeline failed"]

    # Picture-in-picture: scale the overlay down and park it in a corner with a configurable margin.
    w = _int(project.GetSetting("timelineResolutionWidth"), 1920)
    h = _int(project.GetSetting("timelineResolutionHeight"), 1080)
    scale = a.overlay_scale
    margin = a.overlay_margin
    dx = (w / 2.0) - (w * scale / 2.0) - (w * margin)
    dy = (h / 2.0) - (h * scale / 2.0) - (h * margin)
    pan = -dx if "left" in a.overlay_corner else dx   # +Pan moves right
    tilt = -dy if "bottom" in a.overlay_corner else dy  # +Tilt moves up
    placed = 0
    for it in timeline.GetItemListInTrack("video", ov_track) or []:
        it.SetProperty("ZoomX", scale)
        it.SetProperty("ZoomY", scale)
        it.SetProperty("Pan", pan)
        it.SetProperty("Tilt", tilt)
        placed += 1
    return placed, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutlist", required=True)
    ap.add_argument("--timeline", default="Auto Cut")
    ap.add_argument("--srt", default=None)
    ap.add_argument("--intro", default=None)
    ap.add_argument("--outro", default=None)
    ap.add_argument("--punch-in", action="store_true")
    ap.add_argument("--zoom", type=float, default=1.08)
    ap.add_argument("--overlay", default=None,
                    help="a second clip (facecam, reaction cam, webcam bug) to overlay as a "
                         "picture-in-picture, cut in sync with the base track")
    ap.add_argument("--overlay-scale", type=float, default=0.25,
                    help="overlay size as a fraction of the frame (default 0.25)")
    ap.add_argument("--overlay-corner", default="bottom-left",
                    choices=["bottom-left", "bottom-right", "top-left", "top-right"])
    ap.add_argument("--overlay-margin", type=float, default=0.03,
                    help="gap from the frame edge as a fraction of the frame (default 0.03)")
    a = ap.parse_args()

    if not os.path.isfile(a.cutlist):
        die(f"cutlist not found: {a.cutlist}")
    cut = read_json(a.cutlist)
    fps = float(cut.get("fps", 30.0))
    keep = cut.get("keep", [])
    if not keep:
        die("cutlist has no keep segments")

    resolve = resolve_app()
    pm = resolve.GetProjectManager()
    project = pm.GetCurrentProject()
    if project is None:
        die("no Resolve project is open — open or create one first")
    media_pool = project.GetMediaPool()

    src = import_one(media_pool, cut["source"])
    if src is None:
        die(f"could not import source into Resolve: {cut['source']}")

    notes = []
    # Optional intro (prepended) and the cut body, then optional outro.
    clip_infos = []
    if a.intro and os.path.isfile(a.intro):
        intro = import_one(media_pool, a.intro)
        if intro:
            clip_infos.append({"mediaPoolItem": intro})
        else:
            notes.append("intro import failed")
    for seg_a, seg_b in keep:
        clip_infos.append({
            "mediaPoolItem": src,
            "startFrame": int(round(seg_a * fps)),
            "endFrame": max(int(round(seg_a * fps)) + 1, int(round(seg_b * fps)) - 1),
        })
    if a.outro and os.path.isfile(a.outro):
        outro = import_one(media_pool, a.outro)
        if outro:
            clip_infos.append({"mediaPoolItem": outro})
        else:
            notes.append("outro import failed")

    timeline = media_pool.CreateEmptyTimeline(a.timeline)
    if timeline is None:
        die("CreateEmptyTimeline failed (a timeline with that name may already exist)")
    project.SetCurrentTimeline(timeline)
    if not media_pool.AppendToTimeline(clip_infos):
        die("AppendToTimeline failed")

    # Optional picture-in-picture overlay on a second video track, cut in lockstep with the base.
    overlay_clips = 0
    if a.overlay:
        has_intro = bool(a.intro and os.path.isfile(a.intro))
        overlay_clips, ov_notes = add_overlay(
            project, timeline, media_pool, a, keep, fps, has_intro)
        notes.extend(ov_notes)

    # Highlight markers at loud moments that survived the cut.
    intro_off = 0.0
    if a.intro and os.path.isfile(a.intro):
        # Markers are placed relative to the cut body; shift past the intro if present.
        first = timeline.GetItemListInTrack("video", 1)
        if first:
            intro_off = first[0].GetDuration() / fps
    markers = 0
    for m in cut.get("loud_moments", []):
        tl = source_to_timeline_seconds(m["t"], keep)
        if tl is None:
            continue
        frame = int(round((tl + intro_off) * fps))
        if timeline.AddMarker(frame, "Yellow", "Highlight",
                              f"loudness {m.get('loudness_lufs', '?')} LUFS", 1):
            markers += 1

    # Optional static punch-in zoom on items overlapping loud moments.
    punched = 0
    if a.punch_in:
        items = timeline.GetItemListInTrack("video", 1) or []
        for it in items:
            start_f = it.GetStart()
            end_f = it.GetEnd()
            for m in cut.get("loud_moments", []):
                tl = source_to_timeline_seconds(m["t"], keep)
                if tl is None:
                    continue
                mf = int(round((tl + intro_off) * fps))
                if start_f <= mf <= end_f:
                    if it.SetProperty("ZoomX", a.zoom) and it.SetProperty("ZoomY", a.zoom):
                        punched += 1
                    break

    # Optional subtitles (best-effort; Resolve subtitle import varies by version).
    subtitles = False
    if a.srt and os.path.isfile(a.srt):
        try:
            sub = media_pool.ImportMedia([a.srt])
            if sub and media_pool.AppendToTimeline([{"mediaPoolItem": sub[0]}]):
                subtitles = True
            else:
                notes.append("subtitle import returned no track — import the .srt manually")
        except Exception as e:  # noqa: BLE001 — Resolve API raises opaque errors
            notes.append(f"subtitle import error: {e}")

    ok(timeline=a.timeline, clips=len(keep), markers=markers, punch_ins=punched,
       overlay_clips=overlay_clips, subtitles=subtitles, notes=notes)


if __name__ == "__main__":
    main()
