"""Tiny in-memory job registry with progress reporting."""
from __future__ import annotations

import threading
import time
import uuid

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
MAX_JOBS = 200


def create_job(kind: str, project_id: str | None = None) -> str:
    jid = "j_" + uuid.uuid4().hex[:12]
    with _lock:
        _jobs[jid] = {
            "id": jid,
            "kind": kind,
            "project_id": project_id,
            "state": "queued",
            "progress": 0.0,
            "stage": "queued",
            "message": "",
            "error": None,
            "result": None,
            "created": time.time(),
        }
        if len(_jobs) > MAX_JOBS:
            oldest = sorted(_jobs.values(), key=lambda j: j["created"])[: len(_jobs) - MAX_JOBS]
            for job in oldest:
                _jobs.pop(job["id"], None)
    return jid


def update_job(jid: str, **fields) -> None:
    with _lock:
        job = _jobs.get(jid)
        if job:
            job.update(fields)


def get_job(jid: str) -> dict | None:
    with _lock:
        job = _jobs.get(jid)
        return dict(job) if job else None


def job_for_project(project_id: str, kind: str | None = None) -> dict | None:
    with _lock:
        best = None
        for job in _jobs.values():
            if job.get("project_id") != project_id:
                continue
            if kind and job.get("kind") != kind:
                continue
            if best is None or job["created"] > best["created"]:
                best = job
        return dict(best) if best else None
