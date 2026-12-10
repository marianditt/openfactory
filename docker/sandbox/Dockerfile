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
    && pip3 install --break-system-packages pytest \
    && npm install -g @opencode/cli \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --shell /bin/bash agent

USER agent
ENV HOME=/home/agent
WORKDIR /workspace

# The backend passes the full `opencode run ...` command.
ENTRYPOINT []
