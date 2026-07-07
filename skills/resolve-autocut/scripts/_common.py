"""Shared helpers for the resolve-autocut skill scripts.

Two independent halves:
  - ffmpeg/ffprobe helpers (no DaVinci Resolve required) — analyze, shorts, qc, normalize, thumbnails
  - Resolve connection (needs Resolve running + the scripting env) — build_timeline, render

Every script prints a single JSON object to stdout as its result and uses exit code
0 for ok / non-zero for failure, so the OpenVole brain can chain them reliably.
"""
import json
import os
import subprocess
import sys


def die(msg, **extra):
    """Emit a JSON error result and exit non-zero."""
    print(json.dumps({"ok": False, "error": msg, **extra}))
    sys.exit(1)


def ok(**fields):
    """Emit a JSON success result and exit 0."""
    print(json.dumps({"ok": True, **fields}))
    sys.exit(0)


def run(cmd, **kw):
    """Run a subprocess, returning CompletedProcess (text mode, captured)."""
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def require_bin(name):
    from shutil import which
    if which(name) is None:
        die(f"required binary not on PATH: {name}")


def ffprobe_info(path):
    """Return (duration_seconds, fps) for a media file."""
    require_bin("ffprobe")
    r = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "format=duration:stream=avg_frame_rate,r_frame_rate",
        "-of", "json", path,
    ])
    if r.returncode != 0:
        die(f"ffprobe failed: {r.stderr.strip()[:300]}")
    data = json.loads(r.stdout or "{}")
    duration = float(data.get("format", {}).get("duration", 0.0))
    fps = 30.0
    for s in data.get("streams", []):
        rate = s.get("avg_frame_rate") or s.get("r_frame_rate") or "0/0"
        try:
            num, den = rate.split("/")
            if float(den) > 0:
                fps = round(float(num) / float(den), 3)
                break
        except (ValueError, ZeroDivisionError):
            pass
    if duration <= 0:
        die("could not determine media duration")
    return duration, fps


def read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_app():
    """Connect to a running DaVinci Resolve. Requires RESOLVE_SCRIPT_API + the app open."""
    api = os.environ.get("RESOLVE_SCRIPT_API")
    if not api:
        die("RESOLVE_SCRIPT_API is not set — add it to the space .env (see SKILL.md)")
    modules = os.path.join(api, "Modules")
    if modules not in sys.path:
        sys.path.append(modules)
    try:
        import DaVinciResolveScript as dvr  # noqa: E402
    except ImportError as e:
        die(f"cannot import DaVinciResolveScript from {modules}: {e}")
    app = dvr.scriptapp("Resolve")
    if app is None:
        die("Resolve is not running (or the API is unreachable) — open DaVinci Resolve Studio and try again")
    return app
