---
title: ClipForge
emoji: ✂️
colorFrom: indigo
colorTo: orange
sdk: docker
app_port: 8000
pinned: false
short_description: Free no-login AI clipper with captions and 1080p export
---

# ClipForge — free, no-login AI clipper (cloud build)

A clone of the clippingai.org workflow: paste a YouTube link or drop a video, get AI-ranked short-form moments, auto-reframe them to 9:16 / 1:1 / 16:9, add word-by-word captions, and export 1080p MP4 + SRT + XML. No account, no watermark, no install — the server runs in a container on Hugging Face's free CPU tier.

## Put it online (one command)

1. Create a free Hugging Face account at <https://huggingface.co/join> (GitHub/Google sign-in works).
2. Make a token: <https://huggingface.co/settings/tokens> → **Create new token** → role **Write**.
3. Run from this folder:

```bat
python deploy_hf.py hf_your_token_here
```

(or double-click `deploy_hf.bat` and paste the token when asked)

The script creates the Space `clipforge`, uploads this folder, builds the Docker image (FFmpeg + Whisper model baked in), and prints the public URL — `https://<your-username>-clipforge.hf.space`.

Free Spaces sleep after 48 h of inactivity; the next visit wakes them (cold start ~30–60 s). Nothing is installed on your PC.

### Deploying elsewhere

The `Dockerfile` is self-contained; any Docker host works:

```bash
docker build -t clipforge .
docker run -p 8000:8000 clipforge
```

## What's inside

| Feature | How it works |
|---|---|
| YouTube link | `yt-dlp` downloads up to 1080p MP4; manual/auto captions are parsed into word timings when available, otherwise Whisper transcribes the audio. |
| Local upload | MP4 / MOV / M4V / WebM / MKV / AVI / TS via drag-drop or file picker. |
| Transcription | `faster-whisper` (CPU int8; `small` model baked into the image), selectable model and language in Settings. |
| AI clip finding | Built-in offline ranker scores hook/payoff/energy/self-containedness, titles clips, cuts on sentence boundaries. Optional LLM refinement via Ollama / OpenAI-compatible endpoint. |
| Transcript search | Search the full transcript and start a manual clip from any moment. |
| Auto-reframe | OpenCV face tracking; 9:16 / 1:1 / 16:9; Auto active-speaker, Split, Gaming, Screen + Cam, Center, Fit + blur. |
| Editing | Word-boundary trim, jump-cut silences, jump-cut fillers, 3 s hook teaser, punch-in zoom, −14 LUFS loudness leveling. |
| Captions | Bold, Box, Glow, Karaoke, Clean, Pop, Off — accent colour, font scale, uppercase toggle, per-word edits. |
| Export | 1080p H.264/AAC MP4 with progress, plus `.srt`, FCP7 `timeline.xml`, caption `.txt`, clip list. |

## Cloud environment variables

| Variable | Default | Effect |
|---|---|---|
| `CLIPFORGE_DATA_DIR` | `/data` | Projects, exports, model cache. |
| `CLIPFORGE_FONTS_DIR` | `/opt/cf-fonts` | Caption font folder (Archivo Black + fontconfig aliases for Arial Black/Arial/CJK/RTL). |
| `CLIPFORGE_THREADS` | `2` | Whisper CPU threads (match the container's vCPU count). |
| `CLIPFORGE_GPU` | `0` | Set `1`/remove to allow CUDA when present. |
| `CLIPFORGE_COOKIES_FILE` | – | Netscape `cookies.txt` path for yt-dlp on hosts where YouTube bot-checks datacenter IPs. |
| `PORT` | `8000` | Listen port (HF Spaces uses the README `app_port`). |

## Folders

```
clipforge/
  Dockerfile          cloud image (python:3.12-slim + ffmpeg + fonts + baked Whisper small)
  deploy/fonts/       Archivo Black (OFL) used for burned captions in the cloud image
  deploy/fonts.conf   fontconfig aliases: Arial Black/Arial/CJK/RTL → open fonts
  deploy_hf.py        one-command Hugging Face Spaces deploy (stdlib only)
  server/             FastAPI app + pipeline modules
  web/                static SPA (index.html, app.js, styles.css)
```

## API (if you want to automate)

- `POST /api/analyze/upload` — multipart `file`, optional `prompt` → `{project_id, job_id}`
- `POST /api/analyze/youtube` — `{url, prompt}` → `{project_id, job_id}`
- `GET  /api/projects/{id}/status?job_id=…` — analysis progress
- `GET  /api/projects/{id}` — project JSON (words, sentences, clips…)
- `POST /api/projects/{id}/reanalyze` — `{prompt}` re-rank only
- `POST /api/projects/{id}/plan` — `{spec, title}` → EDL plan + caption suggestion
- `POST /api/projects/{id}/export` — `{spec, title}` → `{job_id}`, poll `GET /api/jobs/{job_id}`
- `GET  /api/projects/{id}/video` — HTTP Range streaming of source
