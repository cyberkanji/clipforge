"""Local speech-to-text with faster-whisper (word-level timestamps)."""
from __future__ import annotations

import os
import threading

from .config import MODELS_DIR

_model_cache: dict[str, object] = {}
_model_lock = threading.Lock()
_transcribe_lock = threading.Lock()
_device_info: dict[str, str] = {}


def _cuda_available() -> bool:
    if os.environ.get("CLIPFORGE_GPU", "auto") == "0":
        return False
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() <= 0:
            return False
    except Exception:
        return False
    # CTranslate2 needs cuBLAS + cuDNN at runtime; without them the first
    # transcribe() call fails even though device counting succeeded.
    import glob
    import sys

    roots = [os.environ.get("CUDA_PATH", "")]
    roots += os.environ.get("PATH", "").split(os.pathsep)
    roots += [os.path.dirname(sys.executable)]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        if glob.glob(os.path.join(root, "cublas64_*.dll")) and glob.glob(os.path.join(root, "cudnn*.dll")):
            return True
    return False


def _cpu_threads() -> int:
    """Container quotas are invisible to os.cpu_count(); CLIPFORGE_THREADS pins the real core count."""
    env = os.environ.get("CLIPFORGE_THREADS", "").strip()
    if env.isdigit() and int(env) > 0:
        return int(env)
    return min(8, max(2, os.cpu_count() or 4))


def _load_model(size: str):
    with _model_lock:
        if size in _model_cache:
            return _model_cache[size]
        from faster_whisper import WhisperModel

        model = None
        if _cuda_available():
            try:
                model = WhisperModel(
                    size, device="cuda", compute_type="float16",
                    download_root=str(MODELS_DIR),
                )
                _device_info[size] = "cuda"
            except Exception:
                model = None
        if model is None:
            model = WhisperModel(
                size, device="cpu", compute_type="int8",
                download_root=str(MODELS_DIR), cpu_threads=_cpu_threads(),
            )
            _device_info[size] = "cpu"
        _model_cache[size] = model
        return model


def device_for(size: str) -> str:
    return _device_info.get(size, "unknown")


def unload_models() -> None:
    """Drop cached Whisper models to free RAM before memory-heavy FFmpeg renders (512 MB hosts)."""
    with _model_lock:
        _model_cache.clear()
        _device_info.clear()


def _load_wav_16k(wav_path: str):
    """Decode a 16 kHz mono PCM WAV to float32. Avoids av.decode_audio version drift."""
    import wave

    import numpy as np

    with wave.open(wav_path, "rb") as fh:
        channels = fh.getnchannels()
        width = fh.getsampwidth()
        rate = fh.getframerate()
        frames = fh.readframes(fh.getnframes())
    if width == 2:
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 1:
        pcm = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 4:
        pcm = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise RuntimeError(f"unsupported wav sample width: {width}")
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        # linear resample to the 16 kHz Whisper expects
        n_out = int(round(len(pcm) * 16000 / rate))
        if n_out > 0:
            xp = np.linspace(0, 1, len(pcm), endpoint=False)
            x = np.linspace(0, 1, n_out, endpoint=False)
            pcm = np.interp(x, xp, pcm).astype(np.float32)
    return pcm


def transcribe(
    wav_path: str,
    model_size: str = "small",
    language: str | None = None,
    progress_cb=None,
    duration: float | None = None,
) -> dict:
    """Return {language, language_probability, duration, words:[{w,s,e}]}."""
    with _transcribe_lock:
        model = _load_model(model_size)
        lang = (language or "").strip() or None
        audio = _load_wav_16k(wav_path)
        kwargs = dict(
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            language=lang,
            beam_size=5,
            condition_on_previous_text=False,
            temperature=[0.0, 0.2, 0.4],
        )
        try:
            segments, info = model.transcribe(audio, **kwargs)
            # CTranslate2 returns lazy generators; the CUDA failure surfaces on first iteration.
            segments = list(segments)
        except Exception as exc:
            if _device_info.get(model_size) == "cuda" and "cublas" in str(exc).lower() or "cudnn" in str(exc).lower():
                from faster_whisper import WhisperModel

                model = WhisperModel(
                    model_size, device="cpu", compute_type="int8",
                    download_root=str(MODELS_DIR), cpu_threads=_cpu_threads(),
                )
                _model_cache[model_size] = model
                _device_info[model_size] = "cpu"
                segments, info = model.transcribe(audio, **kwargs)
                segments = list(segments)
            else:
                raise
        total = float(duration or info.duration or 0.0)
        words: list[dict] = []
        for seg in segments:
            for w in (seg.words or []):
                text = (w.word or "").strip()
                if not text:
                    continue
                s = max(0.0, float(w.start))
                e = max(s + 0.05, float(w.end))
                words.append({"w": text, "s": round(s, 3), "e": round(e, 3)})
            if progress_cb and total > 0:
                progress_cb(min(0.99, float(seg.end) / total))
    # guard against tiny whisper timing glitches
    for i in range(1, len(words)):
        if words[i]["s"] < words[i - 1]["s"]:
            words[i]["s"] = words[i - 1]["s"]
        if words[i]["e"] < words[i]["s"]:
            words[i]["e"] = words[i]["s"] + 0.05
    return {
        "language": info.language,
        "language_probability": round(float(info.language_probability or 0), 3),
        "duration": round(total or float(info.duration or 0), 3),
        "words": words,
    }
