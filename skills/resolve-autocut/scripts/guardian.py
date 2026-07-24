"""Guardian pass — kid-channel safety: auto-bleep profanity, flag PII.

Reads a whisper transcript JSON (word timestamps preferred — transcribe.py --words),
finds profanity (EN+TR built-in lists + per-channel extras) and PII terms, then renders
a copy of the video with those windows bleeped (1 kHz tone) or muted. PII is FLAGGED but
not edited unless --mute-pii — a human decides what identity leaks mean.

PII file format — HASHED, so the sensitive terms never exist in plaintext anywhere:
each line is `<sha256-of-normalized-term>  <label>` (label is a harmless alias like
"school"). Add entries without ever writing the term to disk:

  python3 scripts/guardian.py --pii-file pii.txt --add "Lincoln Elementary" --label school

Matches are reported as the LABEL only ("school @ 4:12") — the real term never appears
in the report, the tool result, or the agent's context. Legacy plaintext lines still
work but are reported verbatim; prefer hashes.

When anything matched, a REDACTED transcript copy is written (`<stem>.redacted.json`):
profanity words become "[bleep]", PII words become "[<label>]". Downstream text steps —
titles, chapters, and especially shorts.py --captions (burned-in!) — must use the
redacted JSON, or the raw term ends up printed on the video.

No Resolve needed; pure ffmpeg. Video stream copied; only the target audio stream
(--stream, the mic) is re-encoded — other streams pass through untouched.

Usage:
  python3 scripts/guardian.py <video> --transcript captions/<stem>.json \
      [--pii-file pii.txt] [--mode bleep|mute] [--lang en,tr] [--extra-words words.txt] \
      [--mute-pii] [--pad 0.08] [--stream 0] [--outdir <dir>] [--dry-run]
  python3 scripts/guardian.py --pii-file pii.txt --add "<term>" [--label <alias>]

Result JSON: { ok, clean, output, redacted_transcript,
               bleeps: [{start,end,term}], pii: [{start,end,term,hashed}], report }
"""
import argparse
import copy
import hashlib
import json
import os
import re

from _common import die, ok, ffprobe_info, read_json, require_bin, run
from _words import LISTS

MERGE_GAP = 0.25   # merge edit windows closer than this (seconds)
MAX_NGRAM = 4      # longest phrase length matched, in tokens

_PUNCT = re.compile(r"^\W+|\W+$", re.UNICODE)


def norm(token):
    """Normalize one transcript token for matching: casefold + strip edge punctuation."""
    return _PUNCT.sub("", token.casefold())


def load_terms(langs, extra_path):
    terms = set()
    for lang in [x.strip() for x in langs.split(",") if x.strip()]:
        if lang not in LISTS:
            die(f"unknown --lang {lang!r} (have: {', '.join(sorted(LISTS))})")
        terms |= LISTS[lang]
    if extra_path:
        if not os.path.isfile(extra_path):
            die(f"--extra-words file not found: {extra_path}")
        with open(extra_path, encoding="utf-8") as f:
            terms |= {ln.strip().casefold() for ln in f if ln.strip() and not ln.startswith("#")}
    return {t for t in (x.strip() for x in terms) if t}


HASH_RE = re.compile(r"^[0-9a-f]{64}$")


def norm_gram(term):
    """Normalize a (possibly multiword) term exactly like transcript n-grams are
    normalized at match time — this MUST stay in sync with the matcher."""
    toks = [norm(t) for t in term.split()]
    return " ".join(t for t in toks if t)


def hash_term(term):
    return hashlib.sha256(norm_gram(term).encode("utf-8")).hexdigest()


