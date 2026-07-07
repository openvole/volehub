"""Transcribe audio to SRT captions + a segments JSON (for chapters, shorts keywords, titles).

No Resolve needed. Uses the `whisper` CLI (openai-whisper); set WHISPER_CMD to a specific
binary if `whisper` isn't on PATH (e.g. a pyenv/venv path). For long videos prefer a small
model (tiny/base) or install faster-whisper for a big speedup.

Usage:
  python3 scripts/transcribe.py <video> [--outdir captions] [--model base] [--language en]
"""
import argparse
import glob
import json
import os
from shutil import which

from _common import die, ok, run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--outdir", default="captions")
    ap.add_argument("--model", default="base")
    ap.add_argument("--language", default=None)
    a = ap.parse_args()

    whisper_cmd = os.environ.get("WHISPER_CMD", "whisper")
    if which(whisper_cmd) is None and not os.path.isfile(whisper_cmd):
        die(f"whisper not found: {whisper_cmd!r} — install openai-whisper or set WHISPER_CMD "
            "to its path (e.g. a pyenv/venv bin/whisper)")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    os.makedirs(a.outdir, exist_ok=True)

    cmd = [
        whisper_cmd, a.video, "--model", a.model, "--task", "transcribe",
        "--output_format", "all", "--output_dir", a.outdir, "--verbose", "False",
    ]
    if a.language:
        cmd += ["--language", a.language]
    r = run(cmd)
    if r.returncode != 0:
        die("whisper failed", stderr=r.stderr.strip()[-400:])

    stem = os.path.splitext(os.path.basename(a.video))[0]
    srt = os.path.join(a.outdir, f"{stem}.srt")
    jsn = os.path.join(a.outdir, f"{stem}.json")
    if not os.path.isfile(srt):
        found = glob.glob(os.path.join(a.outdir, "*.srt"))
        srt = found[0] if found else None
    if not srt:
        die("whisper produced no .srt output", outdir=a.outdir)

    segments = 0
    text = ""
    if os.path.isfile(jsn):
        try:
            data = json.load(open(jsn, encoding="utf-8"))
            segments = len(data.get("segments", []))
            text = (data.get("text") or "").strip()
        except (ValueError, OSError):
            pass
    ok(srt=os.path.abspath(srt),
       json=os.path.abspath(jsn) if os.path.isfile(jsn) else None,
       segments=segments, transcript_chars=len(text))


if __name__ == "__main__":
    main()
