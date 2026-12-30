#!/usr/bin/env python3
"""Deploy ClipForge to a free Hugging Face Space (Docker SDK) with the standard library only.

Usage:
    python deploy_hf.py <hf_token>
    set HF_TOKEN=hf_...  &&  python deploy_hf.py

The token needs "write" permission (Settings -> Access Tokens on huggingface.co).
Creates/updates the Space, uploads the gateway files, waits for the Docker build,
and prints the public URL.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = "https://huggingface.co/api"
SPACE_NAME = os.environ.get("CLIPFORGE_SPACE_NAME", "clipforge").strip() or "clipforge"

TOP_FILES = ["README.md", "Dockerfile", "requirements.txt"]
UPLOAD_DIRS = ["deploy", "server", "web"]
SKIP_PARTS = {"__pycache__", ".pytest_cache", ".DS_Store"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".log"}


def request(method: str, path: str, token: str, payload=None, body: bytes | None = None,
            content_type: str = "application/json", timeout: int = 90):
    url = path if path.startswith("http") else API + path
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "clipforge-deploy/1.0"}
    data = body
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    if data is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except urllib.error.URLError as exc:
        return 0, str(exc)


def collect_files() -> list[tuple[str, bytes]]:
    files: list[tuple[str, bytes]] = []
    for rel in TOP_FILES:
        p = ROOT / rel
        if not p.exists():
            raise SystemExit(f"missing required file: {p}")
        files.append((rel, p.read_bytes()))
    for d in UPLOAD_DIRS:
        base = ROOT / d
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(ROOT).parts
            if any(part in SKIP_PARTS for part in rel_parts) or p.suffix.lower() in SKIP_SUFFIXES:
                continue
            files.append(("/".join(rel_parts).replace("\\", "/"), p.read_bytes()))
    return files


def commit_all(token: str, repo_id: str, files: list[tuple[str, bytes]], summary: str):
    lines = [json.dumps({"key": "header", "value": {"summary": summary, "description": ""}})]
    for rel, data in files:
        lines.append(json.dumps({
            "key": "file",
            "value": {
                "path": rel,
                "encoding": "base64",
                "content": base64.b64encode(data).decode("ascii"),
            },
        }))
    body = ("\n".join(lines) + "\n").encode("utf-8")
    return request("POST", f"/spaces/{repo_id}/commit/main", token, body=body,
                   content_type="application/x-ndjson", timeout=180)


def main() -> int:
    token = ""
    if len(sys.argv) > 1:
        token = sys.argv[1].strip()
    token = token or os.environ.get("HF_TOKEN", "").strip()
    if not token:
        try:
            token = input("Hugging Face access token (hf_...): ").strip()
        except EOFError:
            token = ""
    if not token:
        print("No token given. Create one at https://huggingface.co/settings/tokens (role: Write).")
        return 2

    status, txt = request("GET", "/whoami-v2", token, timeout=30)
    if status != 200:
        print(f"Token check failed ({status}): {txt[:300]}")
        return 1
    me = json.loads(txt)
    owner = me.get("name") or ""
    if not owner:
        print("Token check failed: no username in whoami response")
        return 1
    repo_id = f"{owner}/{SPACE_NAME}"
    print(f"account: {owner}   space: {repo_id}")

    status, txt = request("POST", "/repos/create", token, payload={
        "type": "space", "name": SPACE_NAME, "private": False, "sdk": "docker",
    }, timeout=60)
    if status in (200, 201):
        print("created space")
    elif status == 409 or "already exists" in txt.lower():
        print("space already exists — updating")
    else:
        print(f"create failed ({status}): {txt[:400]}")
        return 1

    files = collect_files()
    total = sum(len(b) for _, b in files)
    print(f"uploading {len(files)} files ({total / 1024:.0f} KB)…")
    status, txt = commit_all(token, repo_id, files, "Deploy ClipForge")
    if status not in (200, 201):
        print(f"upload failed ({status}): {txt[:600]}")
        return 1
    print("upload ok")

    status, txt = request("POST", f"/spaces/{repo_id}/restart", token, timeout=60)
    if status not in (200, 201, 204, 409):
        print(f"(restart returned {status}: {txt[:200]})")

    url = f"https://{repo_id.replace('/', '-').replace('_', '-').lower()}.hf.space"
    print(f"building… public URL will be: {url}")
    last = ""
    deadline = time.time() + 45 * 60
    while time.time() < deadline:
        status, txt = request("GET", f"/spaces/{repo_id}/runtime", token, timeout=30)
        stage = ""
        if status == 200:
            try:
                stage = json.loads(txt).get("stage", "")
            except Exception:
                stage = ""
        if stage and stage != last:
            print(f"  stage: {stage}")
            last = stage
        if stage == "RUNNING":
            print(f"\nLIVE: {url}")
            return 0
        if stage in ("BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"):
            print(f"\nbuild/run error: {stage} — open https://huggingface.co/spaces/{repo_id} for logs")
            return 1
        time.sleep(10)
    print(f"\nstill building — check https://huggingface.co/spaces/{repo_id}\nURL: {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
