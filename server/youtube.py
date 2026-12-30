"""YouTube link support via yt-dlp: video download + VTT caption parsing."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from urllib.parse import quote
from pathlib import Path

from .config import DATA_DIR, ffmpeg_exe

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


# Errors that mean "this exit IP is being challenged" — worth another player client
# or cookies. Anything else (private video, removed, bad URL) fails immediately.
_RETRYABLE_MARKERS = (
    "sign in to confirm",
    "not a bot",
    "login_required",
    "failed to extract any player response",
    "captcha",
    "please sign in",
    "cookies are no longer valid",
    "http error 403",
    "http error 429",
    "too many requests",
    "no player url available",
    "no video formats found",
    "requested format is not available",
    "unable to extract",
    "did not get any data blocks",
)

# YouTube treats datacenter IPs differently per client app. Try the plain defaults
# first, then the clients that historically sail through without a PO token.
_CLIENT_ATTEMPTS: list[dict] = [
    {},
    {"player_client": ["tv", "web_safari"]},
    {"player_client": ["android_vr", "web_embedded"]},
    {"player_client": ["ios", "mweb"]},
    {"player_client": ["tv_simply", "android"]},
]


def _is_retryable(msg: str) -> bool:
    low = (msg or "").lower()
    return any(m in low for m in _RETRYABLE_MARKERS)


def cookies_file_path() -> str | None:
    """Resolve the Netscape cookies.txt for YouTube.

    Order: CLIPFORGE_COOKIES_FILE -> CLIPFORGE_COOKIES_B64 (decoded to the data
    dir) -> an uploaded DATA_DIR/cookies.txt. On ephemeral hosts the base64 env
    var is the one that survives restarts; the uploaded file lives until redeploy.
    """
    env = os.environ.get("CLIPFORGE_COOKIES_FILE", "").strip()
    if env and os.path.exists(env):
        return env
    stored = DATA_DIR / "cookies.txt"
    b64 = os.environ.get("CLIPFORGE_COOKIES_B64", "").strip()
    if b64:
        try:
            raw = base64.b64decode(b64, validate=False)
            if raw and (not stored.exists() or stored.read_bytes() != raw):
                stored.write_bytes(raw)
        except Exception:
            pass
    if stored.exists() and stored.stat().st_size > 0:
        return str(stored)
    return None


def save_cookies(text: str) -> int:
    """Persist an uploaded Netscape cookies.txt to the data dir."""
    stored = DATA_DIR / "cookies.txt"
    data = (text or "").replace("\r\n", "\n").encode("utf-8")
    stored.write_bytes(data)
    return len(data)


def _clear_partials(out_dir: Path) -> None:
    for p in out_dir.glob("source.*"):
        try:
            p.unlink()
        except OSError:
            pass


# Public Invidious mirrors proxy YouTube on their own egress IP, which gets
# around datacenter bot checks. Override with CLIPFORGE_INVIDIOUS (comma-separated).
_INVIDIOUS_DEFAULT = ("https://yt.chocolatemoo53.com",)


def _invidious_bases() -> list[str]:
    env = os.environ.get("CLIPFORGE_INVIDIOUS", "").strip()
    if env:
        return [b.strip().rstrip("/") for b in env.split(",") if b.strip()]
    return list(_INVIDIOUS_DEFAULT)


def _youtube_id(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def _fmt_height(f: dict) -> int:
    try:
        return int(f.get("height") or 0)
    except Exception:
        pass
    m = re.match(r"(\d+)", str(f.get("qualityLabel") or f.get("resolution") or ""))
    return int(m.group(1)) if m else 0


def _download_stream(client, urls: list[str], dest: Path, on_bytes=None) -> int:
    """Download the first URL that works (direct googlevideo first, mirror proxy second)."""
    last = "no stream URLs"
    for url in urls:
        if not url:
            continue
        written = 0
        try:
            with client.stream("GET", url) as r:
                if r.status_code >= 400:
                    try:
                        body = next(r.iter_bytes(512), b"")
                    except Exception:
                        body = b""
                    last = f"stream HTTP {r.status_code} {body[:120]!r}"
                    continue
                with open(dest, "wb") as fh:
                    for chunk in r.iter_bytes(262144):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        written += len(chunk)
                        if on_bytes:
                            on_bytes(written)
            if written <= 0:
                last = "empty stream"
                continue
            return written
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:140]
            continue
    raise RuntimeError(last)


_ALLORIGINS_GET = "https://api.allorigins.win/get?url="


def _relay_json(client, url: str) -> dict:
    """Fetch JSON via api.allorigins.win when the origin blocks this server's IP."""
    rr = client.get(_ALLORIGINS_GET + quote(url, safe=""), timeout=60)
    rr.raise_for_status()
    body = rr.json()
    data = body.get("contents") if isinstance(body, dict) else body
    for _ in range(3):
        if not isinstance(data, str):
            break
        data = json.loads(data)
    if not isinstance(data, dict) or data.get("type") == "error":
        raise RuntimeError(f"relay returned no data: {str(body)[:120]}")
    return data


