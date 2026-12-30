"""Clip planning (EDL + captions) and FFmpeg export rendering."""
from __future__ import annotations

import math
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import captions, faces
from .config import ASPECTS, EXPORTS_DIR, FONTS_DIR, ffmpeg_exe
from .textutils import (
    FILLER_WORDS,
    build_sentences,
    clean_word,
    fmt_clock,
    join_words,
    time_to_srt,
)

_lock = threading.Lock()
_filter_flag: str | None = None


def _filter_complex_flag() -> str:
    """FFmpeg 7+ took `-/filter_complex file`; older builds (e.g. Debian bookworm) need `-filter_complex_script`."""
    global _filter_flag
    if _filter_flag is None:
        flag = "-/filter_complex"
        try:
            out = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, text=True, timeout=15)
            m = re.search(r"ffmpeg version n?(\d+)\.", out.stdout or "")
            if m and int(m.group(1)) < 7:
                flag = "-filter_complex_script"
        except Exception:
            pass
        _filter_flag = flag
    return _filter_flag

DEFAULT_SPEC = {
    "clip_id": "custom",
    "start": 0.0,
    "end": 30.0,
    "aspect": "9:16",
    "reframe": "auto",
    "style": "bold",
    "accent": "#FF5A1F",
    "font_scale": 1.0,
    "uppercase": None,
    "cut_silences": False,
    "silence_ms": 550,
    "cut_fillers": False,
    "hook_teaser": False,
    "punch_in": False,
    "loudnorm": True,
    "crop_offset": 0.0,
    "word_edits": {},
}


