"""Paths, constants and persisted settings for ClipForge."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
# CLIPFORGE_DATA_DIR lets a container mount persistent/ephemeral storage outside the app tree.
_DATA_ENV = os.environ.get("CLIPFORGE_DATA_DIR", "").strip()
DATA_DIR = Path(_DATA_ENV).expanduser() if _DATA_ENV else (ROOT / "data")
PROJECTS_DIR = DATA_DIR / "projects"
EXPORTS_DIR = DATA_DIR / "exports"
MODELS_DIR = DATA_DIR / "models"
_FONTS_ENV = os.environ.get("CLIPFORGE_FONTS_DIR", "").strip()
FONTS_DIR = Path(_FONTS_ENV).expanduser() if _FONTS_ENV else (ROOT / "assets" / "fonts")
# Small containers (Render free: 0.1 CPU / 512 MB) need ffmpeg capped to one thread and
# models dropped between jobs so the encoder does not get OOM-killed.
LOW_MEM = os.environ.get("CLIPFORGE_LOW_MEM", "").strip().lower() in ("1", "true", "yes")
SETTINGS_PATH = DATA_DIR / "settings.json"
YOUTUBE_DIR = DATA_DIR / "youtube"

for _d in (DATA_DIR, PROJECTS_DIR, EXPORTS_DIR, MODELS_DIR, YOUTUBE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


BUNDLED_FFMPEG_DIR = ROOT / "bin" / "ffmpeg"


def ffmpeg_exe() -> str:
    env = os.environ.get("CLIPFORGE_FFMPEG")
    if env:
        return env
    bundled = BUNDLED_FFMPEG_DIR / "ffmpeg.exe"
    return str(bundled) if bundled.exists() else "ffmpeg"


def ffprobe_exe() -> str:
    env = os.environ.get("CLIPFORGE_FFPROBE")
    if env:
        return env
    bundled = BUNDLED_FFMPEG_DIR / "ffprobe.exe"
    return str(bundled) if bundled.exists() else "ffprobe"


def has_ffprobe() -> bool:
    exe = ffprobe_exe()
    if os.path.sep in exe or "/" in exe:
        return Path(exe).exists()
    from shutil import which
    return which(exe) is not None


DEFAULT_SETTINGS = {
    "model": "small",
    "language": "",  # "" = auto detect
    "ai_provider": "offline",  # offline | ollama | openai
    "ai_base_url": "http://localhost:11434",
    "ai_model": "",
    "ai_api_key": "",
    "max_clips": 15,
}

_settings_lock = threading.Lock()


def load_settings() -> dict:
    with _settings_lock:
        data = dict(DEFAULT_SETTINGS)
        if SETTINGS_PATH.exists():
            try:
                data.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
            except Exception:
                pass
        env = os.environ
        if env.get("CLIPFORGE_MODEL"):
            data["model"] = env["CLIPFORGE_MODEL"]
        return data


def save_settings(patch: dict) -> dict:
    with _settings_lock:
        data = dict(DEFAULT_SETTINGS)
        if SETTINGS_PATH.exists():
            try:
                data.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
            except Exception:
                pass
        for key, value in patch.items():
            if key in DEFAULT_SETTINGS:
                data[key] = value
        SETTINGS_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data


ASPECTS = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]