def load_pii(path):
    """Returns (plaintext_terms:set, hashes:{sha256hex: label}).

    Preferred line format: `<sha256>  <label>` (no plaintext on disk). Bare lines are
    treated as legacy plaintext terms and matched verbatim."""
    plain, hashed = set(), {}
    if not path:
        return plain, hashed
    if not os.path.isfile(path):
        die(f"--pii-file not found: {path}")
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            head, _, rest = ln.partition(" ")
            if HASH_RE.fullmatch(head):
                hashed[head] = rest.strip() or "pii"
            else:
                plain.add(ln.casefold())
    return plain, hashed


def transcript_words(transcript):
    """Flatten whisper JSON to [{text, norm, start, end, seg, wi}]. seg/wi locate the
    word inside the transcript for redaction (wi is None in approx mode). Falls back to
    evenly splitting a segment's duration when word timestamps are absent (approx)."""
    words, approx = [], False
    for si, seg in enumerate(transcript.get("segments", [])):
        wlist = seg.get("words") or []
        if wlist:
            for wi, w in enumerate(wlist):
                t = (w.get("word") or w.get("text") or "").strip()
                if t and w.get("start") is not None:
                    words.append({"text": t, "norm": norm(t), "seg": si, "wi": wi,
                                  "start": float(w["start"]), "end": float(w["end"])})
            continue
        # No word timing — approximate within the segment.
        toks = [t for t in (seg.get("text") or "").split() if t]
        s0, s1 = float(seg.get("start", 0)), float(seg.get("end", 0))
        if not toks or s1 <= s0:
            continue
        approx = True
        step = (s1 - s0) / len(toks)
        for i, t in enumerate(toks):
            words.append({"text": t, "norm": norm(t), "seg": si, "wi": None,
                          "start": s0 + i * step, "end": s0 + (i + 1) * step})
    return words, approx


def find_matches(words, terms, hashes=None):
    """Match plaintext terms AND hashed terms against the token stream as n-grams,
    longest first, no overlaps. Hashed matches carry the label as `term` and
    `hashed: True`; the raw transcript text is kept only in private `_` fields
    (used for redaction, stripped from reports)."""
    hashes = hashes or {}
    ngram_terms = {}
    for t in terms:
        toks = t.split()
        if 1 <= len(toks) <= MAX_NGRAM:
            ngram_terms.setdefault(len(toks), {})[" ".join(toks)] = t
    hits, i = [], 0
    while i < len(words):
        matched = False
        for n in range(min(MAX_NGRAM, len(words) - i), 0, -1):
            grams = [words[i + k]["norm"] for k in range(n)]
            if any(not g for g in grams):
                continue
            gram = " ".join(grams)
            term = ngram_terms.get(n, {}).get(gram)
            hashed_hit = False
            if term is None and hashes:
                label = hashes.get(hashlib.sha256(gram.encode("utf-8")).hexdigest())
                if label:
                    term, hashed_hit = label, True
            if term:
                hits.append({
                    "start": round(words[i]["start"], 3),
                    "end": round(words[i + n - 1]["end"], 3),
                    "term": term,
                    "hashed": hashed_hit,
                    "_i": i, "_n": n,
                    "_raw": " ".join(words[i + k]["text"] for k in range(n)),
                })
                i += n
                matched = True
                break
        if not matched:
            i += 1
    return hits


def write_redacted(transcript, words, bleeps, pii, out_path):
    """Write a transcript copy safe for downstream LLM/caption use: profanity words
    become "[bleep]", PII words "[<label>]". Word-timed segments are edited word by
    word; approx segments get a best-effort text replacement."""
    red = copy.deepcopy(transcript)
    segs = red.get("segments", [])
    approx_edits = []
    for h, repl in ([(h, "[bleep]") for h in bleeps]
                    + [(h, f"[{h['term']}]") for h in pii]):
        for k in range(h["_i"], h["_i"] + h["_n"]):
            w = words[k]
            if w["wi"] is not None:
                segs[w["seg"]]["words"][w["wi"]]["word"] = repl if k == h["_i"] else ""
            else:
                approx_edits.append((w["seg"], h["_raw"], repl))
    for si, raw, repl in approx_edits:
        segs[si]["text"] = re.sub(re.escape(raw), repl, segs[si].get("text", ""),
                                  flags=re.IGNORECASE)
    # Rebuild segment + full text from the edited words so nothing leaks via text fields.
    for seg in segs:
        if seg.get("words"):
            seg["text"] = " ".join(w["word"].strip() for w in seg["words"]
                                   if (w.get("word") or "").strip())
    red["text"] = " ".join(s.get("text", "").strip() for s in segs if s.get("text", "").strip())
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(red, f, ensure_ascii=False, indent=2)