def normalize_spec(spec: dict | None) -> dict:
    s = dict(DEFAULT_SPEC)
    s.update(spec or {})
    if s["aspect"] not in ASPECTS:
        s["aspect"] = "9:16"
    if s["reframe"] not in ("auto", "split", "gaming", "screen", "center", "fit"):
        s["reframe"] = "auto"
    if s["style"] not in ("bold", "box", "glow", "karaoke", "clean", "pop", "off"):
        s["style"] = "bold"
    try:
        s["start"] = max(0.0, float(s["start"]))
        s["end"] = max(s["start"] + 0.5, float(s["end"]))
    except Exception:
        s["start"], s["end"] = 0.0, 30.0
    try:
        s["font_scale"] = max(0.6, min(1.8, float(s["font_scale"])))
    except Exception:
        s["font_scale"] = 1.0
    try:
        s["crop_offset"] = max(-0.45, min(0.45, float(s["crop_offset"])))
    except Exception:
        s["crop_offset"] = 0.0
    try:
        s["silence_ms"] = max(250, min(3000, int(s["silence_ms"])))
    except Exception:
        s["silence_ms"] = 550
    if not isinstance(s.get("word_edits"), dict):
        s["word_edits"] = {}
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(s.get("accent", ""))):
        s["accent"] = "#FF5A1F"
    return s


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not ranges:
        return []
    ranges = sorted(ranges)
    out = [ranges[0]]
    for a, b in ranges[1:]:
        if a <= out[-1][1] + 0.01:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _subtract(ranges: list[tuple[float, float]], cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cuts = _merge(cuts)
    result: list[tuple[float, float]] = []
    for a, b in ranges:
        cur = [(a, b)]
        for c, d in cuts:
            nxt = []
            for x, y in cur:
                if d <= x or c >= y:
                    nxt.append((x, y))
                    continue
                if c > x:
                    nxt.append((x, min(c, y)))
                if d < y:
                    nxt.append((max(d, x), y))
            cur = nxt
        result.extend(cur)
    return [(a, b) for a, b in result if b - a > 0.06]


def _shrink_rect(rect: list[float], zoom: float = 1.05) -> list[float]:
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    nw, nh = w / zoom, h / zoom
    nx = min(max(0.0, cx - nw / 2), 1.0 - nw)
    ny = min(max(0.0, cy - nh / 2), 1.0 - nh)
    return [round(nx, 4), round(ny, 4), round(nw, 4), round(nh, 4)]


def compute_plan(project: dict, raw_spec: dict | None) -> dict:
    spec = normalize_spec(raw_spec)
    words: list[dict] = project.get("words") or []
    duration = float(project.get("duration") or (words[-1]["e"] if words else 0.0))
    src_w = int(project.get("width") or 1920)
    src_h = int(project.get("height") or 1080)
    lang = project.get("language") or None
    track = project.get("face_track") or {}

    start = max(0.0, min(spec["start"], duration))
    end = max(start + 0.5, min(spec["end"], duration))
    clip_words = [w for w in words if w["e"] > start + 0.001 and w["s"] < end - 0.001]
    # snap to word boundaries when close so cuts never land mid-syllable
    if clip_words:
        if abs(clip_words[0]["s"] - start) < 0.35:
            start = max(0.0, min(start, clip_words[0]["s"]))
        if abs(clip_words[-1]["e"] - end) < 0.35:
            end = min(duration, max(end, clip_words[-1]["e"]))

    kept: list[tuple[float, float]] = [(start, end)]
    cuts: list[tuple[float, float]] = []
    if clip_words and (spec["cut_silences"] or spec["cut_fillers"]):
        gap_cuts = []
        if spec["cut_silences"]:
            thresh = spec["silence_ms"] / 1000.0
            for a, b in zip(clip_words, clip_words[1:]):
                gap = b["s"] - a["e"]
                if gap > thresh:
                    c0 = a["e"] + 0.12
                    c1 = b["s"] - 0.08
                    if c1 - c0 > 0.12:
                        gap_cuts.append((c0, c1))
        if spec["cut_fillers"]:
            for w in clip_words:
                if clean_word(w["w"]) in FILLER_WORDS:
                    gap_cuts.append((max(start, w["s"] - 0.05), min(end, w["e"] + 0.09)))
        if gap_cuts:
            cuts = _merge([(max(start, c), min(end, d)) for c, d in gap_cuts if d > c])
            kept = _subtract(kept, cuts)
    if not kept:
        kept = [(start, end)]
        cuts = []

    pieces: list[tuple[float, float, float]] = []
    t_acc = 0.0
    for a, b in kept:
        pieces.append((a, b, round(t_acc, 4)))
        t_acc += b - a
    base_duration = round(t_acc, 4)

    edits = spec["word_edits"]
    base_words: list[dict] = []
    for idx, w in enumerate(words):
        if w["e"] <= start + 0.001 or w["s"] >= end - 0.001:
            continue
        display = str(edits.get(str(idx), w["w"]))
        for a, b, o in pieces:
            os_ = max(w["s"], a)
            oe = min(w["e"], b)
            if oe - os_ > 0.025:
                base_words.append(
                    {
                        "i": idx,
                        "w": w["w"],
                        "t": display,
                        "s": round(o + (os_ - a), 3),
                        "e": round(o + (oe - a), 3),
                    }
                )
    base_words.sort(key=lambda x: (x["s"], x["e"]))

    mode = spec["reframe"]
    raw_segs: list[dict] = []
    for a, b, o in pieces:
        shots = faces.plan_shots(track, a, b, mode, spec["aspect"], src_w, src_h, spec["crop_offset"])
        for shot in shots:
            st = max(a, float(shot["t0"]))
            et = min(b, float(shot["t1"]))
            if et - st < 0.04:
                continue
            raw_segs.append(
                {
                    "src_start": round(st, 3),
                    "src_end": round(et, 3),
                    "out_start": round(o + (st - a), 3),
                    "out_end": round(o + (et - a), 3),
                    "layout": shot.get("layout", "single"),
                    "rect": shot.get("rect"),
                    "rect2": shot.get("rect2"),
                }
            )
    # fix gaps/rounding: make segments contiguous in output time
    if raw_segs:
        raw_segs[0]["out_start"] = 0.0
        for i in range(1, len(raw_segs)):
            raw_segs[i]["out_start"] = raw_segs[i - 1]["out_end"]
        raw_segs[-1]["out_end"] = base_duration

    if spec["punch_in"]:
        for i, seg in enumerate(raw_segs):
            if i % 2 == 1 and seg["layout"] != "fit":
                if seg.get("rect"):
                    seg["rect"] = _shrink_rect(seg["rect"])
                if seg.get("rect2"):
                    seg["rect2"] = _shrink_rect(seg["rect2"])

    # optional 3s hook teaser: prepend the climax of the clip
    if spec["hook_teaser"] and base_duration > 4.5 and raw_segs:
        tail_len = 3.0
        tail_start = base_duration - tail_len
        tail_segs = []
        for seg in raw_segs:
            if seg["out_end"] > tail_start + 0.001:
                st_out = max(seg["out_start"], tail_start)
                delta = st_out - seg["out_start"]
                tail_segs.append(
                    {
                        **seg,
                        "src_start": round(seg["src_start"] + delta, 3),
                        "out_start": round(st_out - tail_start, 3),
                        "out_end": round(seg["out_end"] - tail_start, 3),
                    }
                )
        if tail_segs:
            tail_segs[0]["out_start"] = 0.0
            tail_segs[-1]["out_end"] = tail_len
            main_segs = [
                {**seg, "out_start": round(seg["out_start"] + tail_len, 3), "out_end": round(seg["out_end"] + tail_len, 3)}
                for seg in raw_segs
            ]
            segs = tail_segs + main_segs
            tail_words = []
            for w in base_words:
                if w["e"] > tail_start + 0.02:
                    s2 = max(0.0, w["s"] - tail_start)
                    e2 = min(tail_len, w["e"] - tail_start)
                    if e2 - s2 > 0.03:
                        tail_words.append({**w, "s": round(s2, 3), "e": round(e2, 3)})
            final_words = tail_words + [
                {**w, "s": round(w["s"] + tail_len, 3), "e": round(w["e"] + tail_len, 3)} for w in base_words
            ]
            final_duration = round(base_duration + tail_len, 4)
        else:
            segs, final_words, final_duration = raw_segs, base_words, base_duration
    else:
        segs, final_words, final_duration = raw_segs, base_words, base_duration

    W, H = ASPECTS[spec["aspect"]]
    plan = {
        "clip_id": spec["clip_id"],
        "duration": round(final_duration, 3),
        "base_duration": round(base_duration, 3),
        "aspect": spec["aspect"],
        "W": W,
        "H": H,
        "fps": _fps(project),
        "style": spec["style"],
        "accent": spec["accent"],
        "font_scale": spec["font_scale"],
        "uppercase": spec["uppercase"],
        "hook_teaser": bool(spec["hook_teaser"] and final_duration > base_duration + 0.1),
        "punch_in": spec["punch_in"],
        "loudnorm": spec["loudnorm"],
        "reframe": spec["reframe"],
        "segments": segs,
        "words": final_words,
        "kept": [[round(a, 3), round(b, 3)] for a, b in kept],
        "cuts": [[round(c, 3), round(d, 3)] for c, d in cuts],
        "start": round(start, 3),
        "end": round(end, 3),
        "lang": lang,
    }
    return plan


def _fps(project: dict) -> int:
    try:
        fps = float(project.get("fps") or 30)
    except Exception:
        fps = 30.0
    if fps < 20 or fps > 60:
        fps = 30.0
    # normalise odd rates (e.g. 29.97) to a clean constant
    return int(round(fps))


def ass_for_plan(plan: dict) -> str:
    return captions.build_ass(
        plan["words"],
        style=plan["style"],
        accent=plan["accent"],
        W=plan["W"],
        H=plan["H"],
        font_scale=plan["font_scale"],
        uppercase=plan["uppercase"],
        aspect=plan["aspect"],
        lang=plan.get("lang"),
    )


def srt_for_plan(plan: dict) -> str:
    return captions.build_srt(plan["words"], style=plan["style"], lang=plan.get("lang"))


def suggest_caption(plan: dict, title: str = "") -> str:
    stop = {
        "the", "and", "that", "this", "with", "have", "from", "your", "just", "like",
        "what", "when", "they", "them", "were", "will", "would", "could", "should",
        "there", "their", "about", "into", "over", "then", "than", "very", "really",
        "actually", "because", "been", "being", "some", "more", "most", "much", "here",
        "dont", "didnt", "doesnt", "isnt", "youre", "youve", "thats", "going", "gonna",
    }
    counts: dict[str, int] = {}
    for w in plan["words"]:
        cw = clean_word(w.get("t") or w.get("w") or "")
        if len(cw) >= 4 and cw not in stop:
            counts[cw] = counts.get(cw, 0) + 1
    tags = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]
    base = (title or "Watch this").strip().rstrip(".!?")
    hashtags = " ".join([f"#{t}" for t in tags] + ["#shorts", "#reels", "#viral"])
    return f"{base}\n\n{hashtags}"