def _fetch_invidious_info(client, base: str, vid: str) -> dict:
    """Invidious video JSON: direct, then through the relay if Cloudflare blocked us."""
    try:
        r = client.get(f"{base}/api/v1/videos/{vid}")
        if r.status_code == 200:
            info = r.json()
            if isinstance(info, dict) and info.get("type") != "error":
                return info
    except Exception:
        pass
    return _relay_json(client, f"{base}/api/v1/videos/{vid}")


def _mux_av(video_only: Path, audio_only: Path, out_path: Path) -> None:
    base = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(video_only), "-i", str(audio_only)]
    tail = ["-movflags", "+faststart", str(out_path)]
    # Stream-copy first (h264 + aac is the normal case); transcode only if the codecs don't fit MP4.
    attempts = [
        ["-c", "copy"] + tail,
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "160k"] + tail,
    ]
    last = ""
    for args in attempts:
        proc = subprocess.run(base + args, capture_output=True, text=True, timeout=900)
        if proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0:
            return
        last = (proc.stderr or "").strip()[-300:]
    raise RuntimeError(f"ffmpeg mux failed: {last}")


def _download_via_invidious(url: str, out_dir: Path, progress_cb=None) -> dict:
    """Fallback: fetch the streams through an Invidious instance when YouTube blocks this IP."""
    import httpx

    vid = _youtube_id(url)
    if not vid:
        raise RuntimeError("not a YouTube video URL")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept": "*/*",
    }
    last_err = "no Invidious instance configured"
    with httpx.Client(headers=headers, follow_redirects=True, timeout=httpx.Timeout(45.0, connect=20.0)) as client:
        for base in _invidious_bases():
            try:
                info = _fetch_invidious_info(client, base, vid)

                adaptive = info.get("adaptiveFormats") or []
                vids = [f for f in adaptive if str(f.get("type", "")).startswith("video/")]
                auds = [f for f in adaptive if str(f.get("type", "")).startswith("audio/")]

                def _vkey(f: dict):
                    t = str(f.get("type", ""))
                    return (_fmt_height(f), 1 if ("mp4" in t and "avc1" in t) else 0, int(f.get("bitrate") or 0))

                def _akey(f: dict):
                    t = str(f.get("type", ""))
                    return (1 if "mp4" in t else 0, int(f.get("bitrate") or 0))

                vids_ok = [f for f in vids if 0 < _fmt_height(f) <= 1080] or vids
                vpick = max(vids_ok, key=_vkey) if vids_ok else None
                apick = max(auds, key=_akey) if auds else None

                combined = None
                if not (vpick and apick):
                    fs = [f for f in (info.get("formatStreams") or []) if str(f.get("type", "")).startswith("video/")]
                    fs = [f for f in fs if 0 < _fmt_height(f) <= 1080] or fs
                    combined = max(fs, key=_vkey) if fs else None

                if not vpick and not combined:
                    last_err = f"{base}: no playable video formats"
                    continue

                total_expected = 0
                got = {"v": 0, "a": 0}
                if combined:
                    total_expected = int(combined.get("clen") or 0)

                    def _cb_c(n, _t=total_expected):
                        got["v"] = n
                        if progress_cb and _t:
                            progress_cb("fetching", min(1.0, n / _t))
                else:
                    total_expected = int(vpick.get("clen") or 0) + int((apick or {}).get("clen") or 0)

                    def _cb_v(n, _t=total_expected):
                        got["v"] = n
                        if progress_cb and _t:
                            progress_cb("fetching", min(1.0, (got["v"] + got["a"]) / _t))

                    def _cb_a(n, _t=total_expected):
                        got["a"] = n
                        if progress_cb and _t:
                            progress_cb("fetching", min(1.0, (got["v"] + got["a"]) / _t))

                vtmp = out_dir / "_inv_video.tmp"
                atmp = out_dir / "_inv_audio.tmp"
                out_path = out_dir / "source.mp4"
                try:
                    # googlevideo CDN URLs are not IP-bound: try the direct URL first (fast),
                    # fall back to the instance's own proxy for the same itag.
                    def _urls(fmt: dict) -> list[str]:
                        itag = fmt.get("itag")
                        return [fmt.get("url"), f"{base}/latest_version?id={vid}&itag={itag}&local=true"]

                    if combined:
                        _download_stream(client, _urls(combined), out_path, _cb_c)
                    else:
                        _download_stream(client, _urls(vpick), vtmp, _cb_v)
                        if apick:
                            _download_stream(client, _urls(apick), atmp, _cb_a)
                            _mux_av(vtmp, atmp, out_path)
                        else:
                            shutil.move(str(vtmp), str(out_path))
                finally:
                    for p in (vtmp, atmp):
                        try:
                            if p.exists():
                                p.unlink()
                        except OSError:
                            pass

                sub_text = None
                sub_kind = None
                caps = info.get("captions") or []
                pick = next((c for c in caps if str(c.get("language_code", "")).lower().startswith("en")),
                            caps[0] if caps else None)
                if pick and pick.get("label"):
                    cap_url = f"{base}/api/v1/captions/{vid}?label={quote(str(pick['label']))}"
                    try:
                        cr = client.get(cap_url, timeout=30)
                        if cr.status_code == 200 and "WEBVTT" in cr.text[:300]:
                            sub_text = cr.text
                    except Exception:
                        pass
                    if not sub_text:
                        try:
                            body = client.get(_ALLORIGINS_GET + quote(cap_url, safe=""), timeout=45).json()
                            txt = body.get("contents") if isinstance(body, dict) else None
                            if isinstance(txt, str) and "WEBVTT" in txt[:300]:
                                sub_text = txt
                        except Exception:
                            pass
                    if sub_text:
                        sub_kind = f"invidious:{pick.get('language_code') or 'en'}"

                return {
                    "video_path": str(out_path),
                    "title": info.get("title") or "YouTube video",
                    "duration": info.get("lengthSeconds") or 0,
                    "width": 0,
                    "height": 0,
                    "uploader": info.get("author") or "",
                    "subtitle_vtt": sub_text,
                    "subtitle_kind": sub_kind,
                    "webpage_url": url,
                }
            except Exception as exc:  # noqa: BLE001
                last_err = f"{base}: {str(exc)[:160]}"
                continue
    raise RuntimeError(f"every fallback failed ({last_err})")


def _is_googlevideo(u: object) -> bool:
    if not isinstance(u, str) or not u:
        return False
    m = re.match(r"https?://([^/]+)", u)
    host = (m.group(1).split("@")[-1].split(":")[0]).lower() if m else ""
    return host == "googlevideo.com" or host.endswith(".googlevideo.com")


def _allowed_mirror(base: str) -> bool:
    if not base:
        return False
    b = base.rstrip("/")
    return any(b == x.rstrip("/") for x in _invidious_bases())


def _download_from_meta(url: str, out_dir: Path, info: dict, source: str = "",
                        progress_cb=None, captions_vtt: str | None = None) -> dict:
    """Download from Invidious JSON the visitor's browser fetched (their IP passed the bot checks)."""
    import httpx

    vid = _youtube_id(url) or ""
    base = source.rstrip("/") if _allowed_mirror(source) else ""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept": "*/*",
    }

    def _vkey(f: dict):
        t = str(f.get("type", ""))
        return (_fmt_height(f), 1 if ("mp4" in t and "avc1" in t) else 0, int(f.get("bitrate") or 0))

    def _akey(f: dict):
        t = str(f.get("type", ""))
        return (1 if "mp4" in t else 0, int(f.get("bitrate") or 0))

    adaptive = [f for f in (info.get("adaptiveFormats") or []) if isinstance(f, dict)]
    vids = [f for f in adaptive if str(f.get("type", "")).startswith("video/")]
    auds = [f for f in adaptive if str(f.get("type", "")).startswith("audio/")]
    vids_ok = [f for f in vids if 0 < _fmt_height(f) <= 1080] or vids
    vpick = max(vids_ok, key=_vkey) if vids_ok else None
    apick = max(auds, key=_akey) if auds else None
    combined = None
    if not (vpick and apick):
        fs = [f for f in (info.get("formatStreams") or []) if isinstance(f, dict) and str(f.get("type", "")).startswith("video/")]
        fs = [f for f in fs if 0 < _fmt_height(f) <= 1080] or fs
        combined = max(fs, key=_vkey) if fs else None
    if not vpick and not combined:
        raise RuntimeError("no playable video formats in supplied metadata")

    def _urls(fmt: dict) -> list[str]:
        urls: list[str] = []
        u = fmt.get("url")
        if _is_googlevideo(u):
            urls.append(u)
        if base and fmt.get("itag") is not None and vid:
            urls.append(f"{base}/latest_version?id={vid}&itag={fmt.get('itag')}&local=true")
        return urls

    got = {"v": 0, "a": 0}
    if combined:
        total_expected = int(combined.get("clen") or 0)

        def _cb_c(n, _t=total_expected):
            got["v"] = n
            if progress_cb and _t:
                progress_cb("fetching", min(1.0, n / _t))
    else:
        total_expected = int(vpick.get("clen") or 0) + int((apick or {}).get("clen") or 0)

        def _cb_v(n, _t=total_expected):
            got["v"] = n
            if progress_cb and _t:
                progress_cb("fetching", min(1.0, (got["v"] + got["a"]) / _t))

        def _cb_a(n, _t=total_expected):
            got["a"] = n
            if progress_cb and _t:
                progress_cb("fetching", min(1.0, (got["v"] + got["a"]) / _t))

    vtmp = out_dir / "_inv_video.tmp"
    atmp = out_dir / "_inv_audio.tmp"
    out_path = out_dir / "source.mp4"
    sub_text = None
    sub_kind = None
    with httpx.Client(headers=headers, follow_redirects=True, timeout=httpx.Timeout(45.0, connect=20.0)) as client:
        try:
            if combined:
                _download_stream(client, _urls(combined), out_path, _cb_c)
            else:
                _download_stream(client, _urls(vpick), vtmp, _cb_v)
                if apick:
                    _download_stream(client, _urls(apick), atmp, _cb_a)
                    _mux_av(vtmp, atmp, out_path)
                else:
                    shutil.move(str(vtmp), str(out_path))
        finally:
            for p in (vtmp, atmp):
                try:
                    if p.exists():
                        p.unlink()
                except OSError:
                    pass

        caps = [c for c in (info.get("captions") or []) if isinstance(c, dict)]
        pick = next((c for c in caps if str(c.get("language_code", "")).lower().startswith("en")),
                    caps[0] if caps else None)
        if isinstance(captions_vtt, str) and "WEBVTT" in captions_vtt[:300]:
            sub_text = captions_vtt
            sub_kind = f"invidious:{(pick or {}).get('language_code') or 'en'}"
        if base and vid and not sub_text and pick and pick.get("label"):
            try:
                cr = client.get(f"{base}/api/v1/captions/{vid}?label={quote(str(pick['label']))}", timeout=30)
                if cr.status_code == 200 and "WEBVTT" in cr.text[:300]:
                    sub_text = cr.text
                    sub_kind = f"invidious:{pick.get('language_code') or 'en'}"
            except Exception:
                pass

    return {
        "video_path": str(out_path),
        "title": info.get("title") or "YouTube video",
        "duration": info.get("lengthSeconds") or 0,
        "width": 0,
        "height": 0,
        "uploader": info.get("author") or "",
        "subtitle_vtt": sub_text,
        "subtitle_kind": sub_kind,
        "webpage_url": url,
    }


