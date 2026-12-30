"""End-to-end analysis pipeline: probe -> audio/energy -> transcript -> faces -> ranking."""
from __future__ import annotations

import threading
import time
import traceback
from pathlib import Path

from . import faces, jobs, media, rank, render, store, textutils, transcribe, youtube
from .config import LOW_MEM, ROOT, load_settings


# Free-tier containers have 512 MB RAM and a fraction of a core; run heavy analysis/export one at a time.
HEAVY_LOCK = threading.Lock()


def _rel(path: str | Path) -> str:
    p = Path(path).resolve()
    try:
        return str(p.relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(p)


def _abs(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (ROOT / p)


def create_upload_project(project_id: str, name: str, prompt: str = "") -> dict:
    project = {
        "id": project_id,
        "name": name,
        "source": "upload",
        "youtube_url": "",
        "video_path": "",
        "duration": 0.0,
        "width": 0,
        "height": 0,
        "fps": 30.0,
        "language": "",
        "prompt": prompt,
        "engine": "",
        "status": "queued",
        "created_at": time.time(),
        "words": [],
        "sentences": [],
        "energy": [],
        "face_track": {"samples": [], "webcam": None},
        "clips": [],
    }
    store.save_project(project)
    return project


def run_analysis(project_id: str, job_id: str) -> None:
    """Background thread entry: analyse the project's video and rank clips."""
    with HEAVY_LOCK:
        try:
            _run_analysis(project_id, job_id)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            jobs.update_job(job_id, state="error", stage="error", message=str(exc), error=str(exc))
            project = store.load_project(project_id)
            if project:
                project["status"] = "error"
                project["error"] = str(exc)
                store.save_project(project)
        finally:
            if LOW_MEM:
                transcribe.release_memory()


def _run_analysis(project_id: str, job_id: str) -> None:
    project = store.load_project(project_id)
    if not project:
        raise RuntimeError("project not found")
    project_dir = store.project_dir(project_id)
    settings = load_settings()
    video_path = _abs(project["video_path"])
    if not video_path.exists():
        raise RuntimeError("source video file missing")

    def stage(name: str, progress: float, message: str) -> None:
        jobs.update_job(job_id, state="running", stage=name, progress=round(max(0.0, min(1.0, progress)), 4), message=message)
        project["status"] = name
        store.save_project(project)

    # 1. probe ---------------------------------------------------------------
    stage("probing", 0.01, "Reading video…")
    info = media.probe(video_path)
    duration = float(info.get("duration") or 0.0)
    project["duration"] = duration
    project["width"] = info.get("width") or 0
    project["height"] = info.get("height") or 0
    project["fps"] = info.get("fps") or 30.0
    if not info.get("has_audio"):
        raise RuntimeError("this video has no audio track — clips are chosen from speech")
    if duration < 3:
        raise RuntimeError("video is too short to clip")

    # YouTube subtitles fast path (if present)
    words: list[dict] = []
    language = ""
    language_prob = 0.0
    sub_kind = project.get("subtitle_kind") or ""
    vtt = project.get("subtitle_vtt") or ""

    # 2. audio + energy ------------------------------------------------------
    stage("audio", 0.03, "Extracting audio…")
    wav_path = project_dir / "audio.wav"
    media.extract_audio(video_path, wav_path)
    stage("energy", 0.06, "Measuring audio energy…")
    project["energy"] = media.compute_energy(wav_path)

    # 3. transcript ----------------------------------------------------------
    used_captions = False
    if vtt:
        stage("transcribe", 0.08, "Reading YouTube captions…")
        try:
            parsed = youtube.parse_vtt(vtt)
            if len(parsed) >= max(8, int(duration * 0.35)):
                words = parsed
                language = sub_kind.split(":")[-1].split("-")[0] if ":" in sub_kind else ""
                used_captions = True
        except Exception:
            words = []
    if not used_captions:
        model_size = settings.get("model") or "small"
        lang_setting = (settings.get("language") or "").strip() or None
        stage("transcribe", 0.08, f"Transcribing locally with Whisper ({model_size})…")

        def tprog(p: float) -> None:
            jobs.update_job(job_id, progress=round(0.08 + 0.50 * p, 4))

        result = transcribe.transcribe(
            str(wav_path), model_size=model_size, language=lang_setting,
            progress_cb=tprog, duration=duration,
        )
        words = result["words"]
        language = result["language"]
        language_prob = result.get("language_probability") or 0.0
        if not words:
            raise RuntimeError("no speech was detected in this video")
    else:
        jobs.update_job(job_id, progress=0.20)

    try:
        wav_path.unlink()
    except Exception:
        pass

    project["language"] = language or ""
    project["used_captions"] = used_captions
    project["words"] = words
    project["sentences"] = textutils.build_sentences(words, language)

    # 4. face track ----------------------------------------------------------
    stage("faces", 0.58, "Tracking faces for auto-reframe…")

    def fprog(p: float) -> None:
        jobs.update_job(job_id, progress=round(0.58 + 0.27 * p, 4))

    try:
        track = faces.compute_face_track(
            str(video_path), int(project["width"]), int(project["height"]),
            duration=duration, progress_cb=fprog,
            fps_sample=2.0 if duration <= 2400 else 1.0,
        )
    except Exception:
        track = {"samples": [], "webcam": None}
    project["face_track"] = track

    # 5. ranking -------------------------------------------------------------
    stage("ranking", 0.86, "AI editor is picking the best moments…")
    prompt = project.get("prompt") or ""
    clips, engine = rank.rank_clips(
        words, project["sentences"], project["energy"], duration,
        prompt=prompt, max_clips=int(settings.get("max_clips") or 15),
        lang=language, settings=settings,
    )
    project["clips"] = clips
    project["engine"] = engine

    # 6. thumbnails ----------------------------------------------------------
    stage("finishing", 0.94, "Preparing previews…")
    thumbs_dir = project_dir / "thumbs"
    thumbs_dir.mkdir(exist_ok=True)
    for i, clip in enumerate(clips):
        mid = (clip["start"] + clip["end"]) / 2.0
        tp = thumbs_dir / f"{clip['id']}.jpg"
        media.grab_frame(video_path, mid, tp, width=360, height=640)
    media.grab_frame(video_path, min(duration / 3.0, 10.0), project_dir / "thumb.jpg", width=640)

    project["status"] = "ready"
    project.pop("subtitle_vtt", None)
    store.save_project(project)
    jobs.update_job(
        job_id, state="done", stage="done", progress=1.0,
        message=f"Found {len(clips)} clips",
        result={"project_id": project_id, "clips": len(clips), "engine": engine},
    )


def reanalyze(project_id: str, prompt: str, job_id: str) -> None:
    """Re-run only the ranking step with a new prompt (fast)."""
    try:
        jobs.update_job(job_id, state="running", stage="ranking", progress=0.2, message="Re-ranking moments…")
        project = store.load_project(project_id)
        if not project:
            raise RuntimeError("project not found")
        settings = load_settings()
        project["prompt"] = prompt or ""
        clips, engine = rank.rank_clips(
            project.get("words") or [], project.get("sentences") or [],
            project.get("energy") or [], float(project.get("duration") or 0),
            prompt=prompt or "", max_clips=int(settings.get("max_clips") or 15),
            lang=project.get("language") or None, settings=settings,
        )
        project["clips"] = clips
        project["engine"] = engine
        # refresh thumbs
        video_path = _abs(project["video_path"])
        thumbs_dir = store.project_dir(project_id) / "thumbs"
        thumbs_dir.mkdir(exist_ok=True)
        for clip in clips:
            tp = thumbs_dir / f"{clip['id']}.jpg"
            if not tp.exists():
                mid = (clip["start"] + clip["end"]) / 2.0
                media.grab_frame(video_path, mid, tp, width=360, height=640)
        store.save_project(project)
        jobs.update_job(job_id, state="done", stage="done", progress=1.0, message=f"Found {len(clips)} clips",
                        result={"project_id": project_id, "clips": len(clips), "engine": engine})
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        jobs.update_job(job_id, state="error", stage="error", progress=0.0, message=str(exc), error=str(exc))


def run_youtube_analysis(project_id: str, job_id: str, url: str, invidious_meta=None,
                         invidious_source=None, invidious_captions=None) -> None:
    with HEAVY_LOCK:
        try:
            _run_youtube_analysis(project_id, job_id, url, invidious_meta, invidious_source, invidious_captions)
        finally:
            if LOW_MEM:
                transcribe.release_memory()


def _run_youtube_analysis(project_id: str, job_id: str, url: str, invidious_meta=None,
                          invidious_source=None, invidious_captions=None) -> None:
    """Download the YouTube video, then run the normal analysis pipeline."""
    try:
        jobs.update_job(job_id, state="running", stage="downloading", progress=0.01,
                        message="Fetching video from YouTube…")
        project = store.load_project(project_id)
        if not project:
            raise RuntimeError("project not found")

        def dl_progress(stage: str, p: float) -> None:
            jobs.update_job(job_id, progress=round(0.01 + 0.17 * p, 4),
                            message=f"Downloading video from YouTube… {int(p * 100)}%")

        meta = youtube.download_youtube(url, store.project_dir(project_id), progress_cb=dl_progress,
                                        invidious_meta=invidious_meta, invidious_source=invidious_source,
                                        invidious_captions=invidious_captions)
        project["video_path"] = _rel(meta["video_path"])
        project["name"] = meta.get("title") or "YouTube video"
        project["subtitle_vtt"] = meta.get("subtitle_vtt") or ""
        project["subtitle_kind"] = meta.get("subtitle_kind") or ""
        project["uploader"] = meta.get("uploader") or ""
        store.save_project(project)
        _run_analysis(project_id, job_id)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        msg = str(exc)
        if len(msg) > 400:
            msg = msg[:400] + "…"
        jobs.update_job(job_id, state="error", stage="error", message=msg, error=msg)
        project = store.load_project(project_id)
        if project:
            project["status"] = "error"
            project["error"] = msg
            store.save_project(project)


def start_youtube_analysis(project_id: str, url: str, invidious_meta=None,
                           invidious_source=None, invidious_captions=None) -> str:
    jid = jobs.create_job("analysis", project_id)
    t = threading.Thread(target=run_youtube_analysis,
                         args=(project_id, jid, url, invidious_meta, invidious_source, invidious_captions),
                         daemon=True)
    t.start()
    return jid


_analysis_lock = threading.Lock()


def start_analysis(project_id: str) -> str:
    jid = jobs.create_job("analysis", project_id)
    t = threading.Thread(target=run_analysis, args=(project_id, jid), daemon=True)
    t.start()
    return jid


def start_reanalyze(project_id: str, prompt: str) -> str:
    jid = jobs.create_job("reanalyze", project_id)
    t = threading.Thread(target=reanalyze, args=(project_id, prompt, jid), daemon=True)
    t.start()
    return jid
