"""Project persistence on disk (data/projects/<id>/project.json)."""
from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path

from .config import PROJECTS_DIR


def new_project_id() -> str:
    return "p_" + uuid.uuid4().hex[:12]


def project_dir(project_id: str) -> Path:
    return PROJECTS_DIR / project_id


def project_file(project_id: str) -> Path:
    return project_dir(project_id) / "project.json"


def save_project(project: dict) -> None:
    d = project_dir(project["id"])
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "project.json.tmp"
    tmp.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "project.json")


def load_project(project_id: str) -> dict | None:
    p = project_file(project_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_projects() -> list[dict]:
    items = []
    if not PROJECTS_DIR.exists():
        return items
    for d in PROJECTS_DIR.iterdir():
        if not d.is_dir():
            continue
        pfile = d / "project.json"
        if not pfile.exists():
            continue
        try:
            data = json.loads(pfile.read_text(encoding="utf-8"))
        except Exception:
            continue
        items.append(
            {
                "id": data.get("id"),
                "name": data.get("name"),
                "duration": data.get("duration"),
                "source": data.get("source"),
                "status": data.get("status"),
                "thumbnail": bool((d / "thumb.jpg").exists()),
                "clips": len(data.get("clips") or []),
                "created_at": data.get("created_at", 0),
                "width": data.get("width"),
                "height": data.get("height"),
            }
        )
    items.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return items


def delete_project(project_id: str) -> bool:
    d = project_dir(project_id)
    if not d.exists():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True


def new_file_id(prefix: str = "f") -> str:
    return prefix + "_" + uuid.uuid4().hex[:10]


def now() -> float:
    return time.time()
