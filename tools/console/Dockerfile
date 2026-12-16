# syntax=docker/dockerfile:1
# Build with `docker build -t console tools/console`, since the root .dockerignore excludes tools/.

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# Stage 1: console SPA.
FROM node:26-slim@sha256:ec7758ee051e457b468b32bde57b0879010b325bb9862718e9615225ce4aaae1 AS frontend

WORKDIR /build/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# vite.config.ts writes to ../console/static, which lands at /build/console/static from this WORKDIR.
RUN npx vite build

# Stage 2: the Python environment, built where uv lives so the runtime stage needs no uv.
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc AS builder

COPY --from=uv /uv /bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY console/ console/
COPY --from=frontend /build/console/static console/static
RUN uv sync --frozen --no-dev

# Stage 3: console runtime, the app directory and its venv from the builder (same base image and path).
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc

WORKDIR /app

COPY --from=builder /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    CONSOLE_DATA_DIR=/data \
    CONSOLE_RESULTS_DIR=/data/results \
    CONSOLE_HOST=0.0.0.0

VOLUME /data
EXPOSE 4318

CMD ["python", "-m", "console", "serve"]
