# The checks (gate) sandbox: the repo toolchain the gate runs against.
#
# Design contract: setup and every check run in separate containers that
# share only the staged workspace copy — nothing persists in $HOME or /tmp,
# and the container is non-root with a read-only rootfs. The image is
# therefore the toolchain (language runtimes, package managers, build
# tools); the per-repo setup command only pulls dependencies into the copy.
# Docker ships here for e2e suites: the backend pairs every gate round with
# a throwaway privileged docker:dind sidecar and points DOCKER_HOST at it,
# so checks can build and run containers without ever reaching the host
# daemon.
FROM node:22-bookworm-slim

# Lets `openfactory reset` remove this local-only image even when the generated
# Compose stack (and therefore its image list) is already gone.
LABEL openfactory.managed=true

ENV DEBIAN_FRONTEND=noninteractive

# Go toolchain: copied from the official image so the version is pinned and
# the architecture follows the build platform. Debian bookworm's apt Go is
# far too old for current repos.
COPY --from=golang:1.25-bookworm /usr/local/go /usr/local/go

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    # Docker CLI + compose plugin from Docker's own apt repo: Debian
    # bookworm ships no docker-cli package and its docker-compose is the
    # deprecated v1 (Python) implementation.
    install -m 0755 -d /etc/apt/keyrings; \
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc; \
    chmod a+r /etc/apt/keyrings/docker.asc; \
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo $VERSION_CODENAME) stable" > /etc/apt/sources.list.d/docker.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        docker-ce-cli \
        docker-compose-plugin \
        git \
        make \
        python3 \
        python3-pip \
        python3-venv \
        ripgrep \
        unzip; \
    # pytest and ruff back the static-checks gate (`checks`/`test` phases);
    # uv and pnpm let repos run their own Makefile targets. Tools ship with
    # the image (the gate's containers share only the staged workspace copy —
    # no persistent $HOME, noexec tmpfs, non-root, read-only rootfs — so a
    # setup command cannot install them).
    pip3 install --break-system-packages pytest ruff uv; \
    npm install -g pnpm; \
    # The gate invokes every check via `bash -lc`, and a login shell sources
    # /etc/profile — which resets PATH. Every tool must be reachable on the
    # login-shell PATH, not merely the Docker ENV one.
    printf 'export PATH="/usr/local/go/bin:$PATH"\n' > /etc/profile.d/go.sh; \
    apt-get clean; \
    rm -rf /var/lib/apt/lists/*

# Build-time contract: everything the gate promises must be findable by a
# login shell. A failure here means the image regressed — fail the build,
# not a factory run.
RUN bash -lc 'command -v go uv pnpm docker python3 ruff pytest rg make git curl' \
    && bash -lc 'go version && docker compose version'

# node:22-bookworm-slim already ships a `node` user at UID/GID 1000. Replace it
# so the sandbox user matches the backend's default sandbox_uid/sandbox_gid.
RUN userdel --remove node 2>/dev/null || true; \
    if getent group node >/dev/null; then groupdel node; fi; \
    useradd --create-home --uid 1000 --shell /bin/bash agent

USER agent
ENV HOME=/home/agent
WORKDIR /workspace

# The backend passes the full `bash -lc <check command>` invocation.
ENTRYPOINT []
