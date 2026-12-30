"""FFmpeg / ffprobe helpers: probing, audio extraction, loudness profile, frames."""
from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np

from .config import ffmpeg_exe, ffprobe_exe


def _probe_with_ffmpeg(path: str | Path) -> dict:
    """Fallback metadata probe using `ffmpeg -i` when ffprobe is not installed."""
    import re

    out = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, timeout=120,
    )
    text = out.stderr or ""
    info = {
        "duration": 0.0, "width": 0, "height": 0, "fps": 30.0,
        "has_video": False, "has_audio": False, "video_codec": None, "audio_codec": None,
    }
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        info["duration"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3)
    for line in text.splitlines():
        if "Video:" in line and "Stream #" in line:
            info["has_video"] = True
            vm = re.search(r"Video:\s*([a-zA-Z0-9_]+)", line)
            if vm:
                info["video_codec"] = vm.group(1)
            sm = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if sm:
                info["width"], info["height"] = int(sm.group(1)), int(sm.group(2))
            fm = re.search(r"([\d.]+)\s*fps", line)
            if fm:
                info["fps"] = float(fm.group(1))
        elif "Audio:" in line and "Stream #" in line:
            info["has_audio"] = True
            am = re.search(r"Audio:\s*([a-zA-Z0-9_]+)", line)
            if am:
                info["audio_codec"] = am.group(1)
    if info["fps"] > 120 or info["fps"] <= 0:
        info["fps"] = 30.0
    info["fps"] = round(info["fps"], 3)
    return info


def probe(path: str | Path) -> dict:
    from .config import has_ffprobe

    if not has_ffprobe():
        return _probe_with_ffmpeg(path)
    cmd = [
        ffprobe_exe(), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        return _probe_with_ffmpeg(path)
    data = json.loads(out.stdout or "{}")
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}

    def _fps(stream: dict) -> float:
        for key in ("avg_frame_rate", "r_frame_rate"):
            val = stream.get(key) or "0/0"
            try:
                num, den = val.split("/")
                if float(den) > 0 and float(num) > 0:
                    return float(num) / float(den)
            except Exception:
                continue
        return 30.0

    duration = 0.0
    try:
        duration = float(fmt.get("duration") or (v or {}).get("duration") or 0)
    except Exception:
        duration = 0.0

    width = int((v or {}).get("width") or 0)
    height = int((v or {}).get("height") or 0)
    fps = _fps(v) if v else 30.0
    if fps > 120 or fps <= 0:
        fps = 30.0
    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "has_video": v is not None,
        "has_audio": a is not None,
        "video_codec": (v or {}).get("codec_name"),
        "audio_codec": (a or {}).get("codec_name"),
    }


def extract_audio(video: str | Path, wav_path: str | Path) -> None:
    cmd = [
        ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", str(wav_path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if out.returncode != 0:
        raise RuntimeError("audio extraction failed: " + (out.stderr or "")[-500:])


ENERGY_HOP = 0.25


def compute_energy(wav_path: str | Path) -> list[float]:
    """Per-hop normalized RMS loudness (0..1) used for energy scoring and silence cuts.

    Reads the WAV hop by hop: loading a full hour into float32 is ~230 MB, which
    alone can OOM a 512 MB container.
    """
    with wave.open(str(wav_path), "rb") as w:
        sr = w.getframerate()
        width = w.getsampwidth()
        channels = w.getnchannels()
        total = w.getnframes()
        hop = max(1, int(sr * ENERGY_HOP))
        vals: list[float] = []
        done = 0
        while done < total:
            raw = w.readframes(min(hop, total - done))
            if not raw:
                break
            done += hop
            if width == 2:
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                pcm /= 32768.0
            elif width == 1:
                pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif width == 4:
                pcm = np.frombuffer(raw, dtype=np.int32).astype(np.float32)
                pcm /= 2147483648.0
            else:
                raise RuntimeError(f"unsupported wav sample width: {width}")
            if channels > 1:
                pcm = pcm.reshape(-1, channels).mean(axis=1)
            vals.append(float(np.sqrt(np.mean(pcm * pcm))) if pcm.size else 0.0)
    if not vals:
        return []
    arr = np.asarray(vals, dtype=np.float32)
    # dBFS mapped from -55..-8 dB to 0..1
    db = 20.0 * np.log10(np.maximum(arr, 1e-6))
    norm = np.clip((db + 55.0) / 47.0, 0.0, 1.0)
    return [round(float(x), 4) for x in norm]


def grab_frame(video: str | Path, t: float, out_path: str | Path, width: int = 480, height: int | None = None) -> bool:
    """Extract a single JPEG frame at time t."""
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error"]
    if t and t > 0:
        cmd += ["-ss", f"{t:.3f}"]
    cmd += ["-i", str(video), "-frames:v", "1"]
    if height:
        cmd += ["-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x0d0e0c"]
    else:
        cmd += ["-vf", f"scale={width}:-2"]
    cmd += ["-q:v", "4", str(out_path)]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=120)
        return res.returncode == 0 and Path(out_path).exists()
    except Exception:
        return False
