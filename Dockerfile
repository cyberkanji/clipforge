# ClipForge — cloud image (any Docker host; free-tier friendly: 512 MB RAM / 1 shared CPU).
# Base is Debian bookworm: ffmpeg 5.1 with libass + libx264 + loudnorm; render.py
# detects the version and uses -filter_complex_script there, -/filter_complex on FFmpeg 7+.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CLIPFORGE_DATA_DIR=/data \
    CLIPFORGE_FONTS_DIR=/opt/cf-fonts \
    CLIPFORGE_GPU=0 \
    CLIPFORGE_MODEL=base \
    CLIPFORGE_THREADS=1 \
    CLIPFORGE_LOW_MEM=1 \
    OMP_NUM_THREADS=1 \
    MALLOC_ARENA_MAX=2 \
    HOME=/home/user \
    HF_HOME=/home/user/.cache/huggingface

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg fontconfig libglib2.0-0 libgomp1 \
      fonts-dejavu-core fonts-noto-core fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=user:user server ./server
COPY --chown=user:user web ./web
COPY --chown=user:user deploy/fonts /opt/cf-fonts
COPY deploy/fonts.conf /etc/fonts/conf.d/60-clipforge.conf
RUN fc-cache -f

# Bake the default Whisper model into the image so cold starts don't wait on a download.
# "base" int8 keeps peak RSS around ~250 MB, which fits 512 MB free tiers; env CLIPFORGE_MODEL pins it.
RUN mkdir -p /data/models /data/projects /data/exports /data/youtube /home/user/.cache \
 && python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8', download_root='/data/models')" \
 && chown -R user:user /data /home/user

USER user
EXPOSE 8000

CMD ["sh", "-c", "exec uvicorn server.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