def merge_windows(windows, pad, duration):
    """Pad each (start,end) and merge overlapping/nearby into edit spans."""
    spans = sorted((max(0.0, w["start"] - pad), min(duration, w["end"] + pad)) for w in windows)
    merged = []
    for s, e in spans:
        if merged and s - merged[-1][1] <= MERGE_GAP:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(round(s, 3), round(e, 3)) for s, e in merged]


def enable_expr(spans):
    return "+".join(f"between(t,{s},{e})" for s, e in spans)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video", nargs="?", default=None)
    ap.add_argument("--transcript", default=None, help="whisper JSON (transcribe.py --words)")
    ap.add_argument("--add", default=None, metavar="TERM",
                    help="append sha256(TERM) to --pii-file and exit — the plaintext "
                         "term is never stored")
    ap.add_argument("--label", default="pii", help="alias stored/reported for --add")
    ap.add_argument("--mode", choices=["bleep", "mute"], default="bleep")
    ap.add_argument("--lang", default="en,tr", help="built-in wordlists to apply (csv)")
    ap.add_argument("--extra-words", default=None, help="per-channel extra terms, one per line")
    ap.add_argument("--pii-file", default=None, help="per-channel PII terms (names, school, ...)")
    ap.add_argument("--mute-pii", action="store_true", help="also silence PII windows (default: flag only)")
    ap.add_argument("--pad", type=float, default=0.08, help="seconds of padding around each hit")
    ap.add_argument("--freq", type=int, default=1000, help="bleep tone frequency")
    ap.add_argument("--gain", type=float, default=0.30, help="bleep tone volume (0..1)")
    ap.add_argument("--stream", type=int, default=0,
                    help="0-based audio stream to bleep (the MIC on two-track sources); "
                         "all other audio streams pass through untouched")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--dry-run", action="store_true", help="report only, no render")
    a = ap.parse_args()

    if a.add is not None:
        if not a.pii_file:
            die("--add needs --pii-file")
        gram = norm_gram(a.add)
        if not gram:
            die("--add term is empty after normalization")
        if len(gram.split()) > MAX_NGRAM:
            die(f"--add term is longer than {MAX_NGRAM} words — it would never match")
        line = f"{hashlib.sha256(gram.encode('utf-8')).hexdigest()}  {a.label}"
        existing = ""
        if os.path.isfile(a.pii_file):
            with open(a.pii_file, encoding="utf-8") as f:
                existing = f.read()
        if line.split()[0] in existing:
            ok(added=False, label=a.label, note="already present")
        with open(a.pii_file, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        ok(added=True, label=a.label, hash_prefix=line[:8], file=os.path.abspath(a.pii_file))

    if not a.video or not a.transcript:
        die("usage: guardian.py <video> --transcript <json> [...] "
            "(or --pii-file f --add TERM --label L)")
    if not os.path.isfile(a.video):
        die(f"video not found: {a.video}")
    require_bin("ffmpeg")
    duration, _fps = ffprobe_info(a.video)

    transcript = read_json(a.transcript)
    words, approx = transcript_words(transcript)
    if not words:
        die("transcript has no words/segments", transcript=a.transcript)

    bleeps = find_matches(words, load_terms(a.lang, a.extra_words))
    pii_plain, pii_hashes = load_pii(a.pii_file)
    pii = find_matches(words, pii_plain, pii_hashes)

    outdir = a.outdir or os.path.dirname(os.path.abspath(a.video))
    os.makedirs(outdir, exist_ok=True)
    stem, ext = os.path.splitext(os.path.basename(a.video))
    report_path = os.path.join(outdir, f"{stem}.guardian.json")

    edit_hits = bleeps + (pii if a.mute_pii else [])
    spans = merge_windows(edit_hits, a.pad, duration)

    # How many audio streams does the source carry? Non-target streams (e.g. the game
    # track) must pass through untouched, or a two-track master loses its game audio.
    pr = run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
              "stream=index", "-of", "csv=p=0", a.video])
    n_audio = len([ln for ln in (pr.stdout or "").splitlines() if ln.strip()])
    if a.stream >= max(n_audio, 1):
        die(f"--stream {a.stream} but source has {n_audio} audio stream(s)")

    output = None
    if spans and not a.dry_run:
        output = os.path.join(outdir, f"{stem}.guarded{ext or '.mov'}")
        expr = enable_expr(spans)
        src = f"[0:a:{a.stream}]"
        if a.mode == "mute":
            fc = f"{src}volume=enable='{expr}':volume=0[aout]"
        else:
            # Mute the speech in the windows, mix in a gated tone over the same windows.
            fc = (
                f"{src}volume=enable='{expr}':volume=0[main];"
                f"sine=frequency={a.freq}:sample_rate=48000:duration={duration:.3f}[t];"
                f"[t]volume={a.gain},volume=enable='not({expr})':volume=0[beep];"
                f"[main][beep]amix=inputs=2:duration=first:normalize=0[aout]"
            )
        cmd = ["ffmpeg", "-y", "-i", a.video, "-filter_complex", fc, "-map", "0:v"]
        # Keep source stream order: processed stream in its slot, the rest copied.
        out_idx = 0
        for i in range(n_audio):
            if i == a.stream:
                cmd += ["-map", "[aout]", f"-c:a:{out_idx}", "aac", f"-b:a:{out_idx}", "192k"]
            else:
                cmd += ["-map", f"0:a:{i}", f"-c:a:{out_idx}", "copy"]
            out_idx += 1
        cmd += ["-c:v", "copy", output]
        r = run(cmd)
        if r.returncode != 0 or not os.path.isfile(output):
            die("ffmpeg guardian render failed", stderr=(r.stderr or "").strip()[-400:])

    # Redacted transcript for every downstream text consumer (captions, titles,
    # chapters) — the only transcript the agent should read further.
    redacted_path = None
    if bleeps or pii:
        redacted_path = os.path.join(outdir, f"{stem}.redacted.json")
        write_redacted(transcript, words, bleeps, pii, redacted_path)

    def public(h):
        """Report projection: labels + timing only — never the raw transcript text
        of a hashed match, and no internal indices."""
        return {"start": h["start"], "end": h["end"], "term": h["term"],
                **({"hashed": True} if h.get("hashed") else {})}

    report = {
        "video": os.path.abspath(a.video),
        "output": os.path.abspath(output) if output else None,
        "mode": a.mode,
        "clean": not bleeps and not pii,
        "approx_word_timing": approx,
        "bleeps": [public(h) for h in bleeps],
        "pii": [public(h) for h in pii],
        "edit_spans": spans,
        "mute_pii": a.mute_pii,
        "redacted_transcript": os.path.abspath(redacted_path) if redacted_path else None,
    }
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    ok(clean=report["clean"], output=report["output"], report=os.path.abspath(report_path),
       redacted_transcript=report["redacted_transcript"],
       bleep_count=len(bleeps), pii_count=len(pii), edit_spans=len(spans),
       approx_word_timing=approx,
       bleeps=report["bleeps"], pii=report["pii"])


if __name__ == "__main__":
    main()
