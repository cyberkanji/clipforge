"""YouTube link support via yt-dlp: video download + VTT caption parsing."""
from __future__ import annotations

import re
from pathlib import Path

_YT_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?|shorts/|live/|embed/)|youtu\.be/)[^\s]+", re.I
)
_TIME_TAG_RE = re.compile(r"<(\d{1,2}:\d{2}(?::\d{2})?[\.,]\d{1,3})>")


def is_youtube_url(url: str) -> bool:
    return bool(url and _YT_RE.search(url.strip()))


def _parse_ts(ts: str) -> float:
    ts = ts.replace(",", ".")
    parts = ts.split(":")
    parts = [float(p) for p in parts]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0]


def _clean_caption_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_vtt(vtt_text: str) -> list[dict]:
    """Parse a YouTube / WebVTT file into word-level timestamps where available."""
    lines = vtt_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segments: list[tuple[float, float, str]] = []  # (start, end, text) atomic timed pieces
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i].strip()
        if "-->" in line:
            try:
                left, right = line.split("-->", 1)
                cue_start = _parse_ts(left.strip().split(" ")[0])
                cue_end = _parse_ts(right.strip().split(" ")[0])
            except Exception:
                i += 1
                continue
            i += 1
            cue_lines: list[str] = []
            while i < n and lines[i].strip() != "":
                cue_lines.append(lines[i].strip())
                i += 1
            timed_found = False
            for cl in cue_lines:
                if _TIME_TAG_RE.search(cl):
                    timed_found = True
                    # split into [text][tag]... pieces
                    pos = 0
                    for m in _TIME_TAG_RE.finditer(cl):
                        pre = cl[pos:m.start()]
                        ts = _parse_ts(m.group(1))
                        if pre.strip():
                            segments.append((ts, cue_end, pre))
                        pos = m.end()
                    rest = cl[pos:]
                    # rest continues until next timestamp; handled as pre of next iteration
                    # trailing text after last timestamp:
                    # find its own start = last timestamp
                    if rest.strip():
                        last_ts = None
                        for m in _TIME_TAG_RE.finditer(cl):
                            last_ts = _parse_ts(m.group(1))
                        if last_ts is not None:
                            segments.append((last_ts, cue_end, rest))
                        else:
                            segments.append((cue_start, cue_end, rest))
                else:
                    # plain line inside a timed cue: skip if cue already has timed content (roll-up duplicate)
                    if not timed_found and cl.strip():
                        segments.append((cue_start, cue_end, cl))
            # if no timed pieces were extracted but cue has text, keep whole cue
            if not timed_found:
                joined = " ".join(cl for cl in cue_lines if cl.strip())
                if not joined:
                    # remove the plain segments we just added to avoid duplicates
                    pass
        else:
            i += 1

    if not segments:
        return []

    # Plain (untimed) cues are stored as whole-cue segments; timed ones are fragments of a cue.
    # Sort stable by start time and expand text into words.
    segments.sort(key=lambda s: s[0])
    words: list[dict] = []
    for idx, (st, en, text) in enumerate(segments):
        cleaned = _clean_caption_text(text)
        if not cleaned:
            continue
        toks = cleaned.split()
        if not toks:
            continue
        # end = min(cue end, next segment start) for timed fragments
        next_start = segments[idx + 1][0] if idx + 1 < len(segments) else en
        seg_end = max(st + 0.05, min(en, next_start) if next_start > st else en)
        span = max(0.05, seg_end - st)
        total_chars = sum(len(t) for t in toks) + max(0, len(toks) - 1)
        cursor = st
        for t in toks:
            wdur = span * ((len(t) + 1) / max(1, total_chars + 1))
            w_end = min(seg_end, cursor + wdur)
            low = re.sub(r"[^\w']+", "", t.lower())
            # de-duplicate roll-up repeats from YouTube auto captions
            dup = False
            if words and words[-1]["w"].lower() == t.lower() and (cursor - words[-1]["s"]) < 1.6:
                dup = True
            if words and low and words[-1].get("_low") == low and (cursor - words[-1]["s"]) < 0.9:
                dup = True
            if not dup and low:
                words.append({"w": t, "s": round(cursor, 3), "e": round(max(cursor + 0.04, w_end), 3), "_low": low})
            cursor = min(seg_end, cursor + wdur)

    # merge overlaps / monotonic cleanup
    clean: list[dict] = []
    for w in words:
        if clean and w["s"] < clean[-1]["s"]:
            w["s"] = clean[-1]["s"]
        if clean and w["s"] == clean[-1]["s"] and w.get("_low") == clean[-1].get("_low"):
            continue
        clean.append(w)
    for i, w in enumerate(clean):
        w.pop("_low", None)
        if i + 1 < len(clean) and clean[i + 1]["s"] > w["s"]:
            w["e"] = round(max(w["s"] + 0.04, min(w["e"], clean[i + 1]["s"])), 3)
        if w["e"] <= w["s"]:
            w["e"] = round(w["s"] + 0.08, 3)
    return clean


