# The checks (gate) sandbox: what every project needs, and nothing a project
# chooses for itself.
#
# Design contract: the image knows no language. A project declares its tools
# and system packages in `mise.toml` (and those only its tests need in
# `mise.test.toml`). `install-tools` installs them once, as root, into an
# image derived from this one; every container that runs project commands is
# non-root with a read-only root filesystem.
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
    # The sandbox user matches the backend's default sandbox_uid/sandbox_gid.
    userdel --remove ubuntu; \
    useradd --create-home --uid 1000 --shell /bin/bash agent

COPY install-tools /usr/local/bin/install-tools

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
