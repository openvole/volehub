#!/usr/bin/env python3
"""demo-studio gif — mp4 -> optimized GIF for READMEs and posts.

Usage: gif.py <demo.mp4> [--width 960] [--fps 12] [--out demo.gif]

Two-pass palette (palettegen/paletteuse) — the difference between a 40 MB smear and a crisp
few-MB GIF. Keep fps at 10–15; GIFs are for skimming, the mp4 is the real artifact.
"""
import json
import subprocess
import sys
from pathlib import Path


def main():
    args = sys.argv[1:]
    if not args or args[0].startswith("--"):
        print("Usage: gif.py <demo.mp4> [--width N] [--fps N] [--out name.gif]", file=sys.stderr)
        sys.exit(2)
    src = Path(args[0]).resolve()

    def opt(name, default, cast):
        if name in args:
            return cast(args[args.index(name) + 1])
        return default

    width = opt("--width", 960, int)
    fps = opt("--fps", 12, int)
    out = Path(opt("--out", str(src.with_suffix(".gif")), str))

    palette = src.parent / ".palette.png"
    filters = f"fps={fps},scale={width}:-1:flags=lanczos"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", f"{filters},palettegen=stats_mode=diff", str(palette)],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-i", str(palette), "-lavfi",
         f"{filters}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", str(out)],
        check=True,
    )
    palette.unlink(missing_ok=True)
    size = out.stat().st_size
    print(json.dumps({"ok": size > 0, "out": str(out), "bytes": size}))


if __name__ == "__main__":
    main()
