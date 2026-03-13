FROM ubuntu:24.04 AS builder

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl libfuse2 xz-utils python3 squashfs-tools patchelf && \
    rm -rf /var/lib/apt/lists/*

ARG CURAENGINE_REF=5.6.0
ARG GH_TOKEN=""
RUN set -eux; \
    APPIMAGE_URL="https://github.com/Ultimaker/Cura/releases/download/${CURAENGINE_REF}/UltiMaker-Cura-${CURAENGINE_REF}-linux-X64.AppImage"; \
    if [ -n "${GH_TOKEN}" ]; then \
        curl -L -o /tmp/Cura.AppImage -H "Authorization: token ${GH_TOKEN}" "${APPIMAGE_URL}"; \
    else \
        curl -L -o /tmp/Cura.AppImage "${APPIMAGE_URL}"; \
    fi; \
    OFFSET="$(python3 -c 'import sys; f=open("/tmp/Cura.AppImage","rb"); data=f.read(); f.close(); idx=data.rfind(b"hsqs"); print(idx if idx != -1 else -1)')"; \
    if [ "${OFFSET}" -lt 0 ]; then \
        echo "Failed to locate squashfs offset" >&2; \
        exit 1; \
    fi; \
    unsquashfs -o "${OFFSET}" -d /tmp/appimage-root /tmp/Cura.AppImage; \
    CURA_BIN="$(find /tmp/appimage-root -type f -name CuraEngine -print -quit)"; \
    if [ -z "${CURA_BIN}" ]; then \
        echo "CuraEngine binary not found in AppImage" >&2; \
        exit 1; \
    fi; \
    install -m 0755 "${CURA_BIN}" /opt/CuraEngine && \
    patchelf --set-interpreter /lib64/ld-linux-x86-64.so.2 /opt/CuraEngine && \
    patchelf --set-rpath /usr/local/lib/cura /opt/CuraEngine && \
    CURA_RES_DIR="$(find /tmp/appimage-root -type d -path '*/cura/resources' -print -quit)"; \
    if [ -z "${CURA_RES_DIR}" ]; then \
        echo "Cura resources not found in AppImage" >&2; \
        exit 1; \
    fi; \
    mkdir -p /opt/cura-resources && \
    cp -r "${CURA_RES_DIR}"/. /opt/cura-resources/ && \
    CURA_LIB_DIR="$(find /tmp/appimage-root -type d -path '*/usr/lib' -print -quit)"; \
    if [ -z "${CURA_LIB_DIR}" ]; then \
        echo "Cura libraries not found in AppImage" >&2; \
        exit 1; \
    fi; \
    mkdir -p /opt/cura-libs && \
    cp -r "${CURA_LIB_DIR}"/. /opt/cura-libs/ && \
    for lib in libArcus.so libcuraengine_grpc_definitions.so; do \
        if [ -f "/tmp/appimage-root/${lib}" ]; then \
            cp "/tmp/appimage-root/${lib}" /opt/cura-libs/; \
        fi; \
    done; \
    if ls /tmp/appimage-root/libpolyclipping.so* >/dev/null 2>&1; then \
        cp /tmp/appimage-root/libpolyclipping.so* /opt/cura-libs/; \
    fi; \
    rm -rf /tmp/appimage-root /tmp/Cura.AppImage

FROM ubuntu:24.04

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip python3-venv \
    admesh \
    git ca-certificates && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install API dependencies
COPY requirements.txt /app/requirements.txt
ENV VIRTUAL_ENV=/venv
ENV PATH="/venv/bin:$PATH"
ENV LD_LIBRARY_PATH=/usr/local/lib/cura
RUN python3 -m venv /venv && \
    /venv/bin/pip install --no-cache-dir -U pip setuptools wheel && \
    /venv/bin/pip install --no-cache-dir -r /app/requirements.txt

# Copy application code
COPY src /app/src

# Install CuraEngine extracted in the builder stage
COPY --from=builder /opt/CuraEngine /usr/local/bin/CuraEngine
COPY --from=builder /opt/cura-libs /usr/local/lib/cura
COPY --from=builder /opt/cura-resources /usr/share/cura/resources
COPY resources /opt/claw3d/resources

# No default definitions - profiles must be created via API
ENV CURA_QUALITY_PROFILE=/opt/claw3d/resources/quality/claw3d/safe_normal.inst.cfg
ENV CURA_ENGINE_SEARCH_PATH=/usr/share/cura/resources
ENV GLIBC_TUNABLES=glibc.malloc.tcache_count=0:glibc.malloc.tcache_max=0
ENV PYTHONUNBUFFERED=1

# CuraEngine binary comes from the official UltiMaker 5.6.0 AppImage for stability

EXPOSE 8000

CMD ["sh", "-c", "uvicorn src.curaengine_api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]


