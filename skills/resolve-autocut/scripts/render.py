"""Render the current DaVinci Resolve timeline to a file.

Requires DaVinci Resolve Studio running with the project + timeline open.

Usage:
  python3 scripts/render.py --outdir /path/to/renders [--name MyVideo]
      [--preset "YouTube 1080p"] [--wait-seconds 480]

With --wait-seconds 0 the job is queued and started but not awaited (useful for long renders
that would exceed the tool timeout — poll Resolve or re-run to check).
"""
import argparse
import os
import time

from _common import die, ok, resolve_app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--name", default=None)
    ap.add_argument("--preset", default=None)
    ap.add_argument("--wait-seconds", type=int, default=480)
    a = ap.parse_args()

    os.makedirs(a.outdir, exist_ok=True)
    resolve = resolve_app()
    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        die("no Resolve project is open")
    timeline = project.GetCurrentTimeline()
    if timeline is None:
        die("no current timeline to render")

    if a.preset and not project.LoadRenderPreset(a.preset):
        die(f"render preset not found: {a.preset!r}")

    settings = {"TargetDir": os.path.abspath(a.outdir)}
    settings["CustomName"] = a.name or timeline.GetName()
    if not project.SetRenderSettings(settings):
        die("SetRenderSettings failed")

    job_id = project.AddRenderJob()
    if not job_id:
        die("AddRenderJob failed")
    if not project.StartRendering(job_id):
        die("StartRendering failed", job=job_id)

    if a.wait_seconds <= 0:
        ok(started=True, job=job_id, waited=False,
           note="render started; not awaited (poll Resolve or re-run to check)")

    deadline = a.wait_seconds
    waited = 0
    while project.IsRenderingInProgress() and waited < deadline:
        time.sleep(3)
        waited += 3
    if project.IsRenderingInProgress():
        ok(started=True, job=job_id, waited=True, done=False,
           note=f"still rendering after {waited}s — check Resolve for the output")

    status = project.GetRenderJobStatus(job_id) or {}
    outputs = []
    try:
        for f in os.listdir(a.outdir):
            if (a.name or timeline.GetName()) in f:
                outputs.append(os.path.abspath(os.path.join(a.outdir, f)))
    except OSError:
        pass
    ok(started=True, job=job_id, done=True,
       status=status.get("JobStatus", "Unknown"), outputs=outputs, outdir=os.path.abspath(a.outdir))


if __name__ == "__main__":
    main()
