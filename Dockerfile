# Print-Claw — Extends OpenClaw with claw3d CLI for 3D printing skills.
#
# Layers on the published OpenClaw image (GHCR) so users never need to build
# OpenClaw from source. Adds Python, ffmpeg, xvfb, and the claw3d package.
#
# Build:
#   docker build -t print-claw:latest .
#
ARG OPENCLAW_IMAGE=ghcr.io/openclaw/openclaw:main

FROM ${OPENCLAW_IMAGE}

USER root

# Install claw3d runtime dependencies
RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    xvfb \
    xauth \
    ffmpeg \
    && apt-get clean && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

# Install claw3d CLI from local source
COPY claw3d/pyproject.toml /tmp/claw3d/
COPY claw3d/src /tmp/claw3d/src
RUN pip3 install --no-cache-dir --break-system-packages /tmp/claw3d && \
    rm -rf /tmp/claw3d

USER node