# ---------------------------------------------------------------------------
# FFmpeg export
# ---------------------------------------------------------------------------

def _crop_px(rect: list[float], sw: int, sh: int) -> tuple[int, int, int, int]:
    x = int(round(rect[0] * sw))
    y = int(round(rect[1] * sh))
    w = int(round(rect[2] * sw))
    h = int(round(rect[3] * sh))
    w = max(2, min(sw, w - (w % 2)))
    h = max(2, min(sh, h - (h % 2)))
    x = max(0, min(x, sw - w))
    y = max(0, min(y, sh - h))
    x -= x % 2
    y -= y % 2
    return x, y, w, h


def _escape_filter_path(p: str) -> str:
    return p.replace("\\", "/").replace(":", "\\:")


def build_filter_script(plan: dict, project: dict, src_name: str, has_captions: bool) -> str:
    W, H = plan["W"], plan["H"]
    fps = plan["fps"]
    sw, sh = int(project.get("width") or 1920), int(project.get("height") or 1080)
    segs = plan["segments"]
    lines: list[str] = []
    v_labels, a_labels = [], []

    for i, seg in enumerate(segs):
        s0, s1 = seg["src_start"], seg["src_end"]
        base = f"[0:v]trim=start={s0:.3f}:end={s1:.3f},setpts=PTS-STARTPTS"
        layout = seg.get("layout", "single")
        v = f"v{i}"
        if layout == "fit":
            lines.append(f"{base},split=2[fa{i}][fb{i}]")
            lines.append(f"[fa{i}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=24:2[fbg{i}]")
            lines.append(f"[fb{i}]scale={W}:{H}:force_original_aspect_ratio=decrease[fgs{i}]")
            lines.append(f"[fbg{i}][fgs{i}]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={fps},format=yuv420p[{v}]")
        elif layout == "split" and seg.get("rect") and seg.get("rect2"):
            x1, y1, w1, h1 = _crop_px(seg["rect"], sw, sh)
            x2, y2, w2, h2 = _crop_px(seg["rect2"], sw, sh)
            hh = (H // 2) - ((H // 2) % 2)
            lines.append(f"{base},split=2[sa{i}][sb{i}]")
            lines.append(f"[sa{i}]crop={w1}:{h1}:{x1}:{y1},scale={W}:{hh}:flags=lanczos,setsar=1,format=yuv420p[st{i}]")
            lines.append(f"[sb{i}]crop={w2}:{h2}:{x2}:{y2},scale={W}:{H - hh}:flags=lanczos,setsar=1,format=yuv420p[sb2{i}]")
            lines.append(f"[st{i}][sb2{i}]vstack=inputs=2,fps={fps},format=yuv420p[{v}]")
        elif layout in ("gaming", "screen") and seg.get("rect") and seg.get("rect2"):
            x1, y1, w1, h1 = _crop_px(seg["rect"], sw, sh)
            x2, y2, w2, h2 = _crop_px(seg["rect2"], sw, sh)
            top_frac = 0.40 if layout == "gaming" else 0.68
            ht = int(round(H * top_frac / 2.0)) * 2
            hb = H - ht
            lines.append(f"{base},split=2[ga{i}][gb{i}]")
            lines.append(f"[ga{i}]crop={w1}:{h1}:{x1}:{y1},scale={W}:{ht}:flags=lanczos,setsar=1,format=yuv420p[gt{i}]")
            lines.append(f"[gb{i}]crop={w2}:{h2}:{x2}:{y2},scale={W}:{hb}:flags=lanczos,setsar=1,format=yuv420p[gb2{i}]")
            lines.append(f"[gt{i}][gb2{i}]vstack=inputs=2,fps={fps},format=yuv420p[{v}]")
        else:
            if seg.get("rect"):
                x, y, w, h = _crop_px(seg["rect"], sw, sh)
                lines.append(f"{base},crop={w}:{h}:{x}:{y},scale={W}:{H}:flags=lanczos,setsar=1,fps={fps},format=yuv420p[{v}]")
            else:
                lines.append(f"{base},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={fps},format=yuv420p[{v}]")
        lines.append(f"[0:a]atrim=start={s0:.3f}:end={s1:.3f},asetpts=PTS-STARTPTS,aresample=48000[a{i}]")
        v_labels.append(f"[{v}]")
        a_labels.append(f"[a{i}]")

    n = len(segs)
    lines.append("".join(v_labels) + f"concat=n={n}:v=1:a=0[vcat]")
    lines.append("".join(a_labels) + f"concat=n={n}:v=0:a=1[acat]")
    if plan.get("loudnorm"):
        lines.append("[acat]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    else:
        lines.append("[acat]aresample=48000[aout]")
    if has_captions:
        fonts = _escape_filter_path(str(FONTS_DIR))
        lines.append(f"[vcat]ass=filename=captions.ass:fontsdir='{fonts}'[vout]")
    else:
        lines.append("[vcat]null[vout]")
    return ";\n".join(lines) + "\n"


def export_clip(project: dict, raw_spec: dict | None, progress_cb=None) -> dict:
    """Render the clip to an MP4. Returns {path, srt_path, plan, ass_path, export_id}."""
    spec = normalize_spec(raw_spec)
    plan = compute_plan(project, spec)
    if not plan["segments"]:
        raise RuntimeError("nothing to render: no words found in this range")

    export_id = "e_" + uuid.uuid4().hex[:12]
    export_dir = EXPORTS_DIR / export_id
    export_dir.mkdir(parents=True, exist_ok=True)
    out_path = export_dir / "clip.mp4"
    src_path = Path(project.get("video_path") or "")
    if not src_path.is_absolute():
        src_path = (Path(__file__).resolve().parent.parent / src_path)
    if not src_path.exists():
        raise FileNotFoundError(f"source video missing: {src_path}")

    has_captions = spec["style"] != "off" and bool(plan["words"])
    ass_path = export_dir / "captions.ass"
    if has_captions:
        ass_path.write_text(ass_for_plan(plan), encoding="utf-8")
    filter_path = export_dir / "filter.txt"
    filter_path.write_text(build_filter_script(plan, project, src_path.name, has_captions), encoding="utf-8")
    srt_path = export_dir / "captions.srt"
    srt_path.write_text(srt_for_plan(plan), encoding="utf-8")

    # ffmpeg sees the host's core count even when the container is capped at 0.1 CPU;
    # default thread/frame buffering at 1080x1920 blows the 512 MB free-tier limit.
    from .config import LOW_MEM

    threads = ["-threads", "1", "-filter_complex_threads", "1"] if LOW_MEM else []
    x264_extra = (
        ["-x264-params", "rc-lookahead=10:sync-lookahead=0:lookahead_threads=1"]
        if LOW_MEM else []
    )
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-progress", "pipe:1", "-i", str(src_path),
        *threads[:2],
        _filter_complex_flag(), "filter.txt",
        "-map", "[vout]", "-map", "[aout]",
        *threads[2:],
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        *x264_extra,
        "-pix_fmt", "yuv420p", "-r", str(plan["fps"]),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-movflags", "+faststart", "-shortest", "clip.mp4",
    ]
    total = max(0.1, float(plan["duration"]))
    proc = subprocess.Popen(
        cmd, cwd=str(export_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, bufsize=1,
    )
    last_err = ""
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("out_time_ms="):
                try:
                    val = int(line.split("=", 1)[1]) / 1_000_000.0
                    if progress_cb:
                        progress_cb(max(0.0, min(0.99, val / total)))
                except Exception:
                    pass
            elif line.startswith("out_time_us="):
                try:
                    val = int(line.split("=", 1)[1]) / 1_000_000.0
                    if progress_cb:
                        progress_cb(max(0.0, min(0.99, val / total)))
                except Exception:
                    pass
        stderr = proc.stderr.read() if proc.stderr else ""
        code = proc.wait()
        last_err = stderr
    except Exception:
        proc.kill()
        raise
    if code != 0 or not out_path.exists() or out_path.stat().st_size < 1024:
        raise RuntimeError("ffmpeg export failed: " + (last_err or "")[-800:])
    if progress_cb:
        progress_cb(1.0)

    # sanity check that the file is playable
    try:
        from . import media
        info = media.probe(out_path)
    except Exception:
        info = {}

    return {
        "export_id": export_id,
        "path": str(out_path),
        "srt_path": str(srt_path),
        "ass_path": str(ass_path) if has_captions else None,
        "plan": plan,
        "info": info,
        "src_name": src_path.name,
    }
