"""Watch-folder state for the unattended editing loop.

The human drops raw recordings into a folder; the agent's heartbeat asks this script
what to work on next. State lives in a JSON file next to the recordings, so the loop
survives restarts and never processes the same file twice. A file is only offered
once it has stopped growing (same size across two scans) AND is older than --min-age —
so a recording OBS is still writing never gets grabbed.

Usage:
  python3 scripts/next_drop.py --drop <dir>                 # scan + return next file (no claim)
  python3 scripts/next_drop.py --drop <dir> --claim         # ...and mark it 'processing'
  python3 scripts/next_drop.py --drop <dir> --done <path> [--note "…"]
  python3 scripts/next_drop.py --drop <dir> --fail <path> [--note "…"]
  python3 scripts/next_drop.py --drop <dir> --list

Result JSON: { ok, next, pending, processing, done, failed }
"""
import argparse
import json
import os
import time

from _common import die, ok

VIDEO_EXT = {".mkv", ".mp4", ".mov", ".webm", ".avi", ".ts"}


def load_state(path):
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (ValueError, OSError):
            pass
    return {"files": {}}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--drop", required=True, help="watch folder with raw recordings")
    ap.add_argument("--state", default=None, help="state file (default <drop>/.autocut-state.json)")
    ap.add_argument("--min-age", type=float, default=180,
                    help="seconds a file must be unmodified before it's offered")
    ap.add_argument("--claim", action="store_true", help="mark the returned file as processing")
    ap.add_argument("--done", default=None, help="mark this file finished")
    ap.add_argument("--fail", default=None, help="mark this file failed")
    ap.add_argument("--note", default=None, help="free-text note stored with --done/--fail")
    ap.add_argument("--list", action="store_true", help="just report state")
    a = ap.parse_args()

    if not os.path.isdir(a.drop):
        die(f"drop folder not found: {a.drop}")
    state_path = a.state or os.path.join(a.drop, ".autocut-state.json")
    state = load_state(state_path)
    files = state["files"]
    now = time.time()

    # Mark transitions first (they don't scan).
    for flag, status in ((a.done, "done"), (a.fail, "failed")):
        if flag:
            key = os.path.abspath(flag)
            entry = files.get(key) or {}
            entry.update({"status": status, f"{status}_at": int(now)})
            if a.note:
                entry["note"] = a.note
            files[key] = entry
            save_state(state_path, state)

    # Scan the folder: new files enter as 'seen' with their current size.
    for name in sorted(os.listdir(a.drop)):
        p = os.path.abspath(os.path.join(a.drop, name))
        if os.path.splitext(name)[1].lower() not in VIDEO_EXT or name.startswith("."):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        entry = files.get(p)
        if entry is None:
            # First sight can't prove the file stopped growing — a later scan must
            # observe the same size before it's offered (stable=True).
            files[p] = {"status": "seen", "first_seen": int(now), "size": st.st_size,
                        "mtime": st.st_mtime, "stable": False}
        elif entry.get("status") == "seen":
            if st.st_size != entry.get("size"):
                entry["size"] = st.st_size
                entry["mtime"] = st.st_mtime
                entry["stable"] = False
            else:
                entry["stable"] = True

    # Forget entries whose file vanished (unless they finished — keep the record).
    for p in list(files):
        if not os.path.isfile(p) and files[p].get("status") in ("seen", "processing"):
            del files[p]

    # Pick the oldest stable, unclaimed file.
    nxt = None
    for p, entry in sorted(files.items(), key=lambda kv: kv[1].get("mtime", 0)):
        if entry.get("status") != "seen" or not entry.get("stable"):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        if st.st_size == entry.get("size") and (now - st.st_mtime) >= a.min_age:
            nxt = p
            break

    if nxt and a.claim and not a.list:
        files[nxt]["status"] = "processing"
        files[nxt]["claimed_at"] = int(now)

    save_state(state_path, state)
    counts = {}
    for entry in files.values():
        counts[entry.get("status", "?")] = counts.get(entry.get("status", "?"), 0) + 1
    ok(next=nxt, pending=counts.get("seen", 0), processing=counts.get("processing", 0),
       done=counts.get("done", 0), failed=counts.get("failed", 0), state=state_path)


if __name__ == "__main__":
    main()
