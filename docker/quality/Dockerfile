# The quality gate's analyzers (ADR 0039). Factory-owned: nothing of a project
# is installed here, and its containers have no network.
#
# The analyzers and all their dependencies are pinned by checksum, in
# src/backend/analyzers: an artifact that does not match fails the build.
#
# Build context: src/backend (the scanner is one of the backend's modules):
#   docker build -f docker/quality/Dockerfile src/backend
FROM node:22-bookworm-slim

# Lets `openfactory reset` remove this image.
LABEL openfactory.managed=true

COPY analyzers/ /opt/analyzers/

RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends python3 python3-venv; \
    rm -rf /var/lib/apt/lists/*; \
    python3 -m venv /opt/analyzers; \
    /opt/analyzers/bin/pip install --no-cache-dir --only-binary=:all: \
        --require-hashes -r /opt/analyzers/requirements.txt; \
    npm ci --prefix /opt/analyzers --ignore-scripts --no-audit --no-fund; \
    npm cache clean --force

COPY openfactory/quality_scan.py /opt/quality/quality_scan.py

ENV PATH=/opt/analyzers/bin:/opt/analyzers/node_modules/.bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

USER 1000
WORKDIR /workspace

# The backend passes the full command line.
ENTRYPOINT []
