"""Remux (or transcode) a source clip into a DaVinci Resolve-friendly container.

DaVinci Resolve doesn't reliably import Matroska (.mkv) or WebM, and often ignores their audio.
This produces a `.mov` Resolve accepts: the video stream is **copied** when its codec is already
edit-friendly (H.264/HEVC/ProRes/DNxHR/…) — fast and lossless — otherwise it is transcoded; audio
is converted to a container-safe codec (PCM for .mov, AAC for .mp4).

ffmpeg/ffprobe only — no DaVinci Resolve required. Run this on any .mkv/.webm source before the
build_timeline / render steps, then feed the resulting .mov to the rest of the pipeline.

Usage:
  python3 scripts/remux.py <input> [--out out.mov] [--container mov|mp4]
      [--transcode] [--video-codec prores|dnxhr|h264]
"""
import argparse
import json
import os

from _common import die, ok, require_bin, run

# Video codecs DaVinci Resolve edits happily — safe to stream-copy into a new container.
COPY_SAFE = {"h264", "hevc", "prores", "dnxhd", "mpeg2video", "mjpeg", "mpeg4", "dvvideo"}

# Encoders used when a transcode is needed (VP9/AV1/etc., or --transcode).
VIDEO_ENCODERS = {
    "prores": ["-c:v", "prores_ks", "-profile:v", "2"],           # ProRes 422 — mezzanine, large but ideal
    "dnxhr": ["-c:v", "dnxhd", "-profile:v", "dnxhr_hq", "-pix_fmt", "yuv422p"],
    "h264": ["-c:v", "libx264", "-preset", "medium", "-crf", "16"],  # smaller, lightly lossy
}


def video_codec(path):
    require_bin("ffprobe")
    r = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name", "-of", "json", path,
    ])
    if r.returncode != 0:
        die(f"ffprobe failed: {r.stderr.strip()[:300]}")
    streams = json.loads(r.stdout or "{}").get("streams", [])
    if not streams:
        die("no video stream found in input")
    return streams[0].get("codec_name", "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--out", default=None)
    ap.add_argument("--container", default="mov", choices=["mov", "mp4"])
    ap.add_argument("--transcode", action="store_true",
                    help="force a video re-encode even if the source codec could be copied")
    ap.add_argument("--video-codec", default="prores", choices=["prores", "dnxhr", "h264"],
                    help="codec to use when transcoding (default prores)")
    a = ap.parse_args()

    require_bin("ffmpeg")
    if not os.path.isfile(a.input):
        die(f"input not found: {a.input}")

    out = a.out or f"{os.path.splitext(a.input)[0]}.resolve.{a.container}"
    if os.path.abspath(out) == os.path.abspath(a.input):
        die("output path is the same as the input — choose a different --out")

    codec = video_codec(a.input)
    copy_video = (not a.transcode) and (codec in COPY_SAFE)

    vargs = ["-c:v", "copy"] if copy_video else VIDEO_ENCODERS[a.video_codec]
    # Audio: PCM is safe in .mov; .mp4 can't carry PCM, so use AAC there.
    aargs = ["-c:a", "pcm_s16le"] if a.container == "mov" else ["-c:a", "aac", "-b:a", "320k"]

    # -map 0:v:0 = first video; -map 0:a? = all audio if present (mic + game), tolerated if absent.
    cmd = ["ffmpeg", "-y", "-i", a.input, "-map", "0:v:0", "-map", "0:a?", *vargs, *aargs, out]
    r = run(cmd)
    if r.returncode != 0:
        die(f"ffmpeg failed: {r.stderr.strip()[-400:]}",
            hint="source codec may be unsupported — retry with --transcode")
    if not os.path.isfile(out):
        die("ffmpeg reported success but produced no output file")

    ok(output=out,
       video="copied" if copy_video else f"transcoded:{a.video_codec}",
       audio="pcm_s16le" if a.container == "mov" else "aac",
       source_codec=codec,
       size_mb=round(os.path.getsize(out) / 1e6, 1))


if __name__ == "__main__":
    main()