def _pick_sub_langs(info: dict) -> tuple[str | None, bool]:
    """Return (lang_key, is_auto). Prefer manual captions, then auto captions."""
    def choose(table: dict) -> str | None:
        if not table:
            return None
        keys = list(table.keys())
        for pref in ("en", "en-US", "en-GB", "en-orig"):
            for k in keys:
                if k == pref or k.startswith(pref + "-") or k.startswith(pref):
                    return k
        return keys[0]

    manual = choose(info.get("subtitles") or {})
    if manual:
        return manual, False
    auto = choose(info.get("automatic_captions") or {})
    if auto:
        return auto, True
    return None, False


def download_youtube(url: str, out_dir: Path, progress_cb=None) -> dict:
    """Download an mp4 (<=1080p) into out_dir and return metadata."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    state = {"stage": "fetching", "percent": 0.0}

    def hook(d):
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            if total:
                state["percent"] = min(1.0, done / total)
            if progress_cb:
                progress_cb(state["stage"], state["percent"])
        elif d.get("status") == "finished":
            state["percent"] = 1.0
            if progress_cb:
                progress_cb(state["stage"], 1.0)

    opts = {
        "format": (
            "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
            "b[height<=1080][ext=mp4]/"
            "bv*[height<=1080]+ba/b[height<=1080]/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [hook],
        "overwrites": True,
    }
    import os

    cookies_browser = os.environ.get("CLIPFORGE_COOKIES_FROM_BROWSER")
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    # Hosted deployments can't read a browser profile; a Netscape cookies.txt file works instead.
    cookies_file = os.environ.get("CLIPFORGE_COOKIES_FILE")
    if cookies_file and os.path.exists(cookies_file):
        opts["cookiefile"] = cookies_file

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)

    if info and info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise RuntimeError("playlist has no playable entries")
        info = entries[0]

    video_path = None
    for cand in ("source.mp4", "source.mkv", "source.webm"):
        p = out_dir / cand
        if p.exists() and p.stat().st_size > 0:
            video_path = p
            break
    if video_path is None:
        found = sorted(out_dir.glob("source.*"), key=lambda p: p.stat().st_mtime, reverse=True)
        found = [p for p in found if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")]
        if found:
            video_path = found[0]
    if video_path is None:
        raise RuntimeError("yt-dlp finished but no video file was produced")

    sub_text = None
    sub_kind = None
    sub_lang, is_auto = _pick_sub_langs(info or {})
    if sub_lang:
        table = (info.get("automatic_captions") if is_auto else info.get("subtitles")) or {}
        entries = table.get(sub_lang) or []
        # prefer vtt / json3-free plain vtt
        vtt_entry = next((e for e in entries if str(e.get("ext")) == "vtt"), None)
        if vtt_entry is None and entries:
            vtt_entry = next((e for e in entries if "vtt" in str(e.get("url", ""))), entries[0])
        if vtt_entry and vtt_entry.get("url"):
            try:
                import httpx

                r = httpx.get(vtt_entry["url"], timeout=30, follow_redirects=True)
                if r.status_code == 200 and "WEBVTT" in r.text[:200]:
                    sub_text = r.text
                    sub_kind = f"{'auto' if is_auto else 'manual'}:{sub_lang}"
            except Exception:
                sub_text = None

    return {
        "video_path": str(video_path),
        "title": (info or {}).get("title") or "YouTube video",
        "duration": (info or {}).get("duration") or 0,
        "width": (info or {}).get("width") or 0,
        "height": (info or {}).get("height") or 0,
        "uploader": (info or {}).get("uploader") or "",
        "subtitle_vtt": sub_text,
        "subtitle_kind": sub_kind,
        "webpage_url": (info or {}).get("webpage_url") or url,
    }
