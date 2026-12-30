# The agent sandbox: the minimum a coding-agent harness needs.
#
# Design contract: the agent is untrusted, so its container is bare. No
# shell, no package manager, no toolchain: reading, writing, and searching
# files is all it gets. ripgrep ships because OpenCode's grep and glob tools
# resolve an `rg` executable (system PATH first, then a cache dir, then a
# network download, which must never happen on the filtered agent network).
# The opencode binary is glibc-dynamic, so the base must be glibc; distroless
# ships glibc, CA certificates, and nothing executable.
#
# Claude Code may not be redistributed, so it is not in this image: the
# backend builds it on the user's machine, on top of this one's files (see
# openfactory/harnesses/claude_code.py).

# Built with the factory tools' sources as its context:
#
#   docker build -f docker/agent/Dockerfile src/agent-tools

FROM golang:1.25-bookworm AS tools
WORKDIR /src
COPY . ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /factory-tools .

# Build stage pulls the pinned CLI through npm (the postinstall selects the
# native binary) and asserts it really is the ELF, not a wrapper.
FROM node:22-bookworm-slim AS fetch
# The version the backend's integration is verified against.
ARG OPENCODE_VERSION=2.6.7
# ripgrep 16.0.0, musl build: statically linked, so it runs on the distroless
# final stage. Debian's rg package links against libpcre2, which distroless
# does not ship. This is the same artifact OpenCode itself would download
# on first use; baking it removes the only reason the agent sandbox would
# ever need egress. (arm64: swap in the aarch64-musl asset.)
ARG RIPGREP_SHA256=54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    npm install -g @opencode/cli@${OPENCODE_VERSION}; \
    OC="$(command -v opencode)"; \
    if [ "$(head -c 4 "$OC" | od -An -tx1 | tr -d ' \n')" != "7f454c46" ]; then \
        OC="$(find /usr/local/lib/node_modules -type f -name opencode -size +50M | head -1)"; \
    fi; \
    if [ -z "$OC" ] || [ "$(head -c 4 "$OC" | od -An -tx1 | tr -d ' \n')" != "7f454c46" ]; then \
        echo "the installed @opencode/cli did not yield its native ELF binary" >&2; exit 1; \
    fi; \
    cp "$OC" /opencode; \
    curl -fsSL -o /tmp/rg.tar.gz \
        https://github.com/BurntSushi/ripgrep/releases/download/16.0.0/ripgrep-16.0.0-x86_64-unknown-linux-musl.tar.gz; \
    echo "${RIPGREP_SHA256}  /tmp/rg.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/rg.tar.gz -C /tmp; \
    cp /tmp/ripgrep-16.0.0-x86_64-unknown-linux-musl/rg /rg; \
    mkdir /account; \
    # The backend launches with --user 1000:1000 (sandbox_uid/gid), and
    # distroless has no name for that uid.
    cp /etc/passwd /etc/group /; \
    sed -i -e '/^root:/!d' -e 's,/bin/bash,/sbin/nologin,' /passwd /group; \
    echo 'nonroot:x:65532:65532:nonroot:/home/nonroot:/sbin/nologin' >> /passwd; \
    echo 'agent:x:1000:1000:agent:/home/agent:/sbin/nologin' >> /passwd; \
    printf 'nonroot:x:65532:\nagent:x:1000:\n' >> /group

FROM gcr.io/distroless/base-debian12

# Lets `openfactory reset` remove this local-only image even when the generated
# Compose stack (and therefore its image list) is already gone.
LABEL openfactory.managed=true

COPY --from=fetch /passwd /group /etc/
COPY --from=fetch /opencode /usr/local/bin/opencode
COPY --from=fetch /rg /usr/local/bin/rg
COPY --from=tools /factory-tools /usr/local/bin/factory-tools
# An account's storage mounts here; a new volume takes over this owner.
COPY --from=fetch --chown=1000:1000 /account /account

WORKDIR /workspace

# The backend passes the full command line; Docker execs it directly. There is no shell in this image and no entrypoint is needed.
ENTRYPOINT []
