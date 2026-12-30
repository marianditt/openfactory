# The checks (gate) sandbox: what every project needs, and nothing a project
# chooses for itself.
#
# Design contract: the image carries no project's tools. A project declares its
# tools and system packages in `mise.toml` (and those only its tests need in
# `mise.test.toml`). `install-tools` installs them once, as root, into an
# image derived from this one; every container that runs project commands is
# non-root with a read-only root filesystem.
#
# The exceptions are gotestsum and nextest: OpenFactory runs the tests of every
# Go and Rust project with them, because `go test` and `cargo test` cannot write
# their results as JUnit.
#
# Docker ships here for e2e suites: the backend pairs every gate round with
# a throwaway privileged docker:dind sidecar and points DOCKER_HOST at it,
# so checks can build and run containers without ever reaching the host
# daemon.
FROM ubuntu:24.04

# Lets `openfactory reset` remove this local-only image even when the generated
# Compose stack (and therefore its image list) is already gone.
LABEL openfactory.managed=true

ARG MISE_VERSION=v2026.12.19
ARG GOTESTSUM_VERSION=1.13.0
ARG GOTESTSUM_SHA256=11ccddeaf708ef228889f9fe2f68291a75b27013ddfc3b18156e094f5f40e8ee
ARG NEXTEST_VERSION=0.9.155
ARG NEXTEST_SHA256=57a03a92e0777006803c182d1008645f63970ee1a6ccba205f06ae9971d3ded3

RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        build-essential ca-certificates curl git gnupg make pkg-config unzip xz-utils zip; \
    # Docker CLI + compose plugin from Docker's own apt repo.
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc; \
    chmod a+r /etc/apt/keyrings/docker.asc; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin; \
    rm -rf /var/lib/apt/lists/*; \
    curl -fsSL https://mise.run | MISE_VERSION="$MISE_VERSION" MISE_INSTALL_PATH=/usr/local/bin/mise sh; \
    curl -fsSL -o /tmp/gotestsum.tar.gz \
        "https://github.com/gotestyourself/gotestsum/releases/download/v$GOTESTSUM_VERSION/gotestsum_${GOTESTSUM_VERSION}_linux_amd64.tar.gz"; \
    curl -fsSL -o /tmp/nextest.tar.gz \
        "https://github.com/nextest-rs/nextest/releases/download/cargo-nextest-$NEXTEST_VERSION/cargo-nextest-$NEXTEST_VERSION-x86_64-unknown-linux-gnu.tar.gz"; \
    echo "$GOTESTSUM_SHA256  /tmp/gotestsum.tar.gz" | sha256sum -c -; \
    echo "$NEXTEST_SHA256  /tmp/nextest.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/gotestsum.tar.gz -C /usr/local/bin gotestsum; \
    tar -xzf /tmp/nextest.tar.gz -C /usr/local/bin cargo-nextest; \
    rm /tmp/gotestsum.tar.gz /tmp/nextest.tar.gz; \
    # The sandbox user matches the backend's default sandbox_uid/sandbox_gid.
    userdel --remove ubuntu; \
    useradd --create-home --uid 1000 --shell /bin/bash agent

COPY install-tools /usr/local/bin/install-tools
COPY nextest.toml /opt/openfactory/nextest.toml

# Installed tools are part of the image. What a project's own commands
# download goes to the home that one round's containers share.
ENV HOME=/home/agent \
    PATH=/home/agent/.local/bin:/opt/tools/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    MISE_DATA_DIR=/opt/tools \
    MISE_RUSTUP_HOME=/opt/tools/rustup \
    MISE_CARGO_HOME=/home/agent/.cargo \
    NPM_CONFIG_PREFIX=/home/agent/.local \
    MISE_ENV=test \
    MISE_TRUSTED_CONFIG_PATHS=/workspace \
    MISE_YES=1 \
    MISE_AUTO_INSTALL=0 \
    MISE_EXEC_AUTO_INSTALL=0 \
    MISE_NOT_FOUND_AUTO_INSTALL=0

USER agent
WORKDIR /workspace

# The backend passes the full command line.
ENTRYPOINT []
