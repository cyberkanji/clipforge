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


def release_memory() -> None:
    """Drop cached models, collect garbage and return freed heap pages to the OS."""
    unload_models()
    try:
        import gc

        gc.collect()
    except Exception:
        pass
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _read_wav_chunk(fh, width: int, channels: int, rate: int, nframes: int):
    """Decode at most `nframes` of a PCM WAV to mono float32, resampled to 16 kHz."""
    import numpy as np

    frames = fh.readframes(nframes)
    if not frames:
        return None
    if width == 2:
        pcm = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
        pcm /= 32768.0
    elif width == 1:
        pcm = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 4:
        pcm = np.frombuffer(frames, dtype=np.int32).astype(np.float32)
        pcm /= 2147483648.0
    else:
        raise RuntimeError(f"unsupported wav sample width: {width}")
    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and pcm.size:
        # linear resample to the 16 kHz Whisper expects
        n_out = int(round(len(pcm) * 16000 / rate))
        if n_out > 0:
            xp = np.linspace(0, 1, len(pcm), endpoint=False)
            x = np.linspace(0, 1, n_out, endpoint=False)
            pcm = np.interp(x, xp, pcm).astype(np.float32)
    return pcm


def _iter_wav_chunks(wav_path: str, chunk_seconds: float = 600.0):
    """Yield (offset_seconds, float32 mono 16 kHz chunk) so long files stay under 512 MB RAM."""
    import wave

    with wave.open(wav_path, "rb") as fh:
        channels = fh.getnchannels()
        width = fh.getsampwidth()
        rate = fh.getframerate()
        total = fh.getnframes()
        step = max(1, int(rate * chunk_seconds))
        pos = 0
        while pos < total:
            pcm = _read_wav_chunk(fh, width, channels, rate, min(step, total - pos))
            if pcm is None:
                break
            yield pos / float(rate), pcm
            pos += step


def _transcribe_chunk(model, audio, kwargs: dict, model_size: str):
    try:
        segments, info = model.transcribe(audio, **kwargs)
        # CTranslate2 returns lazy generators; a CUDA failure surfaces on first iteration.
        return list(segments), info
    except Exception as exc:
        low = str(exc).lower()
        if _device_info.get(model_size) == "cuda" and ("cublas" in low or "cudnn" in low):
            from faster_whisper import WhisperModel

            model = WhisperModel(
                model_size, device="cpu", compute_type="int8",
                download_root=str(MODELS_DIR), cpu_threads=_cpu_threads(),
            )
            _model_cache[model_size] = model
            _device_info[model_size] = "cpu"
            segments, info = model.transcribe(audio, **kwargs)
            return list(segments), info
        raise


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
        kwargs = dict(
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            language=lang,
            beam_size=5,
            condition_on_previous_text=False,
            temperature=[0.0, 0.2, 0.4],
        )
        total = float(duration or 0.0)
        words: list[dict] = []
        detected_lang = lang or ""
        lang_prob = 0.0
        for offset, audio in _iter_wav_chunks(wav_path):
            segments, info = _transcribe_chunk(model, audio, kwargs, model_size)
            model = _model_cache.get(model_size, model)
            if not detected_lang:
                detected_lang = info.language or ""
                lang_prob = float(info.language_probability or 0)
            if total <= 0:
                total = offset + float(info.duration or 0)
            for seg in segments:
                for w in (seg.words or []):
                    text = (w.word or "").strip()
                    if not text:
                        continue
                    s = max(0.0, offset + float(w.start))
                    e = max(s + 0.05, offset + float(w.end))
                    words.append({"w": text, "s": round(s, 3), "e": round(e, 3)})
                if progress_cb and total > 0:
                    progress_cb(min(0.99, (offset + float(seg.end)) / total))
            del audio
    # guard against tiny whisper timing glitches
    for i in range(1, len(words)):
        if words[i]["s"] < words[i - 1]["s"]:
            words[i]["s"] = words[i - 1]["s"]
        if words[i]["e"] < words[i]["s"]:
            words[i]["e"] = words[i]["s"] + 0.05
    return {
        "language": detected_lang,
        "language_probability": round(lang_prob, 3),
        "duration": round(total, 3),
        "words": words,
    }
