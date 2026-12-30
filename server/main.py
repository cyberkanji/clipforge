"""ClipForge local server: FastAPI app + API routes."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
import traceback
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import config, exports, jobs, media, pipeline, render, store, transcribe, youtube
from .config import ASPECTS, EXPORTS_DIR, ROOT, WEB_DIR, ffmpeg_exe, load_settings, save_settings

app = FastAPI(title="ClipForge", version="1.0.0")

if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

ALLOWED_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".ts"}


@app.middleware("http")
async def _no_cache_static(request: Request, call_next):
    # Frontend assets change on disk between runs; never let the browser serve stale JS/CSS.
    response = await call_next(request)
    if request.url.path.startswith("/static/") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache"
    return response


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    return FileResponse(str(WEB_DIR / "index.html"), headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    svg = WEB_DIR / "favicon.svg"
    if svg.exists():
        return FileResponse(str(svg), media_type="image/svg+xml")
    raise HTTPException(404)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_project(pid: str) -> dict:
    project = store.load_project(pid)
    if not project:
        raise HTTPException(404, "project not found")
    return project


def _abs(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (ROOT / p)


def _public_project(project: dict) -> dict:
    out = {k: v for k, v in project.items() if k not in ("face_track", "energy", "subtitle_vtt")}
    ft = project.get("face_track") or {}
    out["webcam"] = ft.get("webcam")
    out["has_video"] = bool(project.get("video_path")) and _abs(project["video_path"]).exists()
    out["has_energy"] = bool(project.get("energy"))
    return out


def _ranged_file(request: Request, path: Path, media_type: str) -> Response:
    if not path.exists():
        raise HTTPException(404, "file not found")
    size = path.stat().st_size
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(str(path), media_type=media_type, headers={"Accept-Ranges": "bytes"})
    m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not m:
        return FileResponse(str(path), media_type=media_type)
    start = int(m.group(1)) if m.group(1) else 0
    end = int(m.group(2)) if m.group(2) else size - 1
    if start > end or start >= size:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    end = min(end, size - 1)
    length = end - start + 1

    def iterator():
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Content-Range": f"bytes {start}-{end}/{size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Cache-Control": "no-store",
    }
    return StreamingResponse(iterator(), status_code=206, headers=headers, media_type=media_type)


def _media_type(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
        ".webm": "video/webm", ".mkv": "video/x-matroska",
    }.get(ext, "application/octet-stream")


# ---------------------------------------------------------------------------
# Analyze endpoints
# ---------------------------------------------------------------------------

@app.post("/api/analyze/upload")
async def analyze_upload(file: UploadFile = File(...), prompt: str = Form("")):
    name = file.filename or "video.mp4"
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTS:
        ext = ".mp4"
    pid = store.new_project_id()
    pdir = store.project_dir(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    dest = pdir / ("source" + ext)
    size = 0
    try:
        with open(dest, "wb") as out:
            while True:
                chunk = await file.read(8 * 1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
    except Exception as exc:
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(500, f"could not save upload: {exc}")
    if size < 1024:
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(400, "uploaded file is empty")
    project = pipeline.create_upload_project(pid, Path(name).stem or "video", prompt)
    project["video_path"] = pipeline._rel(dest)
    project["size_bytes"] = size
    store.save_project(project)
    jid = pipeline.start_analysis(pid)
    return {"project_id": pid, "job_id": jid}


@app.post("/api/analyze/youtube")
def analyze_youtube(payload: dict = Body(...)):
    url = (payload or {}).get("url", "").strip()
    prompt = ((payload or {}).get("prompt") or "").strip()
    if not youtube.is_youtube_url(url):
        raise HTTPException(400, "That doesn't look like a public YouTube link")
    # Optional metadata the visitor's browser fetched from a mirror (their IP passes
    # the bot checks that block datacenter IPs).
    inv_meta = payload.get("invidious_meta") if isinstance(payload, dict) else None
    if not isinstance(inv_meta, dict) or inv_meta.get("type") == "error":
        inv_meta = None
    inv_source = payload.get("invidious_source") if isinstance(payload, dict) else None
    if not isinstance(inv_source, str):
        inv_source = None
    inv_caps = payload.get("invidious_captions") if isinstance(payload, dict) else None
    if not isinstance(inv_caps, str) or len(inv_caps) > 4_000_000:
        inv_caps = None
    pid = store.new_project_id()
    project = {
        "id": pid, "name": "YouTube video", "source": "youtube", "youtube_url": url,
        "video_path": "", "duration": 0.0, "width": 0, "height": 0, "fps": 30.0,
        "language": "", "prompt": prompt, "engine": "", "status": "queued",
        "created_at": time.time(), "words": [], "sentences": [], "energy": [],
        "face_track": {"samples": [], "webcam": None}, "clips": [],
    }
    store.save_project(project)
    jid = pipeline.start_youtube_analysis(pid, url, invidious_meta=inv_meta,
                                          invidious_source=inv_source, invidious_captions=inv_caps)
    return {"project_id": pid, "job_id": jid}


@app.post("/api/analyze/youtube-relay")
async def analyze_youtube_relay(
    video: UploadFile = File(...),
    audio: UploadFile | None = File(None),
    title: str = Form("YouTube video"),
    url: str = Form(""),
    prompt: str = Form(""),
    captions_vtt: str = Form(""),
    subtitle_kind: str = Form("invidious:en"),
):
    """Accept media the visitor's browser pulled from a mirror (datacenter IPs are bot-checked)."""
    pid = store.new_project_id()
    pdir = store.project_dir(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    vfile = pdir / "relay_video.tmp"
    afile = pdir / "relay_audio.tmp"
    out = pdir / "source.mp4"

    async def _save(f: UploadFile, dest: Path, limit: int) -> int:
        size = 0
        with open(dest, "wb") as fh:
            while True:
                chunk = await f.read(4 * 1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"relayed file is too large (max {limit // (1024 * 1024)} MB)")
                fh.write(chunk)
        return size

    try:
        vsize = await _save(video, vfile, 500 * 1024 * 1024)
        has_audio = audio is not None and bool(getattr(audio, "filename", None))
        asize = await _save(audio, afile, 100 * 1024 * 1024) if has_audio else 0
        if vsize < 1024 or (has_audio and asize < 1024):
            raise HTTPException(400, "relayed media was empty")
        if has_audio:
            youtube._mux_av(vfile, afile, out)
            vfile.unlink(missing_ok=True)
            afile.unlink(missing_ok=True)
        else:
            vfile.replace(out)
    except HTTPException:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(pdir, ignore_errors=True)
        raise HTTPException(500, f"could not prepare relayed video: {exc}")

    clean_title = (title or "YouTube video").strip()[:200] or "YouTube video"
    project = pipeline.create_upload_project(pid, clean_title, prompt)
    project["source"] = "youtube"
    project["youtube_url"] = url
    project["video_path"] = pipeline._rel(out)
    project["size_bytes"] = vsize + asize
    if captions_vtt and "WEBVTT" in captions_vtt[:300] and len(captions_vtt) <= 4_000_000:
        project["subtitle_vtt"] = captions_vtt
        project["subtitle_kind"] = subtitle_kind or "invidious:en"
    store.save_project(project)
    jid = pipeline.start_analysis(pid)
    return {"project_id": pid, "job_id": jid}


@app.get("/api/projects")
def api_projects():
    items = store.list_projects()
    for it in items:
        it["poster_url"] = f"/api/projects/{it['id']}/poster.jpg" if it.get("thumbnail") else None
    return {"projects": items}


@app.get("/api/projects/{pid}")
def api_project(pid: str):
    project = _get_project(pid)
    return _public_project(project)


@app.delete("/api/projects/{pid}")
def api_delete_project(pid: str):
    ok = store.delete_project(pid)
    if not ok:
        raise HTTPException(404, "project not found")
    return {"ok": True}


@app.get("/api/projects/{pid}/status")
def api_status(pid: str, job_id: str | None = None):
    _get_project(pid)
    job = None
    if job_id:
        j = jobs.get_job(job_id)
        if j and j.get("project_id") == pid:
            job = j
    if job is None:
        job = jobs.job_for_project(pid, "analysis")
    project = _get_project(pid)
    return {
        "project_status": project.get("status"),
        "job": job,
        "clips": len(project.get("clips") or []),
        "engine": project.get("engine"),
    }


@app.post("/api/projects/{pid}/reanalyze")
def api_reanalyze(pid: str, payload: dict = Body(...)):
    _get_project(pid)
    prompt = ((payload or {}).get("prompt") or "").strip()
    jid = pipeline.start_reanalyze(pid, prompt)
    return {"job_id": jid}


@app.get("/api/projects/{pid}/video")
def api_video(pid: str, request: Request):
    project = _get_project(pid)
    vp = project.get("video_path")
    if not vp:
        raise HTTPException(404, "no video for this project")
    path = _abs(vp)
    return _ranged_file(request, path, _media_type(path))


@app.get("/api/projects/{pid}/poster.jpg")
def api_poster(pid: str):
    p = store.project_dir(pid) / "thumb.jpg"
    if not p.exists():
        raise HTTPException(404, "no poster")
    return FileResponse(str(p), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/projects/{pid}/thumbs/{clip_id}.jpg")
def api_thumb(pid: str, clip_id: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", clip_id):
        raise HTTPException(400, "bad clip id")
    p = store.project_dir(pid) / "thumbs" / f"{clip_id}.jpg"
    if not p.exists():
        raise HTTPException(404, "no thumbnail")
    return FileResponse(str(p), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})


# ---------------------------------------------------------------------------
# Plan / exporter
# ---------------------------------------------------------------------------

@app.post("/api/projects/{pid}/plan")
def api_plan(pid: str, payload: dict = Body(...)):
    project = _get_project(pid)
    spec = (payload or {}).get("spec") or payload or {}
    plan = render.compute_plan(project, spec)
    title = (payload or {}).get("title") or ""
    return {
        "plan": plan,
        "webcam": (project.get("face_track") or {}).get("webcam"),
        "caption_text": exports.post_caption(plan, title),
    }


@app.post("/api/projects/{pid}/srt")
def api_srt(pid: str, payload: dict = Body(...)):
    project = _get_project(pid)
    spec = (payload or {}).get("spec") or payload or {}
    plan = render.compute_plan(project, spec)
    text = render.srt_for_plan(plan)
    return Response(
        content=text.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="captions.srt"'},
    )


def _run_export_job(jid: str, pid: str, spec: dict) -> None:
    """Queue exports behind analysis so a 512 MB container never runs two heavy jobs at once."""
    jobs.update_job(jid, state="queued", stage="queued", progress=0.0, message="Waiting for the worker…")
    with pipeline.HEAVY_LOCK:
        _run_export_job_locked(jid, pid, spec)


def _run_export_job_locked(jid: str, pid: str, spec: dict) -> None:
    try:
        jobs.update_job(jid, state="running", stage="rendering", progress=0.01, message="Rendering video…")
        project = store.load_project(pid)
        if not project:
            raise RuntimeError("project not found")
        # Free the cached Whisper model and return its heap before ffmpeg allocates encode buffers.
        transcribe.release_memory()
        result = render.export_clip(
            project, spec,
            progress_cb=lambda p: jobs.update_job(jid, progress=round(0.02 + 0.97 * p, 4), message=f"Rendering video… {int(p * 100)}%"),
        )
        plan = result["plan"]
        export_dir = Path(result["path"]).parent
        title = (spec or {}).get("title") or "Clip"
        (export_dir / "meta.json").write_text(
            json.dumps({"project_id": pid, "title": title, "project_name": project.get("name")}, ensure_ascii=False),
            encoding="utf-8",
        )
        (export_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        (export_dir / "timeline.xml").write_text(exports.xml_for_plan(project, plan, title), encoding="utf-8")
        caption_text = exports.post_caption(plan, title)
        (export_dir / "caption.txt").write_text(caption_text, encoding="utf-8")
        eid = result["export_id"]
        out_size = Path(result["path"]).stat().st_size
        jobs.update_job(
            jid, state="done", stage="done", progress=1.0, message="Export ready",
            result={
                "export_id": eid,
                "download_url": f"/api/exports/{eid}/download",
                "srt_url": f"/api/exports/{eid}/srt",
                "xml_url": f"/api/exports/{eid}/xml",
                "caption_url": f"/api/exports/{eid}/caption",
                "caption_text": caption_text,
                "info": result.get("info"),
                "duration": plan["duration"],
                "W": plan["W"],
                "H": plan["H"],
                "segments": len(plan["segments"]),
                "size_bytes": out_size,
            },
        )
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        jobs.update_job(jid, state="error", stage="error", message=str(exc), error=str(exc))
    finally:
        transcribe.release_memory()


@app.post("/api/projects/{pid}/export")
def api_export(pid: str, payload: dict = Body(...)):
    _get_project(pid)
    spec = (payload or {}).get("spec") or payload or {}
    jid = jobs.create_job("export", pid)
    t = threading.Thread(target=_run_export_job, args=(jid, pid, spec), daemon=True)
    t.start()
    return {"job_id": jid}


@app.get("/api/jobs/{jid}")
def api_job(jid: str):
    job = jobs.get_job(jid)
    if not job:
        raise HTTPException(404, "job not found")
    return job


def _export_dir(eid: str) -> Path:
    if not re.fullmatch(r"e_[a-f0-9]{12}", eid or ""):
        raise HTTPException(400, "bad export id")
    d = EXPORTS_DIR / eid
    if not d.exists():
        raise HTTPException(404, "export not found")
    return d


@app.get("/api/exports/{eid}/download")
def api_export_download(eid: str):
    d = _export_dir(eid)
    p = d / "clip.mp4"
    if not p.exists():
        raise HTTPException(404, "export file missing")
    meta = {}
    try:
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    safe = re.sub(r"[^\w\- ]+", "", (meta.get("title") or "clip"))[:60].strip() or "clip"
    return FileResponse(str(p), media_type="video/mp4", filename=f"{safe}.mp4")


@app.get("/api/exports/{eid}/srt")
def api_export_srt(eid: str):
    d = _export_dir(eid)
    p = d / "captions.srt"
    if not p.exists():
        raise HTTPException(404, "srt missing")
    return FileResponse(str(p), media_type="text/plain; charset=utf-8", filename="captions.srt")


@app.get("/api/exports/{eid}/xml")
def api_export_xml(eid: str):
    d = _export_dir(eid)
    p = d / "timeline.xml"
    if not p.exists():
        raise HTTPException(404, "xml missing")
    return FileResponse(str(p), media_type="application/xml", filename="timeline.xml")


@app.get("/api/exports/{eid}/caption")
def api_export_caption(eid: str):
    d = _export_dir(eid)
    p = d / "caption.txt"
    if not p.exists():
        raise HTTPException(404, "caption missing")
    return FileResponse(str(p), media_type="text/plain; charset=utf-8", filename="caption.txt")


@app.get("/api/projects/{pid}/clip-list.txt")
def api_clip_list(pid: str):
    project = _get_project(pid)
    text = exports.clip_list_text(project)
    return Response(content=text.encode("utf-8"), media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="clip-list.txt"'})


# ---------------------------------------------------------------------------
# Settings / info
# ---------------------------------------------------------------------------

@app.get("/api/settings")
def api_get_settings():
    return load_settings()


@app.post("/api/settings")
def api_set_settings(payload: dict = Body(...)):
    patch = payload or {}
    clean = {}
    for key in config.DEFAULT_SETTINGS:
        if key in patch:
            clean[key] = patch[key]
    if "max_clips" in clean:
        try:
            clean["max_clips"] = max(1, min(15, int(clean["max_clips"])))
        except Exception:
            clean.pop("max_clips", None)
    if "model" in clean and clean["model"] not in config.WHISPER_MODELS:
        clean["model"] = "small"
    return save_settings(clean)


@app.get("/api/info")
def api_info():
    try:
        out = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, text=True, timeout=15)
        ffver = (out.stdout or "").splitlines()[0] if out.stdout else "unknown"
    except Exception:
        ffver = "not found"
    return {
        "ffmpeg": ffver,
        "whisper_models": config.WHISPER_MODELS,
        "aspects": list(ASPECTS.keys()),
        "data_dir": str(config.DATA_DIR),
    }


@app.post("/api/youtube/cookies")
async def api_youtube_cookies(request: Request):
    """Accept a Netscape cookies.txt (exported from a logged-in YouTube session).

    Lets cloud instances pass YouTube's bot check when their IP is challenged.
    Stored in DATA_DIR/cookies.txt; aligned with CLIPFORGE_COOKIES_FILE/B64.
    """
    raw = (await request.body()).decode("utf-8", errors="replace")
    if "# Netscape" not in raw and "\t" not in raw:
        raise HTTPException(400, "expected a Netscape cookies.txt export")
    n = youtube.save_cookies(raw)
    return {"ok": True, "bytes": n}


@app.get("/api/youtube/status")
def api_youtube_status():
    try:
        import yt_dlp
        ver = getattr(getattr(yt_dlp, "version", None), "__version__", "unknown")
    except Exception:
        ver = "missing"
    return {"yt_dlp": ver, "cookies": bool(youtube.cookies_file_path())}


def _warmup() -> None:
    """Pre-import heavy modules in the background so first request is fast."""
    if config.LOW_MEM:
        # 512 MB instances cannot spare the baseline RSS; import on demand instead.
        return
    try:
        import faster_whisper  # noqa: F401
        import cv2  # noqa: F401
    except Exception:
        pass


@app.on_event("startup")
def _on_startup():
    threading.Thread(target=_warmup, daemon=True).start()
