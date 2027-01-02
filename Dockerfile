# syntax=docker/dockerfile:1

FROM ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 AS uv

# The app and the guest image copy pixi from here, so both share one version.
FROM ghcr.io/prefix-dev/pixi:0.84.2@sha256:8201f134655a8261f382ee565ddf1498e5f215887bb14e812e1f47c09f4f7196 AS pixi

# Stage 1: Frontend stage (builds the SPA the image serves)
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS frontend

WORKDIR /app/frontend/app

# Two COPYs so npm ci caches on the lockfile, not on every source edit.
COPY frontend/app/package.json frontend/app/package-lock.json ./
RUN npm ci
COPY frontend/app/ ./
# The chart patch filter imports the backend's allowlist through the @backend-schemas alias.
COPY src/pypsa_app/backend/schemas/echarts_allowlist.json /app/src/pypsa_app/backend/schemas/
# vite.config.ts writes to ../../src/pypsa_app/backend/static/app, so from this
# WORKDIR the build lands at /app/src/pypsa_app/backend/static/app.
RUN npx vite build

# Stage 2: Builder stage
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    ca-certificates \
    git \
    curl \
    libhdf5-dev \
    libnetcdf-dev \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /bin/uv

COPY pyproject.toml uv.lock README.md ./

# The host computes the version from git and injects it, so the build never needs
# .git (which is a pointer file in worktrees anyway). setuptools_scm reads this env
# and uv sync bakes it into the package metadata. Required, so a missing version fails
# loudly here instead of silently shipping a fake one.
ARG SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP
RUN : "${SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP:?required build arg, compute it on the host}" \
    && export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra policy --no-dev --no-install-project

COPY src/ src/
COPY MANIFEST.in ./

RUN export SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYPSA_APP \
    && uv sync --frozen --extra server --extra policy --no-dev

# Stage 3: the packed model trees the app publishes as templates on start.
# Each manifest's pinned commit is fetched shallow and detached under
# /app/workflows/<model_id>.
# Not built on `builder`, so a source edit does not refetch the trees.
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc AS pins
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    git \
    && rm -rf /var/lib/apt/lists/*
COPY pins.toml ./
COPY scripts/fetch_pins.py scripts/fetch_pins.py
COPY src/knowledge/base/models/ src/knowledge/base/models/
RUN python3 scripts/fetch_pins.py

# Stage 4: Runtime stage (pypsa-app backend)
FROM python:3.13-slim@sha256:09a17cad02668ae61ece136b4fd36ac3849e14f670ebedb637ea3e15580525bc AS backend

WORKDIR /app

# openssh-client and rsync are the binaries the slurm-ssh compute backend
# (services/runs/compute/slurm_ssh.py, ssh.py) shells out to. Under
# unsafe-process runs are found and stopped with procps' ps and pkill.
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    tini \
    libhdf5-310 \
    libnetcdf22 \
    openssh-client \
    procps \
    rsync \
    && rm -rf /var/lib/apt/lists/*

# The application runs as appuser from its first process. Docker copies a mount
# point's owner into a fresh named volume only when the path exists in the
# image; an absent path comes up root-owned 0755 and appuser cannot write it.
# So every named-volume target of compose/compose.yaml exists here.
RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser && \
    mkdir -p /data/projects /data/runner /data/store && \
    chown -R appuser:appuser /data

# Copy from builder stage with correct ownership
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv
COPY --from=builder --chown=appuser:appuser /app/src /app/src
COPY --from=pins --chown=appuser:appuser /app/workflows /app/workflows
COPY --from=frontend --chown=appuser:appuser /app/src/pypsa_app/backend/static/app /app/src/pypsa_app/backend/static/app

# Pixi resolves the conda env of dispatched Snakemake workflows (pypsa-eur et al).
COPY --from=pixi /usr/local/bin/pixi /usr/local/bin/pixi

COPY --chown=appuser:appuser alembic.ini ./

# The image must never ship without the SPA or the packaged knowledge base and
# policy registry; fail the build if any is missing.
RUN test -f /app/src/pypsa_app/backend/static/app/index.html \
    && /app/.venv/bin/python -c "import knowledge; assert (knowledge.default_root() / 'general' / 'topics').is_dir(); assert knowledge.registry_root() is not None"

USER appuser

ENV PATH="/app/.venv/bin:$PATH"

# The image always runs the multi-user server stack.
ENV PYPSA_APP_MODE=server

EXPOSE 8000

# tini is PID 1 so the healthcheck's curl children get reaped, under compose
# and plain `docker run` alike.
ENTRYPOINT ["tini", "--"]
CMD ["pypsa-app"]

# Stage 5: Guest stage (guest image for both workflow-run and tool-call microVMs)
#
# Pixi brings the workflow's own Python, so no interpreter, app code or logger
# plugin lives here on the default PATH. Built straight off the Debian release
# `python:3.13-slim` itself is built on (see the `backend` stage), not off
# that image, so no PYTHON_VERSION/PYTHON_SHA256 env or interpreter ever
# reaches the guest through it. The assistant's tool-call jobs get their own
# interpreter from a second, baked pixi env at /opt/tools instead (below),
# kept off this PATH so a dry-run's or a run's own pixi.lock resolution never
# sees it (`runner._vm.mounts.tool_env` is what puts it on PATH, for tool-class
# jobs only).
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS guest

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash \
    ca-certificates \
    curl \
    git \
    procps \
    && rm -rf /var/lib/apt/lists/*

COPY --from=pixi /usr/local/bin/pixi /usr/local/bin/pixi

# World-readable because the guest uid mirrors the host caller
# (`runner._vm.host.VmHost.create`), and pixi's cache is cleaned in the same layer
# so it never bloats the image.
COPY docker/guest/tools/ /opt/tools/
RUN pixi install --manifest-path /opt/tools/pixi.toml --locked \
    && chmod -R a+rX /opt/tools \
    && rm -rf /root/.cache/rattler

RUN groupadd -r appuser -g 1000 && \
    useradd -r -u 1000 -g appuser -m -s /bin/bash appuser

USER appuser
WORKDIR /tmp

CMD ["sleep", "infinity"]
