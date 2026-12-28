# syntax=docker/dockerfile:1
# The three targets share one exact lockfile and commit, but only the producer
# carries Chromium, FFmpeg and Remotion. Azure Jobs do not need UI assets.
FROM ghcr.io/astral-sh/uv:0.13.15 AS uv-bin

FROM python:3.12-slim-bookworm AS python-deps
COPY --from=uv-bin /uv /uvx /bin/
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev

FROM node:24-bookworm-slim AS studio-build
WORKDIR /studio
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY frontend/ ./
RUN npm run typecheck && npm run build

FROM node:24-bookworm-slim AS renderer-build
WORKDIR /render
COPY renderer/remotion/package.json renderer/remotion/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY renderer/remotion/ ./
RUN npm run typecheck

FROM python:3.12-slim-bookworm AS runtime
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/tao STUDIO_DATA_DIR=/data
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates libasound2 libssl3 libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 tao \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin tao \
    && install -d -o tao -g tao -m 0750 /data
COPY --from=python-deps /app/.venv /app/.venv
COPY backend/ /app/backend/
# Scripted replay helpers: only called by the explicitly labelled offline demo.
COPY scripts/ /app/scripts/
COPY docs/Tao_M3/ /app/docs/Tao_M3/
COPY docs/Tao_M4/ /app/docs/Tao_M4/
COPY docs/Tao_M5/ /app/docs/Tao_M5/
COPY docs/Tao_M6/ /app/docs/Tao_M6/
COPY docs/Tao_M7/ /app/docs/Tao_M7/
USER 10001:10001

FROM runtime AS api
COPY --from=studio-build /studio/dist /app/frontend/dist
EXPOSE 8000
# Azure ingress provides trusted Easy Auth claims; no client-supplied proxy IP trust.
CMD ["python","-m","uvicorn","backend.api.main:app","--host","0.0.0.0","--port","8000","--workers","1","--no-proxy-headers"]

FROM runtime AS draft
ENTRYPOINT ["python","-m","backend.job"]

FROM runtime AS produce
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
      chromium ffmpeg fonts-noto-core fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY --from=renderer-build /usr/local/bin/node /usr/local/bin/node
COPY --from=renderer-build --chown=10001:10001 /render /app/renderer/remotion
ENV TAO_CHROMIUM=/usr/bin/chromium
USER 10001:10001
RUN node --version && chromium --version && ffmpeg -version >/dev/null && ffprobe -version >/dev/null
ENTRYPOINT ["python","-m","backend.job"]
