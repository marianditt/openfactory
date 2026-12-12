FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        git \
        python3 \
        python3-pip \
        ripgrep \
    # pytest and ruff back the static-checks gate (`checks`/`verify` phases);
    # the gate has no network egress, so the toolchain must live in the image.
    && pip3 install --break-system-packages pytest ruff \
    && npm install -g @opencode/cli \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# node:22-bookworm-slim already ships a `node` user at UID/GID 1000. Replace it
# so the sandbox user matches the backend's default sandbox_uid/sandbox_gid.
RUN userdel --remove node 2>/dev/null || true; \
    if getent group node >/dev/null; then groupdel node; fi; \
    useradd --create-home --uid 1000 --shell /bin/bash agent

USER agent
ENV HOME=/home/agent
WORKDIR /workspace

# The backend passes the full `opencode run ...` command.
ENTRYPOINT []