def download_youtube(url: str, out_dir: Path, progress_cb=None,
                     invidious_meta: dict | None = None, invidious_source: str | None = None,
                     invidious_captions: str | None = None) -> dict:
    """Download an mp4 (<=1080p) into out_dir and return metadata.

    Order: Invidious JSON supplied by the visitor's browser (their residential IP
    passes bot checks) -> yt-dlp rotating player clients (and cookies, when
    present) -> server-side Invidious mirror. Raises RuntimeError with a short,
    user-facing hint if every route is challenged.
    """
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)

    if isinstance(invidious_meta, dict):
        try:
            return _download_from_meta(url, out_dir, invidious_meta, invidious_source or "",
                                       progress_cb=progress_cb, captions_vtt=invidious_captions)
        except Exception as exc:  # noqa: BLE001 - fall through to the server-side routes
            print(f"[youtube] browser-meta download failed: {exc}", flush=True)
            _clear_partials(out_dir)

    format_sel = (
        "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/"
        "b[height<=1080][ext=mp4]/"
        "bv*[height<=1080]+ba/b[height<=1080]/b"
    )

    cookies = cookies_file_path()
    cookie_rounds: list[str | None] = [None]
    if cookies:
        cookie_rounds.append(cookies)

    browser = os.environ.get("CLIPFORGE_COOKIES_FROM_BROWSER")
    last_error = "unknown error"
    info = None
    for cookie_file in cookie_rounds:
        for client in _CLIENT_ATTEMPTS:
            state = {"stage": "fetching", "percent": 0.0}

            def hook(d, _state=state):
                if d.get("status") == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    done = d.get("downloaded_bytes") or 0
                    if total:
                        _state["percent"] = min(1.0, done / total)
                    if progress_cb:
                        progress_cb(_state["stage"], _state["percent"])
                elif d.get("status") == "finished":
                    _state["percent"] = 1.0
                    if progress_cb:
                        progress_cb(_state["stage"], 1.0)

            opts = {
                "format": format_sel,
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
                "socket_timeout": 30,
            }
            if client:
                opts["extractor_args"] = {"youtube": {"player_client": client["player_client"]}}
            if cookie_file:
                opts["cookiefile"] = cookie_file
            elif browser:
                opts["cookiesfrombrowser"] = (browser,)

            _clear_partials(out_dir)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                last_error = ""
                break
            except Exception as exc:  # noqa: BLE001 - yt-dlp raises DownloadError
                last_error = str(exc)
                if not _is_retryable(last_error):
                    break
        if info is not None and last_error == "":
            break
        if last_error and not _is_retryable(last_error):
            break

    if info is None or last_error:
        # Direct extraction failed (usually an IP-level bot check). Try an Invidious
        # mirror before giving up; it fetches from the mirror's own address.
        try:
            return _download_via_invidious(url, out_dir, progress_cb=progress_cb)
        except Exception as inv_exc:  # noqa: BLE001
            if _is_retryable(last_error):
                raise RuntimeError(
                    "YouTube blocked this server's IP (bot check) and the fallback mirror failed. "
                    "Upload the video file directly instead, or paste YouTube cookies in Settings."
                ) from inv_exc
            raise RuntimeError(last_error or "YouTube download failed") from inv_exc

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
