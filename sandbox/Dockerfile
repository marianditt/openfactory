# The disposable machine in which agents work and checks run (x86-64).
# Every step that leaves files names openfactory-sandbox, so that uninstalling finds its traces.
FROM node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e

ADD --checksum=sha256:528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217 \
    https://github.com/anomalyco/opencode/releases/download/v2.6.7/opencode-linux-x64.tar.gz \
    /tmp/openfactory-sandbox/opencode.tar.gz
RUN apt-get update \
 && apt-get install --yes --no-install-recommends ca-certificates git ripgrep \
 && rm -rf /var/lib/apt/lists/* \
 && tar -xzf /tmp/openfactory-sandbox/opencode.tar.gz -C /usr/local/bin opencode \
 && rm -r /tmp/openfactory-sandbox \
 && npm install --global @anthropic-ai/claude-code@2.1.358 \
 && npm cache clean --force \
 && install --directory --owner=node --group=node /signin /work

ENV CLAUDE_CONFIG_DIR=/signin/claude \
    XDG_DATA_HOME=/signin \
    DISABLE_AUTOUPDATER=1 \
    OPENCODE_DISABLE_AUTOUPDATE=1
USER node
